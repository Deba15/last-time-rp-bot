import datetime
import math
import os
import random
import asyncio
from typing import Dict, Any, Optional, List
import logging
logger = logging.getLogger(__name__)

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import (
    Column,
    Integer,
    Float,
    String,
    Boolean,
    DateTime,
    Text,
    ForeignKey,
    UniqueConstraint,
    select,
    func,
    text,
)
from sqlalchemy.ext.asyncio import AsyncSession

from database.engine import engine, get_session
from database.models import Base, Country, State, Province, GameState, RoundLog
from simulation.utils import clamp
from simulation.kina_nev import PEKING_STATE, pekingi_nev_frissites
from utils.permissions import gm_only
from simulation import bekekonferencia as bk
from utils.targyalas_ui import TargyalasGomb, targyalas_embed, targyalas_kihirdet, targyalas_panel
from utils.beke_ui import (
    FELTETEL, ZAR, BekeAjanlatGomb, KonferenciaGomb, MegadasView, ajanlat_view, bekekotes, dm, kapitulacio_utan, kihirdet,
    konferencia_embed, panel,
)
from utils.formatters import format_currency
from utils.szobak import orszagnak_kuld
from cogs.country import country_autocomplete
from cogs.military import (
    MilitaryProfile,
    MilitaryUnit,
    MilitaryVariant,
    WarPlan,
    UNIT_CATALOG,
    calculate_military_summary,
    get_or_create_profile,
)
from cogs.research import get_research_bonuses
from database.models import Base, Country, State, Province, Sector, GameState, RoundLog, Treaty
from data.seed_data import ensure_country_sectors


# =====================================================================
# ADATBÁZIS MODELLEK (Text RP Kulcscsaták & Független hadműveleti ütem)
# =====================================================================

class War(Base):
    __tablename__ = "wars"

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    attacker_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    defender_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    casus_belli = Column(String, default="Területi revízió")
    status = Column(String, default="active", index=True)   # active / ended
    battle_turn = Column(Integer, default=0)                # Független hadműveleti ütemszámláló
    attacker_war_score = Column(Float, default=0.0)         # 0..100
    defender_war_score = Column(Float, default=0.0)         # 0..100
    attacker_exhaustion = Column(Float, default=0.0)        # 0.0..1.0
    defender_exhaustion = Column(Float, default=0.0)        # 0.0..1.0
    started_round = Column(Integer, default=1)
    min_turn_minutes = Column(Integer, default=60)           # várakozás a frissen elfoglalt régió mögött (perc), 0 = nincs
    key_battles_enabled = Column(Boolean, default=True)     # Emberi közbelépéses kulcscsaták engedélyezése
    last_battle_at = Column(DateTime, nullable=True)
    ended_round = Column(Integer, nullable=True)            # a békekötés köre: a fegyverszünet innen számít


class WarParticipant(Base):
    __tablename__ = "war_participants"
    __table_args__ = (UniqueConstraint("war_id", "country_id", name="uq_war_country"),)

    id = Column(Integer, primary_key=True)
    war_id = Column(Integer, ForeignKey("wars.id"), index=True, nullable=False)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    side = Column(String, nullable=False)                   # "attacker" / "defender"
    is_leader = Column(Boolean, default=False)
    hozzajarulas = Column(Float, default=0.0)               # szerzett háborús pontok: a békekonferencia ebből osztja a keretet


class StateOccupation(Base):
    __tablename__ = "state_occupations"
    __table_args__ = (UniqueConstraint("war_id", "state_id", name="uq_war_state_occ"),)

    id = Column(Integer, primary_key=True)
    war_id = Column(Integer, ForeignKey("wars.id"), index=True, nullable=False)
    state_id = Column(Integer, ForeignKey("states.id"), index=True, nullable=False)
    original_owner_id = Column(Integer, ForeignKey("countries.id"), nullable=False)
    occupier_id = Column(Integer, ForeignKey("countries.id"), nullable=False)
    progress = Column(Float, default=0.0)                   # 0.0 .. 100.0%
    is_captured = Column(Boolean, default=False)
    captured_at = Column(DateTime, nullable=True)           # mikor cserélt gazdát utoljára: innen továbbtámadni várni kell
    is_key_battle = Column(Boolean, default=False)          # GM + RP bírálatra váró kulcscsata
    key_battle_attacker_id = Column(Integer, nullable=True)
    key_battle_tactic = Column(String, default="standard")
    attacker_rp_notes = Column(Text, default="")
    defender_rp_notes = Column(Text, default="")


# Új háborúkban ennyi percet kell várni, mielőtt egy frissen elfoglalt régióból tovább lehet támadni (a GM háborúnként átállíthatja: /war set_tempo).
# A tesztjáték 0-ra állítja, hogy egy körben több támadás is lefusson.
WAR_MIN_TURN_MINUTES = int(os.getenv("WAR_MIN_TURN_MINUTES", "60"))


# =====================================================================
# DOMBORZATI ÉS TAKTIKAI KONSTANSOK (1919–1939)
# =====================================================================

TERRAIN_DEFENSE_BONUS: Dict[str, float] = {
    "plains": 1.00,
    "desert": 1.05,
    "forest": 1.20,
    "hills": 1.22,
    "jungle": 1.30,
    "marsh": 1.32,
    "urban": 1.38,
    "mountain": 1.55,
}

TERRAIN_LABELS_HU: Dict[str, str] = {
    "plains": "Síkság",
    "desert": "Sivatag",
    "forest": "Erdőség",
    "hills": "Dombvidék",
    "jungle": "Dzsungel",
    "marsh": "Mocsárvidék",
    "urban": "Városi övezet",
    "mountain": "Magashegység",
}

# Minden csataveszteség ennyivel szorzódik. Teljes értékkel (1.0) a szovjet–fengtieni háborúban a győztes
# frontseregének 95%-a is odaveszett 37 támadás alatt.
VESZTESEG_SZORZO = 0.4

TACTIC_CONFIG: Dict[str, Dict[str, Any]] = {
    "standard": {
        "name": "⚔️ Általános frontális offenzíva",
        "att_mult": 1.00,
        "att_loss_mult": 1.00,
        "def_loss_mult": 1.00,
        "progress_mult": 1.00,
    },
    "blitzkrieg": {
        "name": "⚡ Villámháborús áttörés (páncélos ék)",
        "att_mult": 1.15,
        "att_loss_mult": 1.18,
        "def_loss_mult": 1.22,
        "progress_mult": 1.55,
    },
    "attrition": {
        "name": "💥 Felőrlő tüzérségi támadás",
        "att_mult": 0.95,
        "att_loss_mult": 0.72,
        "def_loss_mult": 1.15,
        "progress_mult": 0.65,
    },
    "amphibious": {
        "name": "⚓ Tengeri partraszállás",
        "att_mult": 0.90,
        "att_loss_mult": 1.25,
        "def_loss_mult": 1.05,
        "progress_mult": 1.15,
    },
}


# =====================================================================
# SEGÉDFÜGGVÉNYEK: RÉGIÓ-ÁTVITEL, HARCÁSZATI ÖSSZEVETÉS ÉS VESZTESÉGEK
# =====================================================================

def _has_gm_role(interaction: discord.Interaction) -> bool:
    if interaction.permissions.administrator:
        return True
    roles = getattr(interaction.user, "roles", [])
    return any(r.name.lower() in ("gm", "game master", "admin") for r in roles)


async def _award_doctrine_xp_safe(session: AsyncSession, country_id: int, xp: float) -> Optional[int]:
    """Biztonságosan frissíti a doktrína XP-t, ha a military_profiles táblában léteznek az oszlopok."""
    try:
        row = (
            await session.execute(
                text("SELECT doctrine_level, doctrine_xp FROM military_profiles WHERE country_id = :cid"),
                {"cid": country_id},
            )
        ).first()
        if not row:
            return None
        cur_lvl = int(row[0] or 1)
        cur_xp = float(row[1] or 0.0) + xp
        leveled_up_to: Optional[int] = None
        while cur_lvl < 5 and cur_xp >= cur_lvl * 100.0:
            cur_xp -= cur_lvl * 100.0
            cur_lvl += 1
            leveled_up_to = cur_lvl
        await session.execute(
            text(
                "UPDATE military_profiles SET doctrine_level = :lvl, doctrine_xp = :xp WHERE country_id = :cid"
            ),
            {"lvl": cur_lvl, "xp": cur_xp, "cid": country_id},
        )
        return leveled_up_to
    except Exception:
        return None





async def transfer_state_ownership(
    session: AsyncSession,
    state: State,
    new_owner: Country,
    round_num: int,
    reason: str = "Területi átcsatolás",
) -> Dict[str, Any]:
    """
    Átírja egy HOI4 régió (State) tulajdonosát, újraszámolja a lakosságot,
    és arányosan átviszi a GDP-t valamint a 8 gazdasági szektor termelését is.
    """
    old_owner = await session.get(Country, state.country_id) if state.country_id else None
    state_pop = int(getattr(state, "current_population", None) or getattr(state, "base_population", None) or 0)
    transferred_gdp = 0.0
    booty_transferred = 0.0

    if old_owner and old_owner.id != new_owner.id:
        old_states = (
            await session.scalars(select(State).where(State.country_id == old_owner.id))
        ).all()

        from simulation.megszallas import regio_suly
        total_w = sum(regio_suly(s) for s in old_states)
        this_w = regio_suly(state)
        share = 1.0 if len(old_states) <= 1 else clamp(this_w / max(1.0, total_w), 0.02, 0.98)

        # 1. Lakosság átvitele
        old_owner.total_population = max(0, int(old_owner.total_population or 0) - state_pop)
        new_owner.total_population = int(new_owner.total_population or 0) + state_pop

        # 2. GDP átvitele (90%-os hasznosulással a háborús károk miatt)
        old_gdp = float(old_owner.gdp or 0.0)
        transferred_gdp = round(old_gdp * share, 2)
        old_owner.gdp = max(0.0, round(old_gdp - transferred_gdp, 2))
        new_owner.gdp = round(float(new_owner.gdp or 0.0) + transferred_gdp * 0.90, 2)

        # 3. A 8 gazdasági szektor (Sector.output) átvitele
        old_sectors = (
            await session.scalars(select(Sector).where(Sector.country_id == old_owner.id))
        ).all()
        new_sectors_list = await ensure_country_sectors(session, new_owner)
        new_sector_map = {s.name: s for s in new_sectors_list}

        for osec in old_sectors:
            sec_out = float(osec.output or 0.0)
            moved_out = round(sec_out * share, 2)
            osec.output = max(0.0, round(sec_out - moved_out, 2))
            nsec = new_sector_map.get(osec.name)
            if nsec:
                nsec.output = round(float(nsec.output or 0.0) + moved_out * 0.90, 2)

        # 4. Ha ez volt az utolsó állam, a maradék GDP/szektor és a pozitív kincstár is átkerül
        if len(old_states) <= 1:
            old_owner.gdp = 0.0
            for osec in old_sectors:
                osec.output = 0.0
            if (old_owner.treasury or 0.0) > 0:
                booty_transferred = round(float(old_owner.treasury), 2)
                old_owner.treasury = 0.0
                new_owner.treasury = round(float(new_owner.treasury or 0.0) + booty_transferred, 2)

    elif not old_owner:
        new_owner.total_population = int(new_owner.total_population or 0) + state_pop

    state.country_id = new_owner.id

    res_row = (
        await session.execute(
            select(
                func.coalesce(func.sum(Province.steel), 0.0),
                func.coalesce(func.sum(Province.oil), 0.0),
                func.coalesce(func.sum(Province.aluminium), 0.0),
                func.coalesce(func.sum(Province.tungsten), 0.0),
                func.coalesce(func.sum(Province.chromium), 0.0),
                func.coalesce(func.sum(Province.rubber), 0.0),
                func.count(Province.id).filter(Province.coastal == True),
            ).where(Province.state_id == state.id)
        )
    ).one()

    old_tag = old_owner.tag if old_owner else "SEMLEGES"
    session.add(
        RoundLog(
            round_number=round_num,
            country_id=new_owner.id,
            event_type="TERRITORY_CHANGE",
            description=(
                f"{state.name}: {old_tag} → {new_owner.tag} ({reason}, "
                f"+{state_pop:,} lakos, +{format_currency(transferred_gdp * 0.90)} GDP)"
            ),
        )
    )

    eredmeny = {
        "state_name": state.name,
        "old_owner_id": old_owner.id if old_owner else None,
        "old_owner_name": old_owner.name if old_owner else "Gazdátlan",
        "old_owner_tag": old_tag,
        "new_owner_name": new_owner.name,
        "new_owner_tag": new_owner.tag,
        "population": state_pop,
        "transferred_gdp": round(transferred_gdp * 0.90, 2),
        "booty": booty_transferred,
        "steel": float(res_row[0] or 0.0),
        "oil": float(res_row[1] or 0.0),
        "aluminium": float(res_row[2] or 0.0),
        "tungsten": float(res_row[3] or 0.0),
        "chromium": float(res_row[4] or 0.0),
        "rubber": float(res_row[5] or 0.0),
        "coastal": int(res_row[6] or 0),
    }
    if state.hoi4_state_id == PEKING_STATE:
        await pekingi_nev_frissites(session)
    return eredmeny


async def get_state_battle_environment(session: AsyncSession, state_id: int) -> Dict[str, Any]:
    """Kiolvassa a megtámadott régió valós HOI4 tartományainak domborzatát és kikötőit."""
    provs = (
        await session.scalars(select(Province).where(Province.state_id == state_id))
    ).all()

    if not provs:
        return {
            "terrain_key": "hills",
            "terrain_mult": 1.15,
            "dominant_terrain": "Dombvidék",
            "has_coast": False,
            "province_count": 0,
        }

    mult_sum = 0.0
    counts: Dict[str, int] = {}
    has_coast = False

    for p in provs:
        t_raw = (p.terrain or "plains").lower().strip()
        mult_sum += TERRAIN_DEFENSE_BONUS.get(t_raw, 1.10)
        counts[t_raw] = counts.get(t_raw, 0) + 1
        if p.coastal:
            has_coast = True

    dom_key = max(counts.items(), key=lambda x: x[1])[0]
    return {
        "terrain_key": dom_key,
        "terrain_mult": round(mult_sum / len(provs), 2),
        "dominant_terrain": TERRAIN_LABELS_HU.get(dom_key, dom_key.title()),
        "has_coast": has_coast,
        "province_count": len(provs),
    }


def _compute_unit_terrain_fit(summary_dict: Dict[str, Any], terrain_key: str) -> float:
    """Kiszámolja az adott hadsereg egységeinek és variánsainak terep-illeszkedési szorzóját."""
    total_units = max(1.0, float(summary_dict["active_total"]) + float(summary_dict["training_total"]) * 0.45)
    weighted_bonus = 0.0
    for u in summary_dict["units"]:
        spec = UNIT_CATALOG.get(u.unit_code)
        if spec:
            cnt = (u.active_count or 0) + (u.training_count or 0) * 0.45
            weighted_bonus += cnt * spec.get("terrain_bonus", {}).get(terrain_key, 0.0)
    for v in summary_dict["variants"]:
        spec = UNIT_CATALOG.get(v.base_unit_code)
        if spec:
            cnt = (v.active_count or 0) + (v.training_count or 0) * 0.45
            weighted_bonus += cnt * spec.get("terrain_bonus", {}).get(terrain_key, 0.0)
    return clamp(1.0 + (weighted_bonus / total_units), 0.72, 1.38)


def _should_trigger_key_battle(
    war: War,
    state: State,
    env: Dict[str, Any],
    def_prof: MilitaryProfile,
    current_progress: float,
) -> Optional[str]:
    """
    Eldönti, hogy egy támadás emberi közbelépéses Kulcscsatát nyisson-e.
    Visszaadja a kiváltó ok leírását, vagy None-t normál határmenti ütközetnél.
    """
    if not getattr(war, "key_battles_enabled", True):
        return None

    pop = int(getattr(state, "current_population", None) or getattr(state, "base_population", None) or 0)
    if env["terrain_key"] == "urban":
        return "🏙️ Nagyvárosi / fővárosi kulcsövezet ostroma"
    if pop >= 2_500_000:
        return f"👥 Stratégiai nagy népességű régió ({pop:,} lakos)"
    if (def_prof.fortification_level or 0) >= 4:
        return f"🏰 Kiépített erődrendszer ({def_prof.fortification_level}/10. szint) áttörése"
    if current_progress >= 70.0:
        return f"🚩 Döntő áttörési fázis ({current_progress:.0f}% megszállásnál)"
    return None


async def _evaluate_battle_metrics(
    session: AsyncSession,
    war: War,
    actor: Country,
    defender: Country,
    actor_side: str,
    env: Dict[str, Any],
    tactic_key: str,
    att_rp_bonus: float = 0.0,
    def_rp_bonus: float = 0.0,
    deterministic: bool = False,
) -> Dict[str, Any]:
    """Kiszámítja két fél harci erőviszonyait a legújabb military.py és research.py alapján."""
    tactic_cfg = TACTIC_CONFIG.get(tactic_key, TACTIC_CONFIG["standard"])
    from simulation import hadseregcsoport as hcs
    att_front = await hcs.front(session, actor, war.id, vedekezik=False)
    def_front = await hcs.front(session, defender, war.id, vedekezik=True)
    att_sum = await calculate_military_summary(session, actor, att_front["kivalasztas"] if att_front else None)
    def_sum = await calculate_military_summary(session, defender, def_front["kivalasztas"] if def_front else None)
    att_prof: MilitaryProfile = att_sum["profile"]
    def_prof: MilitaryProfile = def_sum["profile"]

    include_naval = bool(env["has_coast"] or tactic_key == "amphibious")
    naval_weight = 1.0 if tactic_key == "amphibious" else (0.50 if env["has_coast"] else 0.0)

    # Légvédelem (AA) csökkenti a támadó légierő hatékonyságát
    aa_suppression = clamp(
        1.0 - (def_sum["anti_air"] / max(1.0, att_sum["air_power"] * 2.5)),
        0.75,
        1.0,
    )
    att_air_eff = att_sum["air_power"] * aa_suppression

    att_theater_power = att_sum["land_power"] + att_air_eff + (att_sum["naval_power"] * naval_weight)
    def_theater_power = def_sum["land_power"] + def_sum["air_power"] + (def_sum["naval_power"] * naval_weight)

    att_doc_mult = 1.12 if att_prof.doctrine == "mobile_warfare" else 1.0
    def_doc_mult = 1.12 if def_prof.doctrine == "trench_defense" else 1.0
    fort_mult = 1.0 + ((def_prof.fortification_level or 0) * 0.05)
    if getattr(def_prof, "support_focus", "balanced") == "fortress_guard":
        fort_mult += 0.10

    air_sup_bonus = 1.08 if att_air_eff > (def_sum["air_power"] * 1.4) and att_air_eff > 0 else 1.0
    recon_bonus = 1.05 if att_sum["recon"] > (def_sum["recon"] * 1.25) else 1.0

    fit_key = "amphibious" if tactic_key == "amphibious" else env["terrain_key"]
    att_terrain_fit = _compute_unit_terrain_fit(att_sum, fit_key)
    def_terrain_fit = _compute_unit_terrain_fit(def_sum, fit_key)

    att_res_bonuses = await get_research_bonuses(session, actor.id)
    def_res_bonuses = await get_research_bonuses(session, defender.id)
    att_strat_mult = float(att_res_bonuses.get("strategic_strike_mult", 1.0))
    def_aa_mult = 1.0 + float(def_res_bonuses.get("air_defense_bonus", 0.0))

    wp = await session.scalar(
        select(WarPlan).where(WarPlan.planner_id == actor.id, WarPlan.target_id == defender.id)
    )
    plan_mult = 1.0 + (wp.preparation if wp else 0.0)
    plan_txt = f"„{wp.codename}” (+{wp.preparation * 100:.0f}%)" if wp else "Nincs"

    blitz_armor_bonus = 1.0
    if tactic_key == "blitzkrieg" and att_sum["hard_attack"] > (att_sum["soft_attack"] * 0.35):
        blitz_armor_bonus = 1.12

    att_exh = war.attacker_exhaustion if actor_side == "attacker" else war.defender_exhaustion
    def_exh = war.defender_exhaustion if actor_side == "attacker" else war.attacker_exhaustion
    att_exh_mult = 1.0 - clamp((att_exh or 0.0) * 0.25, 0.0, 0.25)
    def_exh_mult = 1.0 - clamp((def_exh or 0.0) * 0.25, 0.0, 0.25)

    att_rp_mult = clamp(1.0 + att_rp_bonus, 0.60, 1.50)
    def_rp_mult = clamp(1.0 + def_rp_bonus, 0.60, 1.50)
    rng_swing = 1.0 if deterministic else random.uniform(0.93, 1.07)

    att_pwr = max(
        1.0,
        att_theater_power
        * att_doc_mult
        * att_terrain_fit
        * air_sup_bonus
        * recon_bonus
        * plan_mult
        * tactic_cfg["att_mult"]
        * blitz_armor_bonus
        * att_strat_mult
        * att_exh_mult
        * att_rp_mult
        * rng_swing,
    )
    def_pwr = max(
        1.0,
        def_theater_power
        * env["terrain_mult"]
        * def_terrain_fit
        * def_doc_mult
        * fort_mult
        * def_aa_mult
        * def_exh_mult
        * def_rp_mult,
    )

    return {
        "att_sum": att_sum,
        "def_sum": def_sum,
        "att_prof": att_prof,
        "def_prof": def_prof,
        "att_theater_power": att_theater_power,
        "def_theater_power": def_theater_power,
        "att_pwr": att_pwr,
        "def_pwr": def_pwr,
        "ratio": att_pwr / def_pwr,
        "include_naval": include_naval,
        "air_sup_bonus": air_sup_bonus,
        "recon_bonus": recon_bonus,
        "aa_suppression": aa_suppression,
        "plan_obj": wp,
        "plan_txt": plan_txt,
        "tactic_cfg": tactic_cfg,
        "att_front": att_front,
        "def_front": def_front,
    }


_SZOMSZED = None


def szomszedok() -> dict:
    """HOI4 state ID -> szárazföldi szomszédok halmaza (data/map/geo.json); üres, ha nincs meg a fájl."""
    global _SZOMSZED
    if _SZOMSZED is None:
        try:
            import json as _json
            with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "map", "geo.json"),
                      encoding="utf-8") as f:
                _SZOMSZED = {int(k): set(v[6]) for k, v in _json.load(f)["states"].items()}
        except (OSError, ValueError, KeyError, IndexError):
            _SZOMSZED = {}
    return _SZOMSZED


async def _hataros_regio(session: AsyncSession, state: "State", sajat_ids: set) -> bool:
    """Igaz, ha a régió szárazföldön határos a támadó oldal (saját vagy elfoglalt) valamelyik régiójával.
    Térképadat nélkül nem tilt."""
    sz = szomszedok()
    if not sz or not state.hoi4_state_id or state.hoi4_state_id not in sz:
        return True
    hatar = sz[state.hoi4_state_id]
    if not hatar:
        return False  # sziget: csak partraszállással
    talalat = await session.scalar(
        select(func.count(State.id)).where(State.hoi4_state_id.in_(hatar), State.country_id.in_(sajat_ids))
    )
    return bool(talalat)


async def _tamadas_varakozas(session: AsyncSession, war: "War", state: "State", sajat_ids: set) -> int:
    """Hány percet kell még várni a régió megtámadásával (0: azonnal lehet).

    A front mellett fekvő régiókra nincs időkorlát. Ha viszont a célt csak olyan régió felől lehet elérni,
    amelyet ebben a háborúban nemrég foglaltak el, előbb ott kell berendezkedni (war.min_turn_minutes).
    Nem szomszédos célnál (partraszállás) a saját oldal legutóbbi foglalásától kell ugyanennyit várni."""
    varakozas = war.min_turn_minutes or 0
    if varakozas <= 0:
        return 0
    hatar = szomszedok().get(state.hoi4_state_id) or set()
    sorok = (await session.execute(
        select(State.hoi4_state_id, StateOccupation.captured_at)
        .outerjoin(StateOccupation, (StateOccupation.state_id == State.id) & (StateOccupation.war_id == war.id))
        .where(State.country_id.in_(sajat_ids)))).all()
    szomszed = [mikor for hid, mikor in sorok if hid in hatar]
    if szomszed:
        if any(mikor is None for mikor in szomszed):
            return 0
        alap = min(szomszed)
    else:
        foglalt = [mikor for _, mikor in sorok if mikor is not None]
        if not foglalt:
            return 0
        alap = max(foglalt)
    eltelt = (datetime.datetime.utcnow() - alap).total_seconds() / 60.0
    return max(0, math.ceil(varakozas - eltelt))


# háborúnként egyszerre egy támadás fut, hogy a gyorsan egymás után kiadott parancsok ne írják felül egymást
_TAMADAS_ZAR: Dict[int, asyncio.Lock] = {}


def _pontot_kap(war, oldal: str, pont: float) -> None:
    """Kötélhúzás: a nyert pont előbb az ellenfél előnyét fogyasztja, csak a maradék kerül a nyerőhöz.
    Így egyszerre legfeljebb az egyik félnek van előnye, és nem állhat mindkettő 100%-on."""
    if pont <= 0:
        return
    sajat, ellen = ("attacker_war_score", "defender_war_score") if oldal == "attacker" else ("defender_war_score", "attacker_war_score")
    elvesz = min(float(getattr(war, ellen) or 0.0), pont)
    setattr(war, ellen, round(float(getattr(war, ellen) or 0.0) - elvesz, 1))
    setattr(war, sajat, round(clamp(float(getattr(war, sajat) or 0.0) + pont - elvesz, 0.0, 100.0), 1))


async def _hozzajarul(session: AsyncSession, war_id: int, country_id: int, pont: float) -> None:
    p = await session.scalar(select(WarParticipant).where(
        WarParticipant.war_id == war_id, WarParticipant.country_id == country_id))
    if p:
        p.hozzajarulas = round(float(p.hozzajarulas or 0.0) + pont, 1)


def _front_sor(front: Optional[dict]) -> str:
    """A csatajelentés sora arról, kik harcoltak (csak ha az ország hadseregcsoportokat használ)."""
    if not front:
        return ""
    nevek = ", ".join(front["csoportok"]) if front["csoportok"] else "nincs kiküldött hadseregcsoport"
    return f"• Front: {nevek}" + (" + otthoni helyőrség (fél erővel)" if front.get("helyorseg") else "") + "\n"


def _veszteseg_sor(arany: float, alakulat: int) -> str:
    if alakulat > 0:
        return f"• Veszteség: `{alakulat}` alakulat odaveszett (az aktív erők kb. `{arany * 100:.0f}%`-a)"
    return f"• Veszteség: egész alakulat nem veszett oda, de a csapatok megtépázva vonultak vissza (`{arany * 100:.0f}%`)"


async def _apply_battle_losses(
    session: AsyncSession, country: Country, loss_ratio: float, include_naval: bool = True,
    war_id: Optional[int] = None, vedekezik: bool = False,
) -> int:
    """Alkalmazza a csataveszteségeket az alapegységekre és az egyedi variánsokra is.
    Ha az országnak vannak hadseregcsoportjai, csak a frontra küldött csoportokat (és védekezéskor
    fele arányban az otthoni erőt) éri veszteség."""
    if war_id is not None:
        from simulation import hadseregcsoport as hcs
        eredmeny = await hcs.front_veszteseg(session, country, war_id, loss_ratio, include_naval, vedekezik)
        if eredmeny is not None:
            return eredmeny[0]
    units = (
        await session.scalars(select(MilitaryUnit).where(MilitaryUnit.country_id == country.id))
    ).all()
    variants = (
        await session.scalars(select(MilitaryVariant).where(MilitaryVariant.country_id == country.id))
    ).all()

    lost_units = 0
    lost_manpower = 0

    for rec, code in [(u, u.unit_code) for u in units] + [(v, v.base_unit_code) for v in variants]:
        spec = UNIT_CATALOG.get(code)
        if not include_naval and spec and spec.get("category") == "Haditengerészet":
            continue
        act = rec.active_count or 0
        if act > 0 and loss_ratio > 0:
            exact_loss = act * loss_ratio * random.uniform(0.75, 1.25)
            lost = int(math.floor(exact_loss + random.random()))
            lost = min(act, lost)
            if lost > 0:
                rec.active_count = act - lost
                lost_units += lost
                if spec:
                    lost_manpower += lost * int(spec["manpower"] * 0.35)

    if lost_manpower > 0:
        country.total_population = max(0, int(country.total_population or 0) - lost_manpower)

    return lost_units


async def _finalize_combat_outcome(
    session: AsyncSession,
    war: War,
    state: State,
    occ: StateOccupation,
    actor: Country,
    defender: Country,
    actor_side: str,
    env: Dict[str, Any],
    metrics: Dict[str, Any],
    is_key_battle_resolution: bool = False,
    att_rp_bonus: float = 0.0,
    def_rp_bonus: float = 0.0,
    gm_summary: Optional[str] = None,
) -> discord.Embed:
    """Végrehajtja a csata veszteségeit, területnyerését és elkészíti a hadijelentés Embedet."""
    ratio = metrics["ratio"]
    tactic_cfg = metrics["tactic_cfg"]
    att_prof: MilitaryProfile = metrics["att_prof"]
    def_prof: MilitaryProfile = metrics["def_prof"]

    if ratio >= 1.45:
        outcome_title = f"🏆 Áttörés: **{actor.name}** elsöpörte a védelmet"
        base_att_loss = random.uniform(0.04, 0.09)
        base_def_loss = random.uniform(0.18, 0.30)
        base_progress = 100.0 if is_key_battle_resolution else random.uniform(25.0, 32.0)
        score_delta = 16.0 if is_key_battle_resolution else 12.0
    elif ratio >= 1.05:
        outcome_title = f"⚔️ **{actor.name}** teret nyert"
        base_att_loss = random.uniform(0.09, 0.15)
        base_def_loss = random.uniform(0.13, 0.22)
        base_progress = random.uniform(45.0, 70.0) if is_key_battle_resolution else random.uniform(18.0, 25.0)
        score_delta = 10.0 if is_key_battle_resolution else 7.0
    elif ratio >= 0.80:
        outcome_title = f"⚖️ Véres állóháború **{state.name}** határán"
        base_att_loss = random.uniform(0.13, 0.20)
        base_def_loss = random.uniform(0.11, 0.18)
        base_progress = random.uniform(10.0, 16.0)
        score_delta = 2.0
    else:
        outcome_title = f"🛡️ Visszaverték a támadást, **{defender.name}** tartja az állásait"
        base_att_loss = random.uniform(0.20, 0.34)
        base_def_loss = random.uniform(0.05, 0.11)
        base_progress = 0.0
        score_delta = -10.0 if is_key_battle_resolution else -6.0

    att_loss_rate = clamp(base_att_loss * tactic_cfg["att_loss_mult"] * VESZTESEG_SZORZO, 0.01, 0.65)
    def_loss_rate = clamp(base_def_loss * tactic_cfg["def_loss_mult"] * VESZTESEG_SZORZO, 0.01, 0.65)
    gained_progress = round(base_progress * (1.0 if is_key_battle_resolution else tactic_cfg["progress_mult"]), 1)

    att_lost_units = await _apply_battle_losses(
        session, actor, att_loss_rate, include_naval=metrics["include_naval"], war_id=war.id, vedekezik=False
    )
    def_lost_units = await _apply_battle_losses(
        session, defender, def_loss_rate, include_naval=metrics["include_naval"], war_id=war.id, vedekezik=True
    )

    att_doc_lvl_up = await _award_doctrine_xp_safe(session, actor.id, 22.0 if is_key_battle_resolution else 15.0)
    def_doc_lvl_up = await _award_doctrine_xp_safe(session, defender.id, 16.0 if is_key_battle_resolution else 12.0)

    if ratio >= 1.05:
        att_prof.loyalty = clamp((att_prof.loyalty or 0.8) + 0.01, 0.0, 1.0)
        def_prof.loyalty = clamp((def_prof.loyalty or 0.8) - 0.02, 0.0, 1.0)
        # Áttörés után a meglepetés-haditerv részben felhasználódik
        wp = metrics.get("plan_obj")
        if wp and ratio >= 1.45 and (wp.preparation or 0.0) > 0.05:
            wp.preparation = max(0.05, round(wp.preparation * 0.5, 2))
    else:
        att_prof.loyalty = clamp((att_prof.loyalty or 0.8) - 0.02, 0.0, 1.0)
        # Sikertelen kulcscsatánál az ostrom visszaszorul
        if is_key_battle_resolution:
            occ.progress = max(0.0, round((occ.progress or 0.0) - 20.0, 1))

    occ.progress = min(100.0, round((occ.progress or 0.0) + gained_progress, 1))
    occ.is_key_battle = False
    occ.key_battle_attacker_id = None
    occ.attacker_rp_notes = ""
    occ.defender_rp_notes = ""

    war.battle_turn = (war.battle_turn or 0) + 1
    war.last_battle_at = datetime.datetime.utcnow()

    if actor_side == "attacker":
        _pontot_kap(war, "attacker" if score_delta >= 0 else "defender", abs(score_delta))
        war.attacker_exhaustion = clamp((war.attacker_exhaustion or 0.0) + 0.02, 0.0, 1.0)
        war.defender_exhaustion = clamp((war.defender_exhaustion or 0.0) + 0.025, 0.0, 1.0)
    else:
        _pontot_kap(war, "defender" if score_delta >= 0 else "attacker", abs(score_delta))
        war.defender_exhaustion = clamp((war.defender_exhaustion or 0.0) + 0.02, 0.0, 1.0)
        war.attacker_exhaustion = clamp((war.attacker_exhaustion or 0.0) + 0.025, 0.0, 1.0)

    await _hozzajarul(session, war.id, actor.id if score_delta >= 0 else defender.id, abs(score_delta))

    gs = await session.scalar(select(GameState).limit(1))
    rnd = gs.current_round if gs else 1

    capture_text = ""
    if occ.progress >= 100.0 and not occ.is_captured:
        occ.is_captured = True
        occ.captured_at = datetime.datetime.utcnow()
        transfer_info = await transfer_state_ownership(
            session, state, actor, rnd, f"Katonai elfoglalás ({war.name})"
        )
        _pontot_kap(war, actor_side, 15.0)
        await _hozzajarul(session, war.id, actor.id, 15.0)

        capture_text = (
            f"\n🚩 **{state.name}** elesett, mostantól **{actor.name}** kezén van.\n"
            f"  └ Lakosság: `+{transfer_info['population']:,}` fő | "
            f"Acél: `+{transfer_info['steel']:.0f}` | Olaj: `+{transfer_info['oil']:.0f}` | "
            f"Alumínium: `+{transfer_info['aluminium']:.0f}` | Kikötők: `+{transfer_info['coastal']}`"
        )

    xp_notes = []
    if att_doc_lvl_up:
        xp_notes.append(f"🎖️ **{actor.tag}** doktrína elérte a **{att_doc_lvl_up}/5.** szintet!")
    if def_doc_lvl_up:
        xp_notes.append(f"🎖️ **{defender.tag}** doktrína elérte a **{def_doc_lvl_up}/5.** szintet!")
    xp_text = ("\n" + " | ".join(xp_notes)) if xp_notes else ""

    rp_line = ""
    if is_key_battle_resolution:
        rp_line = f"\n• **GM RP-bírálat:** Támadó `{att_rp_bonus:+.0%}` | Védő `{def_rp_bonus:+.0%}`"
        if gm_summary:
            rp_line += f"\n• **Haditudósítás:** *{gm_summary[:300]}*"

    title_prefix = "🔥 Kulcscsata eldőlt" if is_key_battle_resolution else "💥 Hadműveleti jelentés"
    embed = discord.Embed(
        title=f"{title_prefix} — {state.name} ({war.battle_turn}. hadműveleti fázis)",
        description=(
            f"{outcome_title}\n"
            f"• **Taktika:** `{tactic_cfg['name']}` | **Domborzat:** `{env['dominant_terrain']}` (`{env['terrain_mult']}x` védelem)\n"
            f"• **Haditerv:** `{metrics['plan_txt']}` | **Légifölény:** `{'Igen (+8%)' if metrics['air_sup_bonus'] > 1 else 'Nem'}`"
            f"{rp_line}"
        ),
        color=discord.Color.dark_red() if ratio >= 1.05 else discord.Color.blue(),
    )
    embed.add_field(
        name=f"⚔️ Támadó: {actor.name} ({actor.tag})",
        value=(
            f"• Bevetett harcérték: `{metrics['att_pwr']:,.0f}`\n"
            + _front_sor(metrics.get("att_front"))
            + _veszteseg_sor(att_loss_rate, att_lost_units)
        ),
        inline=True,
    )
    embed.add_field(
        name=f"🛡️ Védő: {defender.name} ({defender.tag})",
        value=(
            f"• Védelmi harcérték: `{metrics['def_pwr']:,.0f}` *(Erőd: {def_prof.fortification_level}/10)*\n"
            + _front_sor(metrics.get("def_front"))
            + _veszteseg_sor(def_loss_rate, def_lost_units)
        ),
        inline=True,
    )
    embed.add_field(
        name="🗺️ Frontvonal és területfoglalás",
        value=(
            f"• **{state.name} elfoglalása:** `+{gained_progress:.1f}%` → Összesen: **`{occ.progress:.1f}% / 100%`**"
            f"{capture_text}"
            f"{xp_text}"
        )[:1024],
        inline=False,
    )
    return embed


async def process_war_round(session: AsyncSession, current_round: int) -> None:
    """
    Gazdasági körzárási kampány: ha egy háború áthúzódik egy teljes
    gazdasági körön, enyhe passzív háborús fáradtságot (+3%) ad a hadviselő feleknek.
    """
    active_wars = (await session.scalars(select(War).where(War.status == "active"))).all()
    for w in active_wars:
        w.attacker_exhaustion = clamp((w.attacker_exhaustion or 0.0) + 0.03, 0.0, 1.0)
        w.defender_exhaustion = clamp((w.defender_exhaustion or 0.0) + 0.03, 0.0, 1.0)

async def finalize_country_dissolution(session: AsyncSession, country: Country, rnd: int) -> None:
    """Végleg megszünteti az országot a DB-ben, és felszabadítja a játékost új ország igényléséhez."""
    # Aktív szerződések lezárása
    treaties = (
        await session.scalars(
            select(Treaty).where(
                Treaty.is_active == True,
                (Treaty.country_a_id == country.id) | (Treaty.country_b_id == country.id),
            )
        )
    ).all()
    for t in treaties:
        t.is_active = False

    # Kereskedelmi szerződések és szervezeti tagságok törlése, ha léteznek
    if (await session.execute(text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='trade_contracts'"))).first():
        await session.execute(
            text("UPDATE trade_contracts SET is_active = 0 WHERE seller_id = :cid OR buyer_id = :cid"),
            {"cid": country.id},
        )
    if (await session.execute(text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='organization_members'"))).first():
        await session.execute(
            text("DELETE FROM organization_members WHERE country_id = :cid"),
            {"cid": country.id},
        )

    country.status = "dissolved"
    country.is_active = False
    country.discord_user_id = None
    country.gdp = 0.0
    country.treasury = 0.0
    country.total_population = 0
    country.resistance_strength = 0.0

    session.add(
        RoundLog(
            round_number=rnd,
            country_id=country.id,
            event_type="COUNTRY_DISSOLVED",
            description=f"{country.name} ({country.tag}) államisága megszűnt; a játékos új országot igényelhet.",
        )
    )


class CapitulationFateView(discord.ui.View):
    """Teljes kapituláció utáni döntés: Ellenállás szervezése VAGY az ország megszüntetése."""

    def __init__(self, loser_id: int, victor_id: int, loser_user_id: Optional[int], booty_hint: float):
        super().__init__(timeout=86400)
        self.loser_id = loser_id
        self.victor_id = victor_id
        self.loser_user_id = loser_user_id
        self.booty_hint = booty_hint

    async def _can_decide(self, interaction: discord.Interaction) -> bool:
        if _has_gm_role(interaction):
            return True
        if self.loser_user_id and interaction.user.id == self.loser_user_id:
            return True
        await interaction.response.send_message(
            "❌ Csak a legyőzött ország vezetője (vagy egy GM) hozhatja meg ezt a döntést!",
            ephemeral=True,
        )
        return False

    @discord.ui.button(label="🔥 Ellenállás & emigráns kormány szervezése", style=discord.ButtonStyle.primary)
    async def organize_resistance(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._can_decide(interaction):
            return
        await interaction.response.defer()
        async with get_session() as session:
            loser = await session.get(Country, self.loser_id)
            victor = await session.get(Country, self.victor_id)
            if not loser:
                return await interaction.followup.send("❌ Az ország nem található.", ephemeral=True)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1

            loser.status = "resistance"
            loser.occupier_country_id = self.victor_id
            loser.resistance_strength = 25.0
            # Külföldre mentett aranytartalék / emigráns indulóalap
            loser.treasury = round(max(25_000.0, self.booty_hint * 0.08), 2)

            session.add(
                RoundLog(
                    round_number=rnd,
                    country_id=loser.id,
                    event_type="RESISTANCE_FORMED",
                    description=f"{loser.name} ({loser.tag}) emigráns kormányt és földalatti ellenállást szervezett!",
                )
            )
            loser_name = loser.name
            loser_tag = loser.tag
            vic_name = victor.name if victor else "a megszálló"
            fund = loser.treasury

        for child in self.children:
            child.disabled = True
        await interaction.edit_original_response(
            content=(
                f"🔥 Ellenállás alakult: **{loser_name}** földalatti ellenállásként és emigráns kormányként "
                f"folytatja a küzdelmet **{vic_name}** ellen!\n"
                f"• Emigráns aranyalap: `{format_currency(fund)}` | Ellenállási erő: `25/100`\n"
                f"• Használd az `/orszag ellenallas` parancsot szabotázsakciókhoz és felszabadító felkeléshez!"
            ),
            view=self,
        )

    @discord.ui.button(label="🏳️ Ország megszüntetése (új ország kérése)", style=discord.ButtonStyle.danger)
    async def dissolve_country(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._can_decide(interaction):
            return
        await interaction.response.defer()
        async with get_session() as session:
            loser = await session.get(Country, self.loser_id)
            if not loser:
                return await interaction.followup.send("❌ Az ország nem található.", ephemeral=True)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            loser_name = loser.name
            loser_tag = loser.tag
            await finalize_country_dissolution(session, loser, rnd)

        for child in self.children:
            child.disabled = True
        await interaction.edit_original_response(
            content=(
                f"🏳️ **{loser_name} (`{loser_tag}`)** megszűnt, a szerződései is megszűntek.\n"
                f"👉 Új országot az `/orszag igenyles` paranccsal vagy a GM-től kérhetsz."
            ),
            view=self,
        )


# =====================================================================
# AUTOCOMPLETE SEGÉDEK
# =====================================================================

async def active_war_autocomplete(interaction: discord.Interaction, current: str) -> List[app_commands.Choice[int]]:
    async with get_session() as session:
        wars = (
            await session.scalars(
                select(War).where(War.status == "active", War.name.ilike(f"%{current}%")).limit(25)
            )
        ).all()
        return [
            app_commands.Choice(name=f"#{w.id} — {w.name} (Ütem: {w.battle_turn})"[:100], value=w.id)
            for w in wars
        ]


async def resztvevo_autocomplete(interaction: discord.Interaction, current: str) -> List[app_commands.Choice[str]]:
    """A kiválasztott háború résztvevői."""
    async with get_session() as session:
        sorok = (await session.execute(
            select(Country, WarParticipant.side).join(WarParticipant, WarParticipant.country_id == Country.id)
            .where(WarParticipant.war_id == getattr(interaction.namespace, "war_id", None)))).all()
        return [app_commands.Choice(name=f"{c.name} ({'támadó' if oldal == 'attacker' else 'védő'})"[:100], value=c.tag)
                for c, oldal in sorok if current.lower() in f"{c.name} {c.tag}".lower()][:25]


async def nyitott_haboru_autocomplete(interaction: discord.Interaction, current: str) -> List[app_commands.Choice[int]]:
    """Aktív és békekonferencián lévő háborúk."""
    async with get_session() as session:
        return [app_commands.Choice(name=f"#{w.id} — {w.name}{' (konferencia)' if w.status == 'conference' else ''}"[:100], value=w.id)
                for w in (await session.scalars(select(War).where(
                    War.status.in_(("active", "conference")), War.name.ilike(f"%{current}%")).limit(25))).all()]


async def key_battle_autocomplete(interaction: discord.Interaction, current: str) -> List[app_commands.Choice[str]]:
    """Élő kereső a jelenleg GM-bírálatra váró Kulcscsatákhoz."""
    async with get_session() as session:
        stmt = (
            select(StateOccupation, War, State)
            .join(War, StateOccupation.war_id == War.id)
            .join(State, StateOccupation.state_id == State.id)
            .where(
                War.status == "active",
                StateOccupation.is_key_battle == True,
                State.name.ilike(f"%{current}%"),
            )
            .limit(25)
        )
        rows = (await session.execute(stmt)).all()
        return [
            app_commands.Choice(
                name=f"🔥 {st.name} — {w.name} (#{w.id})"[:100],
                value=str(occ.id),
            )
            for occ, w, st in rows
        ]


async def state_autocomplete(interaction: discord.Interaction, current: str) -> List[app_commands.Choice[str]]:
    cmd_name = interaction.command.name if interaction.command else ""
    raw_war_id = getattr(interaction.namespace, "war_id", None)
    selected_war_id: Optional[int] = None
    if raw_war_id is not None:
        try:
            selected_war_id = int(raw_war_id)
        except (TypeError, ValueError):
            selected_war_id = None

    async with get_session() as session:
        if cmd_name == "attack":
            player_country = await session.scalar(
                select(Country).where(Country.discord_user_id == interaction.user.id)
            )
            if not player_country:
                return []

            part_query = (
                select(WarParticipant)
                .join(War, WarParticipant.war_id == War.id)
                .where(War.status == "active", WarParticipant.country_id == player_country.id)
            )
            if selected_war_id is not None:
                part_query = part_query.where(War.id == selected_war_id)

            my_parts = (await session.scalars(part_query)).all()
            if not my_parts:
                return []

            enemy_country_ids: set[int] = set()
            target_war_ids = [mp.war_id for mp in my_parts]
            for mp in my_parts:
                enemies = (
                    await session.scalars(
                        select(WarParticipant.country_id).where(
                            WarParticipant.war_id == mp.war_id,
                            WarParticipant.side != mp.side,
                        )
                    )
                ).all()
                enemy_country_ids.update(enemies)

            if not enemy_country_ids:
                return []

            occ_rows = (
                await session.scalars(
                    select(StateOccupation).where(
                        StateOccupation.war_id.in_(target_war_ids),
                        StateOccupation.is_captured == False,
                    )
                )
            ).all()
            occ_map = {o.state_id: o for o in occ_rows}

            stmt = (
                select(State.id, State.name, Country.tag)
                .join(Country, State.country_id == Country.id)
                .where(
                    State.country_id.in_(enemy_country_ids),
                    State.name.ilike(f"%{current}%"),
                )
                .order_by(State.name.asc())
                .limit(50)
            )
            rows = (await session.execute(stmt)).all()

            choices: List[app_commands.Choice[str]] = []
            seen_names: set[str] = set()
            for r in rows:
                if r.name in seen_names:
                    continue
                seen_names.add(r.name)
                o_obj = occ_map.get(r.id)
                if o_obj and o_obj.is_key_battle:
                    suffix = " [🔥 KULCSCSATA]"
                elif o_obj and (o_obj.progress or 0) > 0:
                    suffix = f" [Ostrom: {o_obj.progress:.0f}%]"
                else:
                    suffix = ""
                choices.append(
                    app_commands.Choice(
                        name=f"{r.name} ({r.tag}){suffix}"[:100],
                        value=r.name[:100],
                    )
                )
                if len(choices) >= 25:
                    break
            return choices

        stmt = (
            select(State.name, Country.tag)
            .outerjoin(Country, State.country_id == Country.id)
            .where(State.name.ilike(f"%{current}%"))
            .order_by(State.name.asc())
            .limit(50)
        )
        rows = (await session.execute(stmt)).all()
        choices = []
        seen_names = set()
        for r in rows:
            if r.name in seen_names:
                continue
            seen_names.add(r.name)
            choices.append(
                app_commands.Choice(
                    name=f"{r.name} ({r.tag or 'SEMLEGES'})"[:100],
                    value=r.name[:100],
                )
            )
            if len(choices) >= 25:
                break
        return choices


# =====================================================================
# INTERAKTÍV DISCORD GOMBOK (Kulcscsata gyorsbírálat, Szövetséges & Béke)
# =====================================================================
_KEY_BATTLE_LOCK = asyncio.Lock()


async def kulcscsata_vege(interaction: discord.Interaction, state: State, embed: discord.Embed, *orszagok: Country) -> None:
    """Az eredmény a támadó és a védő szobájába is megy."""
    for c in orszagok:
        await orszagnak_kuld(interaction.client, c, f"⚔️ Eldőlt a kulcscsata: **{state.name}**.",
                             kiveve=interaction.channel_id, embed=embed)


class KeyBattleQuickView(discord.ui.View):
    """GM gyorsgombok egy nyitott Kulcscsata azonnali lezárásához."""

    def __init__(self, occ_id: int):
        super().__init__(timeout=86400)
        self.occ_id = occ_id

    async def _resolve_with_bonus(
        self,
        interaction: discord.Interaction,
        att_bonus: float,
        def_bonus: float,
        note: str,
    ):
        if not _has_gm_role(interaction):
            return await interaction.response.send_message(
                "❌ Csak GM vagy admin zárhat le kulcscsatát!", ephemeral=True
            )

        await interaction.response.defer()

        async with _KEY_BATTLE_LOCK:
            async with get_session() as session:
                occ = await session.get(StateOccupation, self.occ_id)
                if not occ or not occ.is_key_battle:
                    return await interaction.followup.send(
                        "ℹ️ Ez a kulcscsata már lezárult.", ephemeral=True
                    )
                war = await session.get(War, occ.war_id)
                state = await session.get(State, occ.state_id)
                actor = await session.get(Country, occ.key_battle_attacker_id or occ.occupier_id)
                defender = await session.get(Country, state.country_id) if state else None
                if not war or not state or not actor or not defender:
                    return await interaction.followup.send(
                        "❌ Hiányzó háborús vagy országadat.", ephemeral=True
                    )

                parts = (
                    await session.scalars(select(WarParticipant).where(WarParticipant.war_id == war.id))
                ).all()
                part_map = {p.country_id: p.side for p in parts}
                actor_side = part_map.get(actor.id, "attacker")

                env = await get_state_battle_environment(session, state.id)
                metrics = await _evaluate_battle_metrics(
                    session,
                    war,
                    actor,
                    defender,
                    actor_side,
                    env,
                    occ.key_battle_tactic or "standard",
                    att_rp_bonus=att_bonus,
                    def_rp_bonus=def_bonus,
                    deterministic=False,
                )
                embed = await _finalize_combat_outcome(
                    session,
                    war,
                    state,
                    occ,
                    actor,
                    defender,
                    actor_side,
                    env,
                    metrics,
                    is_key_battle_resolution=True,
                    att_rp_bonus=att_bonus,
                    def_rp_bonus=def_bonus,
                    gm_summary=note,
                )
                kid = await bk.kapitulacio_ellenorzes(session, war)
                await session.commit()

        for child in self.children:
            child.disabled = True
        await interaction.edit_original_response(view=self)
        await interaction.followup.send(embed=embed)
        await kulcscsata_vege(interaction, state, embed, actor, defender)
        await kapitulacio_utan(interaction, kid)

    @discord.ui.button(label="⚔️ Támadó RP fölény (+20%)", style=discord.ButtonStyle.danger)
    async def att_edge(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._resolve_with_bonus(
            interaction, 0.20, 0.0, "A támadók RP-terve volt a jobb, a manőver bejött."
        )

    @discord.ui.button(label="⚖️ Kiegyenlített ütközet (0%)", style=discord.ButtonStyle.primary)
    async def even_battle(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._resolve_with_bonus(
            interaction, 0.0, 0.0, "Egyik fél RP-je sem volt jobb, a haderő és a terep döntött."
        )

    @discord.ui.button(label="🛡️ Védő RP fölény (+20%)", style=discord.ButtonStyle.success)
    async def def_edge(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._resolve_with_bonus(
            interaction, 0.0, 0.20, "A védők RP-terve volt a jobb, az ellenlökéseik megállították a támadást."
        )


class CallAllyView(discord.ui.View):
    def __init__(self, war_id: int, side: str, ally_country_id: int, ally_user_id: Optional[int]):
        super().__init__(timeout=86400)
        self.war_id = war_id
        self.side = side
        self.ally_country_id = ally_country_id
        self.ally_user_id = ally_user_id

    async def _can_respond(self, interaction: discord.Interaction) -> bool:
        if _has_gm_role(interaction):
            return True
        if self.ally_user_id and interaction.user.id == self.ally_user_id:
            return True
        await interaction.response.send_message("❌ Csak a meghívott ország vezetője dönthet!", ephemeral=True)
        return False

    @discord.ui.button(label="⚔️ Belépés a háborúba", style=discord.ButtonStyle.danger)
    async def accept_call(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._can_respond(interaction):
            return
        await interaction.response.defer()
        async with get_session() as session:
            war = await session.get(War, self.war_id)
            ally = await session.get(Country, self.ally_country_id)
            if not war or war.status != "active" or not ally:
                return await interaction.followup.send("❌ A háború már nem aktív.", ephemeral=True)

            existing = await session.scalar(
                select(WarParticipant).where(
                    WarParticipant.war_id == war.id, WarParticipant.country_id == ally.id
                )
            )
            if not existing:
                session.add(
                    WarParticipant(war_id=war.id, country_id=ally.id, side=self.side, is_leader=False)
                )
            prof = await get_or_create_profile(session, ally.id)
            if not prof.treaty_restricted and (prof.conscription_rate or 0.015) < 0.025:
                prof.conscription_rate = 0.025
            ally_name = ally.name
            ally_tag = ally.tag
            war_name = war.name
            await session.commit()

        for child in self.children:
            child.disabled = True
        side_hu = "támadó" if self.side == "attacker" else "védekező"
        await interaction.edit_original_response(
            content=f"📯 **{ally_name} ({ally_tag})** hadba lépett a **{side_hu}** oldalon a **{war_name}** háborúban!",
            view=self,
        )

    @discord.ui.button(label="🕊️ Semlegesség megőrzése", style=discord.ButtonStyle.secondary)
    async def decline_call(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._can_respond(interaction):
            return
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(
            content="🕊️ A meghívott ország megtagadta a hadba lépést és semleges maradt.",
            view=self,
        )


async def letezo_orszag_idk(session: AsyncSession) -> set:
    """Azoknak az országoknak az id-je, amelyek aktívak és van legalább egy államuk.
    A terület nélküli (csak papíron létező) országok nem lépnek háborúba és nem hívhatók be."""
    sorok = await session.execute(
        select(Country.id).join(State, State.country_id == Country.id).where(Country.status == "active").distinct())
    return {r[0] for r in sorok.all()}


async def klikktarsak(session: AsyncSession, country: Country, ellenfel: Optional[Country] = None) -> List[Country]:
    """A kínai hadúri klikk többi tagja. Klikken belüli háborúban (az ellenfél ugyanabban
    a tömbben van) senkit nem ad vissza: ott mindenki maga dönt. Semleges hadúrnak nincs klikktársa."""
    from simulation.kina_klikkek import klikk_info
    info = klikk_info(country)
    if not info or not info[0]:
        return []
    tomb = info[0]
    if ellenfel is not None:
        e = klikk_info(ellenfel)
        if e and e[0] == tomb:
            return []
    out = []
    letezo = await letezo_orszag_idk(session)
    for c in (await session.scalars(select(Country).where(Country.id != country.id))).all():
        if c.id not in letezo:
            continue
        ci = klikk_info(c)
        if ci and ci[0] == tomb:
            out.append(c)
    return out


async def szovetsegesek(session: AsyncSession, country_id: int, rnd: int,
                        ellenfel: Optional[Country] = None) -> List[Country]:
    """Az ország érvényes katonai szövetségesei: alliance szerződés és a kínai klikk többi tagja."""
    sorok = (await session.scalars(select(Treaty).where(
        Treaty.treaty_type == "alliance", Treaty.is_active == True,
        (Treaty.country_a_id == country_id) | (Treaty.country_b_id == country_id)))).all()
    out = []
    letezo = await letezo_orszag_idk(session)
    for t in sorok:
        if t.expires_round is not None and t.expires_round <= rnd:
            continue
        masik = t.country_b_id if t.country_a_id == country_id else t.country_a_id
        c = await session.get(Country, masik)
        if c is not None and c.id in letezo and all(x.id != c.id for x in out):
            out.append(c)
    sajat = await session.get(Country, country_id)
    if sajat is not None:
        for c in await klikktarsak(session, sajat, ellenfel):
            if all(x.id != c.id for x in out):
                out.append(c)
    return out


async def szovetsegesek_hadba(session: AsyncSession, war: "War", attacker: Country, defender: Country,
                              rnd: int) -> tuple:
    """Hadüzenetkor: a megtámadott gépi szövetségesei automatikusan belépnek a védő oldalon,
    a játékos szövetségesei és a támadó szövetségesei behívót kapnak (Belépés / Semlegesség).
    Vissza: (automatikusan belépett nevek, [(oldal, ország_id, név, tag, discord_user_id), ...])."""
    await session.flush()
    bent = {r[0] for r in (await session.execute(
        select(WarParticipant.country_id).where(WarParticipant.war_id == war.id))).all()}
    tamado_szov = {c.id for c in await szovetsegesek(session, attacker.id, rnd, defender)}
    belepett: List[str] = []
    kerdes: List[tuple] = []
    for ally in await szovetsegesek(session, defender.id, rnd, attacker):
        if ally.id in bent:
            continue
        if not ally.discord_user_id and ally.id not in tamado_szov and not ally.overlord_id:
            session.add(WarParticipant(war_id=war.id, country_id=ally.id, side="defender", is_leader=False))
            prof = await get_or_create_profile(session, ally.id)
            if not prof.treaty_restricted and (prof.conscription_rate or 0.015) < 0.025:
                prof.conscription_rate = 0.025
            bent.add(ally.id)
            belepett.append(ally.name)
        else:
            kerdes.append(("defender", ally.id, ally.name, ally.tag, ally.discord_user_id))
            bent.add(ally.id)
    for ally in await szovetsegesek(session, attacker.id, rnd, defender):
        if ally.id in bent:
            continue
        kerdes.append(("attacker", ally.id, ally.name, ally.tag, ally.discord_user_id))
        bent.add(ally.id)
    return belepett, kerdes


async def add_subjects_to_war(session: AsyncSession, war: "War", attacker: Country, defender: Country) -> str:
    """A hadviselők alattvalói automatikusan belépnek uruk oldalán. Függetlenségi háborúban
    (alattvaló az ura ellen) az úr többi alattvalója az úrral tart."""
    from simulation.subjects import subjects_of
    reszek = []
    for lord, side in ((attacker, "attacker"), (defender, "defender")):
        nevek = []
        for sub in await subjects_of(session, lord.id):
            if sub.id in (attacker.id, defender.id):
                continue
            session.add(WarParticipant(war_id=war.id, country_id=sub.id, side=side, is_leader=False))
            nevek.append(sub.name)
        if nevek:
            reszek.append(f"{lord.name} oldalán: {', '.join(nevek)}")
    return "; ".join(reszek)


# =====================================================================
# DISCORD COG ÉS SLASH PARANCSOK (/war + Jobbklikkes Hadi RP beküldés)
# =====================================================================

class WarCog(commands.GroupCog, group_name="war", description="Háború: RP-kulcscsaták, hadműveletek, régiófoglalás és béke"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.battle_rp_ctx = app_commands.ContextMenu(
            name="Hadi RP bekuldese",
            callback=self.submit_battle_rp_context,
        )
        self.bot.tree.add_command(self.battle_rp_ctx)

    async def cog_unload(self) -> None:
        self.bot.tree.remove_command(self.battle_rp_ctx.name, type=self.battle_rp_ctx.type)

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(KonferenciaGomb, BekeAjanlatGomb, TargyalasGomb)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

            war_res = await conn.execute(text("PRAGMA table_info(wars)"))
            war_cols = {row[1] for row in war_res.fetchall()}
            if war_cols:
                war_migrations = {
                    "battle_turn": "INTEGER DEFAULT 0",
                    "attacker_exhaustion": "FLOAT DEFAULT 0.0",
                    "defender_exhaustion": "FLOAT DEFAULT 0.0",
                    "min_turn_minutes": "INTEGER DEFAULT 0",
                    "key_battles_enabled": "BOOLEAN DEFAULT 1",
                    "last_battle_at": "DATETIME",
                    "ended_round": "INTEGER",
                }
                for col_name, col_def in war_migrations.items():
                    if col_name not in war_cols:
                        await conn.execute(text(f"ALTER TABLE wars ADD COLUMN {col_name} {col_def}"))

            resz_oszlopok = {row[1] for row in (await conn.execute(text("PRAGMA table_info(war_participants)"))).fetchall()}
            if resz_oszlopok and "hozzajarulas" not in resz_oszlopok:
                await conn.execute(text("ALTER TABLE war_participants ADD COLUMN hozzajarulas FLOAT DEFAULT 0.0"))

            occ_res = await conn.execute(text("PRAGMA table_info(state_occupations)"))
            occ_cols = {row[1] for row in occ_res.fetchall()}
            if occ_cols:
                occ_migrations = {
                    "is_key_battle": "BOOLEAN DEFAULT 0",
                    "captured_at": "DATETIME",
                    "key_battle_attacker_id": "INTEGER",
                    "key_battle_tactic": "VARCHAR DEFAULT 'standard'",
                    "attacker_rp_notes": "TEXT DEFAULT ''",
                    "defender_rp_notes": "TEXT DEFAULT ''",
                }
                for col_name, col_def in occ_migrations.items():
                    if col_name not in occ_cols:
                        await conn.execute(
                            text(f"ALTER TABLE state_occupations ADD COLUMN {col_name} {col_def}")
                        )

    async def _get_player_country(self, session: AsyncSession, user_id: int) -> Optional[Country]:
        return await session.scalar(select(Country).where(Country.discord_user_id == user_id))

    async def _attach_rp_to_active_key_battle(
        self, session: AsyncSession, country: Country, rp_text: str
    ) -> Optional[str]:
        """Hozzáfűzi a játékos hadműveleti RP-üzenetét a saját országát érintő nyitott Kulcscsatához."""
        stmt = (
            select(StateOccupation, War, State)
            .join(War, StateOccupation.war_id == War.id)
            .join(State, StateOccupation.state_id == State.id)
            .where(War.status == "active", StateOccupation.is_key_battle == True)
        )
        rows = (await session.execute(stmt)).all()
        clean_note = rp_text.strip()[:900]
        if not clean_note:
            return None

        for occ, war, state in rows:
            if occ.key_battle_attacker_id == country.id:
                prev = (occ.attacker_rp_notes or "").strip()
                occ.attacker_rp_notes = (f"{prev}\n---\n{clean_note}" if prev else clean_note)[-1800:]
                return f"**{state.name}** ({war.name}) — Támadó hadműveleti jelentés"
            if state.country_id == country.id:
                prev = (occ.defender_rp_notes or "").strip()
                occ.defender_rp_notes = (f"{prev}\n---\n{clean_note}" if prev else clean_note)[-1800:]
                return f"**{state.name}** ({war.name}) — Védelmi hadműveleti jelentés"
        return None

    async def submit_battle_rp_context(self, interaction: discord.Interaction, message: discord.Message):
        """Jobbklikkes kontextusmenü: RP-üzenet csatolása a folyamatban lévő Kulcscsatához."""
        if not message.content or not message.content.strip():
            return await interaction.response.send_message(
                "❌ Az üzenet nem tartalmaz szöveges RP-leírást.", ephemeral=True
            )

        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            attached = await self._attach_rp_to_active_key_battle(session, country, message.content)
            if not attached:
                return await interaction.response.send_message(
                    "ℹ️ Országodnak jelenleg nincs nyitott kulcscsatája, amihez csatolható lenne a hadi RP.",
                    ephemeral=True,
                )
            await session.commit()

        await interaction.response.send_message(
            f"🎖️ **{country.name}** hadműveleti RP-posztja rögzítve lett a GM-bírálathoz:\n• {attached}",
            ephemeral=True,
        )

    # -----------------------------------------------------------------
    # 1. /war declare — Hivatalos hadüzenet
    # -----------------------------------------------------------------
    @app_commands.command(name="declare", description="Hadüzenet küldése egy másik országnak (független hadműveleti ütemet indít)")
    @app_commands.autocomplete(target_tag=country_autocomplete)
    @app_commands.choices(
        casus_belli=[
            app_commands.Choice(name="Területi revízió és történelmi igények", value="Területi revízió"),
            app_commands.Choice(name="Határincidens és provokáció", value="Határincidens"),
            app_commands.Choice(name="Ideológiai keresztesháború", value="Ideológiai háború"),
            app_commands.Choice(name="Megelőző csapás", value="Megelőző csapás"),
        ]
    )
    async def declare(
        self,
        interaction: discord.Interaction,
        target_tag: str,
        casus_belli: app_commands.Choice[str],
        war_name: Optional[str] = None,
    ):
        async with get_session() as session:
            attacker = await self._get_player_country(session, interaction.user.id)
            if not attacker:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            defender = await session.scalar(select(Country).where(Country.tag == target_tag.upper()))
            if not defender or defender.id == attacker.id:
                return await interaction.response.send_message("❌ Érvénytelen célország.", ephemeral=True)

            if attacker.overlord_id and attacker.overlord_id != defender.id:
                lord = await session.get(Country, attacker.overlord_id)
                return await interaction.response.send_message(
                    f"❌ {attacker.name} {('gyarmat' if attacker.subject_type == 'colony' else 'báb')}ként nem üzenhet hadat. "
                    f"Háborúba csak az ura, {lord.name if lord else '?'} viheti; a kiválásra a `/alattvalo fuggetlenseg` való.",
                    ephemeral=True,
                )
            if defender.overlord_id == attacker.id:
                return await interaction.response.send_message(
                    "❌ A saját alattvalód ellen nem indíthatsz háborút. Ha fel akarod szabadítani: `/alattvalo felszabadit`.",
                    ephemeral=True,
                )

            att_prof = await get_or_create_profile(session, attacker.id)
            if att_prof.treaty_restricted:
                return await interaction.response.send_message(
                    "📜 Békeszerződéses fegyverkorlátozás alatt nem indíthatsz támadó háborút! Használd előbb a `/military rearm` parancsot.",
                    ephemeral=True,
                )

            from simulation.nepszovetseg import haborus_ugy, kolcson
            if await kolcson(session, attacker.id):
                return await interaction.response.send_message(
                    "🕊️ Népszövetségi kölcsönt törlesztesz, addig nem üzenhetsz hadat.", ephemeral=True)

            part = lambda *sts: ((War.attacker_id == attacker.id) & (War.defender_id == defender.id)
                                 | (War.attacker_id == defender.id) & (War.defender_id == attacker.id)) & War.status.in_(sts)
            if await session.scalar(select(War.id).where(part("conference")).limit(1)):
                return await interaction.response.send_message("🕊️ Még tart köztetek a békekonferencia.", ephemeral=True)
            gs = await session.scalar(select(GameState).limit(1))
            lejar = (await session.scalar(select(func.max(War.ended_round)).where(part("ended"))))
            if lejar is not None and gs and gs.current_round < lejar + bk.FEGYVERSZUNET_KOR:
                return await interaction.response.send_message(
                    f"🕊️ Fegyverszünet van köztetek, legkorábban a(z) {lejar + bk.FEGYVERSZUNET_KOR}. körben üzenhetsz hadat.", ephemeral=True)

            existing_war = await session.scalar(
                select(War).where(
                    War.status == "active",
                    ((War.attacker_id == attacker.id) & (War.defender_id == defender.id))
                    | ((War.attacker_id == defender.id) & (War.defender_id == attacker.id)),
                )
            )
            if existing_war:
                return await interaction.response.send_message(
                    f"❌ Már folyamatban van egy háború a két ország között (`#{existing_war.id} — {existing_war.name}`).",
                    ephemeral=True,
                )

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            title = war_name[:60] if war_name else f"{attacker.name}–{defender.name} Háború"

            war = War(
                name=title,
                attacker_id=attacker.id,
                defender_id=defender.id,
                casus_belli=casus_belli.value,
                status="active",
                battle_turn=0,
                started_round=rnd,
                min_turn_minutes=WAR_MIN_TURN_MINUTES,
                key_battles_enabled=True,
            )
            session.add(war)
            await session.flush()

            session.add_all([
                WarParticipant(war_id=war.id, country_id=attacker.id, side="attacker", is_leader=True),
                WarParticipant(war_id=war.id, country_id=defender.id, side="defender", is_leader=True),
            ])
            joined_subjects = await add_subjects_to_war(session, war, attacker, defender)
            belepett_szov, behivandok = await szovetsegesek_hadba(session, war, attacker, defender, rnd)

            def_prof = await get_or_create_profile(session, defender.id)
            if not att_prof.treaty_restricted and (att_prof.conscription_rate or 0.015) < 0.025:
                att_prof.conscription_rate = 0.025
            if not def_prof.treaty_restricted and (def_prof.conscription_rate or 0.015) < 0.025:
                def_prof.conscription_rate = 0.025

            session.add(
                RoundLog(
                    round_number=rnd,
                    country_id=attacker.id,
                    event_type="WAR_DECLARED",
                    description=f"{attacker.name} ({attacker.tag}) hadat üzent {defender.name} ({defender.tag}) országának ({casus_belli.value})!",
                )
            )
            nsz_ugy = await haborus_ugy(session, war, attacker, defender, rnd)
            nsz_id = nsz_ugy.id if nsz_ugy else None
            await session.commit()

            embed = discord.Embed(
                title=f"🚨 Hadüzenet: {title} (#{war.id})",
                description=(
                    f"**{attacker.name} ({attacker.tag})** hadat üzent **{defender.name} ({defender.tag})** országának!\n"
                    f"• **Hadüzenet oka:** {casus_belli.value}\n"
                    f"• **Hadműveletek:** támadni a `/war attack` paranccsal lehet. Stratégiai régióknál és döntő áttörésnél "
                    f"**kulcscsata** nyílik, ott a felek RP-terve és a GM dönt."
                    + (f"\n• **Az alattvalók is hadba léptek.** {joined_subjects}" if joined_subjects else "")
                    + (f"\n• **Szövetségük alapján {defender.name} oldalán hadba lépett:** {', '.join(belepett_szov)}"
                       if belepett_szov else "")
                ),
                color=discord.Color.dark_red(),
            )
            from utils.arculat import arculat, diszit
            fajlok = diszit(embed, await arculat(session, attacker))
            await interaction.response.send_message(embed=embed, files=fajlok)
            war_id, war_title = war.id, war.name
            att_nev, def_nev = attacker.name, defender.name

        for oldal, ally_id, nev, tag, uid in behivandok:
            kinek = f"<@{uid}>" if uid else f"**{nev}** (gépi ország, a GM dönt helyette)"
            if oldal == "defender":
                szoveg = (f"📯 {kinek}! Szövetségesedet, **{def_nev}** országot megtámadta **{att_nev}**. "
                          f"A szövetségetek alapján hadba hívnak a **{war_title}** háborúba, a védekező oldalon.")
            else:
                szoveg = (f"📯 {kinek}! Szövetségesed, **{att_nev}** hadat üzent **{def_nev}** országának. "
                          f"Csatlakozol a támadó oldalon a **{war_title}** háborúhoz?")
            try:
                await interaction.followup.send(szoveg, view=CallAllyView(war_id, oldal, ally_id, uid))
            except discord.HTTPException:
                logger.warning("A behívó nem ment ki: %s (%s)", nev, tag)
        if nsz_id:
            from cogs.nepszovetseg import kihirdet_ugyet
            await kihirdet_ugyet(interaction, nsz_id)

    # -----------------------------------------------------------------
    # 2. /war status — Aktív háborúk, Kulcscsaták és frontvonalak állása
    # -----------------------------------------------------------------
    @app_commands.command(name="status", description="Aktív háborúk, nyitott kulcscsaták és az ostromlott régiók állása")
    @app_commands.autocomplete(war_id=active_war_autocomplete)
    async def status(self, interaction: discord.Interaction, war_id: Optional[int] = None):
        async with get_session() as session:
            if war_id:
                w = await session.get(War, war_id)
                wars = [w] if w else []
            else:
                wars = (await session.scalars(select(War).where(War.status.in_(("active", "conference"))))).all()

            if not wars:
                return await interaction.response.send_message("🕊️ Jelenleg nincs aktív háború a világban.", ephemeral=True)

            all_ended = all(w.status == "ended" for w in wars)
            embed = discord.Embed(
                title="📜 Lezárt háború állapota" if all_ended else "⚔️ Aktív háborúk, kulcscsaták és fronthelyzet",
                color=discord.Color.dark_grey() if all_ended else discord.Color.red(),
            )

            for w in wars[:5]:
                att = await session.get(Country, w.attacker_id)
                defn = await session.get(Country, w.defender_id)
                parts = (
                    await session.scalars(select(WarParticipant).where(WarParticipant.war_id == w.id))
                ).all()

                att_allies = []
                def_allies = []
                for p in parts:
                    c = await session.get(Country, p.country_id)
                    if c:
                        if p.side == "attacker":
                            att_allies.append(c.name)
                        else:
                            def_allies.append(c.name)

                occs = (
                    await session.scalars(select(StateOccupation).where(StateOccupation.war_id == w.id))
                ).all()
                occ_lines = []
                for o in occs:
                    st = await session.get(State, o.state_id)
                    occ_c = await session.get(Country, o.occupier_id)
                    if st and occ_c:
                        if o.is_captured:
                            badge = "🚩 elfoglalva"
                        elif o.is_key_battle:
                            badge = f"🔥 **kulcscsata ({o.progress:.0f}%)**, RP-re és GM-döntésre vár"
                        else:
                            badge = f"⚔️ ostrom `{o.progress:.0f}%`"
                        occ_lines.append(f"  └ **{st.name}** ({occ_c.name}): {badge}")

                tempo_txt = f"frissen elfoglalt régió mögé {w.min_turn_minutes} perc várakozás" if (w.min_turn_minutes or 0) > 0 else "nincs várakozás"
                kb_txt = "Aktív" if getattr(w, "key_battles_enabled", True) else "Kikapcsolva"
                val = (
                    f"• **Támadók:** {', '.join(att_allies)}\n• **Védők:** {', '.join(def_allies)}\n"
                    f"• **Hadműveleti ütem:** `{w.battle_turn}. fázis` *({tempo_txt} | Kulcscsaták: {kb_txt})*\n"
                    f"• **Háborús pontszám:** {att.name if att else 'támadó'} `{w.attacker_war_score:.0f}` – {defn.name if defn else 'védő'} `{w.defender_war_score:.0f}`\n"
                    f"• **Háborús fáradtság:** `{w.attacker_exhaustion * 100:.0f}%` / `{w.defender_exhaustion * 100:.0f}%`"
                )
                if w.status == "active" and att and defn:
                    allas = [(c.name, *await bk.kapitulacio_allas(session, w, c)) for c in (att, defn)]
                    val += "\n• **Kapituláció (elvesztett terület / határ):** " + ", ".join(f"{n} `{x * 100:.0f}% / {h * 100:.0f}%`" for n, x, h in allas)
                from database.models import Hadseregcsoport
                frontcs = (await session.scalars(select(Hadseregcsoport).where(Hadseregcsoport.war_id == w.id))).all()
                if frontcs:
                    tagok = {c.id: c.tag for c in (await session.scalars(
                        select(Country).where(Country.id.in_({x.country_id for x in frontcs})))).all()}
                    val += "\n• **A fronton:** " + ", ".join(f"{x.nev} ({tagok.get(x.country_id, '?')})" for x in frontcs[:8])
                if occ_lines:
                    val += "\n" + "\n".join(occ_lines[:10])

                if w.status == "conference":
                    val = "🕊️ **Békekonferencia zajlik:** `/war conference`\n" + val
                embed.add_field(name=f"#{w.id} — {w.name} ({w.casus_belli})", value=val[:1024], inline=False)

            await interaction.response.send_message(embed=embed)

    # -----------------------------------------------------------------
    # 3. /war attack — Hadműveleti támadás (normál advance vagy Kulcscsata nyitása)
    # -----------------------------------------------------------------
    @app_commands.command(name="attack", description="Hadműveleti támadás indítása egy ellenséges régió elfoglalásáért")
    @app_commands.autocomplete(war_id=active_war_autocomplete, target_state=state_autocomplete)
    @app_commands.choices(
        tactic=[
            app_commands.Choice(name="⚔️ Általános frontális offenzíva", value="standard"),
            app_commands.Choice(name="⚡ Villámháborús áttörés (+55% területnyerés, magasabb kockázat)", value="blitzkrieg"),
            app_commands.Choice(name="💥 Felőrlő tüzérségi támadás (-28% saját veszteség, lassabb haladás)", value="attrition"),
            app_commands.Choice(name="⚓ Tengeri partraszállás (csak tengerparti régióra)", value="amphibious"),
        ]
    )
    async def attack(
        self,
        interaction: discord.Interaction,
        war_id: int,
        target_state: str,
        tactic: Optional[app_commands.Choice[str]] = None,
    ):
        await interaction.response.defer()
        async with _TAMADAS_ZAR.setdefault(war_id, asyncio.Lock()):
            await self._tamadas(interaction, war_id, target_state, tactic.value if tactic else "standard")

    async def _tamadas(self, interaction: discord.Interaction, war_id: int, target_state: str, tactic_key: str):
        async with get_session() as session:
            actor = await self._get_player_country(session, interaction.user.id)
            if not actor:
                return await interaction.followup.send("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            war = await session.get(War, war_id)
            if not war or war.status != "active":
                return await interaction.followup.send("❌ Nem található ilyen aktív háború.", ephemeral=True)

            parts = (
                await session.scalars(select(WarParticipant).where(WarParticipant.war_id == war.id))
            ).all()
            part_map = {p.country_id: p.side for p in parts}
            if actor.id not in part_map:
                return await interaction.followup.send(
                    "❌ Az országod nem vesz részt ebben a háborúban!", ephemeral=True
                )

            actor_side = part_map[actor.id]
            enemy_ids = {cid for cid, s in part_map.items() if s != actor_side}

            state = await session.scalar(select(State).where(State.name.ilike(target_state.strip())))
            if not state:
                return await interaction.followup.send(
                    f"❌ Nem található `{target_state}` nevű régió.", ephemeral=True
                )

            if state.country_id not in enemy_ids:
                return await interaction.followup.send(
                    f"❌ A **{state.name}** régió jelenleg nem ellenséges kézen van!", ephemeral=True
                )

            defender = await session.get(Country, state.country_id)
            if not defender:
                return await interaction.followup.send(
                    f"❌ A **{state.name}** régió védő országa nem azonosítható.", ephemeral=True
                )

            occ = await session.scalar(
                select(StateOccupation).where(
                    StateOccupation.war_id == war.id,
                    StateOccupation.state_id == state.id,
                )
            )
            if occ and occ.is_key_battle:
                return await interaction.followup.send(
                    f"🔥 A **{state.name}** régióért már **nyitott Kulcscsata** zajlik!\n"
                    f"Írjátok meg a hadműveleti RP-t (jobbklikk → `Hadi RP bekuldese` vagy `/war battle_rp`), "
                    f"majd egy GM a `/war resolve_battle` paranccsal zárja le az ütközetet!",
                    ephemeral=True,
                )

            env = await get_state_battle_environment(session, state.id)
            if tactic_key == "amphibious" and not env["has_coast"]:
                return await interaction.followup.send(
                    f"❌ A **{state.name}** régió nem rendelkezik tengerparttal partraszálláshoz!", ephemeral=True
                )

            sajat_ids = {cid for cid, s in part_map.items() if s == actor_side}
            if tactic_key != "amphibious":
                if not await _hataros_regio(session, state, sajat_ids):
                    return await interaction.followup.send(
                        f"❌ **{state.name}** nem határos egyetlen régiótokkal sem. Szárazföldön csak szomszédos régiót "
                        f"támadhatsz meg; tengeren túlra partraszállással (`tactic: amphibious`) juthatsz el.",
                        ephemeral=True,
                    )

            varni = await _tamadas_varakozas(session, war, state, sajat_ids)
            if varni:
                return await interaction.followup.send(
                    f"⏳ **{state.name}** egy frissen elfoglalt régió mögött van. A csapatok még berendezkednek, "
                    f"ide **{varni} perc** múlva támadhattok. A front többi szomszédos régióját addig is támadhatjátok.",
                    ephemeral=True,
                )

            metrics = await _evaluate_battle_metrics(
                session, war, actor, defender, actor_side, env, tactic_key, deterministic=True
            )
            att_prof: MilitaryProfile = metrics["att_prof"]
            def_prof: MilitaryProfile = metrics["def_prof"]

            if actor_side == "attacker" and att_prof.treaty_restricted:
                return await interaction.followup.send(
                    "📜 Békeszerződéses fegyverkorlátozás alatt nem vezethetsz támadó hadműveletet! Használd a `/military rearm` parancsot.",
                    ephemeral=True,
                )

            if tactic_key == "amphibious" and metrics["att_sum"]["naval_power"] <= 0:
                return await interaction.followup.send(
                    "❌ Tengeri partraszálláshoz aktív haditengerészeti flottára van szükséged!", ephemeral=True
                )

            # Támadni csak a frontra kiküldött hadseregcsoporttal lehet (csoport nélkül sem a teljes haderővel).
            if not metrics.get("att_front") or not metrics["att_front"]["csoportok"]:
                return await interaction.followup.send(
                    "❌ Erre a frontra még nem küldtél hadseregcsoportot, így nem támadhatsz. "
                    "Az `/attekintes` Hadsereg lapján a Hadseregcsoportok → Kiküldés a frontra gombbal "
                    "(vagy a `/hadseregcsoport kikuld` paranccsal) küldj ki egyet, és azzal támadhatsz. "
                    "Ha még nincs csoportod, ugyanott az Új csoport gombbal hozhatsz létre.",
                    ephemeral=True,
                )

            if metrics["att_theater_power"] <= 5.0:
                return await interaction.followup.send(
                    "❌ Nincs bevethető aktív haderőd ezen a hadszíntéren! Toborozz vagy mozgósíts egységeket (`/military deploy`).",
                    ephemeral=True,
                )

            is_counter_or_flip = bool(occ and (occ.is_captured or part_map.get(occ.occupier_id) != actor_side))
            effective_progress = 0.0 if (not occ or is_counter_or_flip) else float(occ.progress or 0.0)

            kb_reason = _should_trigger_key_battle(war, state, env, def_prof, effective_progress)
            if kb_reason:
                if not occ:
                    occ = StateOccupation(
                        war_id=war.id,
                        state_id=state.id,
                        original_owner_id=defender.id,
                        occupier_id=actor.id,
                        progress=0.0,
                        is_captured=False,
                    )
                    session.add(occ)
                elif is_counter_or_flip:
                    occ.occupier_id = actor.id
                    occ.progress = 0.0
                    occ.is_captured = False
                else:
                    occ.occupier_id = actor.id

                occ.is_key_battle = True
                occ.key_battle_attacker_id = actor.id
                occ.key_battle_tactic = tactic_key
                await session.commit()

                att_mention = f"<@{actor.discord_user_id}>" if actor.discord_user_id else f"**{actor.name}**"
                def_mention = f"<@{defender.discord_user_id}>" if defender.discord_user_id else f"**{defender.name}**"
                est_ratio = metrics["ratio"]
                if est_ratio >= 1.35:
                    outlook = "⚔️ A támadó jóval erősebb. A védők csak nagyon jó RP-taktikával tarthatják a vonalat."
                elif est_ratio >= 0.95:
                    outlook = "⚖️ Az erők kiegyenlítettek, a két fél hadműveleti RP-je dönt."
                else:
                    outlook = "🛡️ A védők erős állásban vannak. A támadónak merész bekerítő vagy áttörő RP-terv kell."

                embed = discord.Embed(
                    title=f"🔥 Kulcscsata: {state.name} ({war.name})",
                    description=(
                        f"**Kiváltó ok:** {kb_reason}\n"
                        f"**Hadszíntér:** `{env['dominant_terrain']}` (`{env['terrain_mult']}x` védelem) | "
                        f"**Taktika:** `{metrics['tactic_cfg']['name']}`\n\n"
                        f"**Előzetes vezérkari helyzetkép:**\n"
                        f"• Támadó (**{actor.tag}**): `{metrics['att_pwr']:,.0f}` harcérték | Haditerv: `{metrics['plan_txt']}`\n"
                        f"• Védő (**{defender.tag}**): `{metrics['def_pwr']:,.0f}` harcérték | Erőd: `{def_prof.fortification_level}/10`\n"
                        f"• **Helyzetértékelés:** {outlook}\n\n"
                        f"📜 **Teendő:** {att_mention} és {def_mention} írjátok meg a hadműveleti RP-t, "
                        f"és csatoljátok (jobbklikk → Alkalmazások → `Hadi RP bekuldese`, vagy `/war battle_rp`). "
                        f"Utána egy GM a `/war resolve_battle` paranccsal vagy az alsó gombokkal bírálja el."
                    ),
                    color=discord.Color.gold(),
                )
                await interaction.followup.send(
                    content=f"{att_mention} {def_mention}",
                    embed=embed,
                    view=KeyBattleQuickView(occ.id),
                )
                await orszagnak_kuld(
                    interaction.client, defender,
                    f"🔥 **{actor.name}** megtámadta a(z) **{state.name}** régiódat, és kulcscsata kezdődött! "
                    "Írd meg ide a védelmi terved: `/war battle_rp`.",
                    kiveve=interaction.channel_id, embed=embed)
                return

            live_metrics = await _evaluate_battle_metrics(
                session, war, actor, defender, actor_side, env, tactic_key, deterministic=False
            )

            if not occ:
                occ = StateOccupation(
                    war_id=war.id,
                    state_id=state.id,
                    original_owner_id=defender.id,
                    occupier_id=actor.id,
                    progress=0.0,
                    is_captured=False,
                )
                session.add(occ)
            elif is_counter_or_flip and live_metrics["ratio"] >= 0.80:
                occ.occupier_id = actor.id
                occ.progress = 0.0
                occ.is_captured = False
            elif not is_counter_or_flip:
                occ.occupier_id = actor.id

            embed = await _finalize_combat_outcome(
                session, war, state, occ, actor, defender, actor_side, env, live_metrics
            )
            kid = await bk.kapitulacio_ellenorzes(session, war)
            await session.commit()
            await interaction.followup.send(embed=embed)
        await kapitulacio_utan(interaction, kid)

    # -----------------------------------------------------------------
    # 4. /war battle_rp — Hadi RP csatolása nyitott Kulcscsatához
    # -----------------------------------------------------------------
    @app_commands.command(name="battle_rp", description="Hadműveleti RP-parancs csatolása a folyamatban lévő kulcscsatához")
    @app_commands.describe(rp_order="A hadműveleti terved, bekerítés vagy védelmi ellenlökés rövid összefoglalója")
    async def battle_rp(self, interaction: discord.Interaction, rp_order: str):
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            attached = await self._attach_rp_to_active_key_battle(session, country, rp_order)
            if not attached:
                return await interaction.response.send_message(
                    "ℹ️ Jelenleg nincs országodat érintő nyitott kulcscsata.", ephemeral=True
                )
            await session.commit()

        await interaction.response.send_message(
            f"🎖️ **{country.name}** hadműveleti RP-parancsa rögzítve lett:\n• {attached}",
            ephemeral=True,
        )

    # -----------------------------------------------------------------
    # 5. /war resolve_battle & /war key_battle — GM Kulcscsata irányítás
    # -----------------------------------------------------------------
    @app_commands.command(name="resolve_battle", description="[GM] Nyitott kulcscsata elbírálása és lezárása RP-módosítókkal")
    @app_commands.autocomplete(battle_id=key_battle_autocomplete)
    @app_commands.describe(
        battle_id="A lezárandó kulcscsata kiválasztása",
        attacker_rp_percent="Támadó RP-bónusz százalékban (-30 .. +30, pl. 15)",
        defender_rp_percent="Védő RP-bónusz százalékban (-30 .. +30, pl. 10)",
        gm_summary="Rövid haditudósítás / GM indoklás a csata kimeneteléről",
    )
    @gm_only()
    async def resolve_battle(
        self,
        interaction: discord.Interaction,
        battle_id: str,
        attacker_rp_percent: float = 0.0,
        defender_rp_percent: float = 0.0,
        gm_summary: Optional[str] = None,
    ):
        if not (-30.0 <= attacker_rp_percent <= 30.0) or not (-30.0 <= defender_rp_percent <= 30.0):
            return await interaction.response.send_message(
                "❌ Az RP-bónuszok `-30%` és `+30%` között lehetnek!", ephemeral=True
            )

        try:
            occ_id = int(battle_id)
        except ValueError:
            return await interaction.response.send_message("❌ Érvénytelen csataazonosító.", ephemeral=True)

        await interaction.response.defer()

        async with _KEY_BATTLE_LOCK:
            async with get_session() as session:
                occ = await session.get(StateOccupation, occ_id)
                if not occ or not occ.is_key_battle:
                    return await interaction.followup.send(
                        "❌ Ez a kulcscsata már nem aktív vagy nem található.", ephemeral=True
                    )

                war = await session.get(War, occ.war_id)
                state = await session.get(State, occ.state_id)
                actor = await session.get(Country, occ.key_battle_attacker_id or occ.occupier_id)
                defender = await session.get(Country, state.country_id) if state else None
                if not war or not state or not actor or not defender:
                    return await interaction.followup.send("❌ Hiányzó háborús adatok.", ephemeral=True)

                parts = (
                    await session.scalars(select(WarParticipant).where(WarParticipant.war_id == war.id))
                ).all()
                part_map = {p.country_id: p.side for p in parts}
                actor_side = part_map.get(actor.id, "attacker")

                att_bonus = attacker_rp_percent / 100.0
                def_bonus = defender_rp_percent / 100.0

                env = await get_state_battle_environment(session, state.id)
                metrics = await _evaluate_battle_metrics(
                    session,
                    war,
                    actor,
                    defender,
                    actor_side,
                    env,
                    occ.key_battle_tactic or "standard",
                    att_rp_bonus=att_bonus,
                    def_rp_bonus=def_bonus,
                    deterministic=False,
                )
                embed = await _finalize_combat_outcome(
                    session,
                    war,
                    state,
                    occ,
                    actor,
                    defender,
                    actor_side,
                    env,
                    metrics,
                    is_key_battle_resolution=True,
                    att_rp_bonus=att_bonus,
                    def_rp_bonus=def_bonus,
                    gm_summary=gm_summary,
                )
                kid = await bk.kapitulacio_ellenorzes(session, war)
                await session.commit()

        await interaction.followup.send(embed=embed)
        await kulcscsata_vege(interaction, state, embed, actor, defender)
        await kapitulacio_utan(interaction, kid)

    @app_commands.command(name="battle_inspect", description="[GM] Nyitott kulcscsatához beküldött támadó és védő RP-jelentések megtekintése")
    @app_commands.autocomplete(battle_id=key_battle_autocomplete)
    @gm_only()
    async def battle_inspect(self, interaction: discord.Interaction, battle_id: str):
        try:
            occ_id = int(battle_id)
        except ValueError:
            return await interaction.response.send_message("❌ Érvénytelen csataazonosító.", ephemeral=True)

        async with get_session() as session:
            occ = await session.get(StateOccupation, occ_id)
            if not occ or not occ.is_key_battle:
                return await interaction.response.send_message("❌ Nincs ilyen nyitott Kulcscsata.", ephemeral=True)
            state = await session.get(State, occ.state_id)
            att = await session.get(Country, occ.key_battle_attacker_id or occ.occupier_id)
            defn = await session.get(Country, state.country_id) if state else None

            embed = discord.Embed(
                title=f"📋 Kulcscsata RP-jelentések — {state.name if state else '?'}",
                color=discord.Color.purple(),
            )
            embed.add_field(
                name=f"⚔️ Támadó RP ({att.tag if att else '?'})",
                value=(occ.attacker_rp_notes or "*Még nem érkezett támadó RP-jelentés.*")[:1024],
                inline=False,
            )
            embed.add_field(
                name=f"🛡️ Védő RP ({defn.tag if defn else '?'})",
                value=(occ.defender_rp_notes or "*Még nem érkezett védő RP-jelentés.*")[:1024],
                inline=False,
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)

    # -----------------------------------------------------------------
    # 6. /war call_ally & /war offer_peace
    # -----------------------------------------------------------------
    @app_commands.command(name="call_ally", description="Szövetséges ország behívása egy folyamatban lévő háborúba")
    @app_commands.autocomplete(war_id=active_war_autocomplete, ally_tag=country_autocomplete)
    async def call_ally(self, interaction: discord.Interaction, war_id: int, ally_tag: str):
        async with get_session() as session:
            caller = await self._get_player_country(session, interaction.user.id)
            if not caller:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            war = await session.get(War, war_id)
            if not war or war.status != "active":
                return await interaction.response.send_message("❌ Nincs ilyen aktív háború.", ephemeral=True)

            part = await session.scalar(
                select(WarParticipant).where(WarParticipant.war_id == war.id, WarParticipant.country_id == caller.id)
            )
            if not part:
                return await interaction.response.send_message("❌ Nem veszel részt ebben a háborúban.", ephemeral=True)

            ally = await session.scalar(select(Country).where(Country.tag == ally_tag.upper()))
            if not ally or ally.id == caller.id:
                return await interaction.response.send_message("❌ Érvénytelen szövetséges ország.", ephemeral=True)

            already = await session.scalar(
                select(WarParticipant).where(WarParticipant.war_id == war.id, WarParticipant.country_id == ally.id)
            )
            if already:
                return await interaction.response.send_message(f"ℹ️ **{ally.name}** már benne van ebben a háborúban.", ephemeral=True)

            mention = f"<@{ally.discord_user_id}>" if ally.discord_user_id else f"**{ally.name}** vezetője"
            view = CallAllyView(war.id, part.side, ally.id, ally.discord_user_id)
            await interaction.response.send_message(
                f"📯 {mention}! **{caller.name} ({caller.tag})** hadba hívja országodat a **{war.name}** háborúba!",
                view=view,
            )

    async def _fo_hadviselo(self, session: AsyncSession, user_id: int, war_id: int):
        """(ország, háború, hiba): csak a két fő hadviselő köthet békét."""
        c = await self._get_player_country(session, user_id)
        if not c:
            return None, None, "❌ Nincs hozzád rendelt ország."
        war = await session.get(War, war_id)
        if not war or war.status != "active":
            return c, None, "❌ Nincs ilyen aktív háború."
        if c.id not in (war.attacker_id, war.defender_id):
            return c, war, "❌ Csak a háború két fő hadviselője köthet békét."
        return c, war, None

    @app_commands.command(name="offer_peace", description="Békekonferencia kérése vagy megadás követelése (az AI azonnal válaszol)")
    @app_commands.autocomplete(war_id=active_war_autocomplete)
    @app_commands.choices(terms=[
        app_commands.Choice(name="🕊️ Békekonferencia (közösen egyeztek meg a feltételekről)", value="conference"),
        app_commands.Choice(name="🏳️ Megadás követelése (a győztesek pontokból követelnek)", value="surrender"),
    ])
    async def offer_peace(self, interaction: discord.Interaction, war_id: int, terms: app_commands.Choice[str]):
        await interaction.response.defer()
        async with get_session() as session:
            en, war, hiba = await self._fo_hadviselo(session, interaction.user.id, war_id)
            if hiba:
                return await interaction.followup.send(hiba, ephemeral=True)
            ellen = await session.get(Country, war.defender_id if en.id == war.attacker_id else war.attacker_id)
            if ellen.discord_user_id:
                szoveg = (f"🕊️ **{en.name}** békét ajánl **{ellen.name}** országának ({war.name}).\n**{FELTETEL[terms.value]}.**\n"
                          "Az ajánlat 48 óráig él.")
                uid, ajanlo_id, wid = ellen.discord_user_id, en.id, war.id
            else:
                if terms.value == "surrender":
                    igen, ok = await bk.ai_megadas(session, war, ellen)
                    if not igen:
                        return await interaction.followup.send(f"⚔️ **{ellen.name}** (AI) elutasította: {ok}.")
                r = await bekekotes(session, war, en.id, terms.value)
                await session.commit()
                uid, nev = None, ellen.name
        if uid:
            await interaction.followup.send(f"<@{uid}> {szoveg}", view=ajanlat_view(wid, ajanlo_id, terms.value))
            return await dm(self.bot, uid, szoveg, view=ajanlat_view(wid, ajanlo_id, terms.value))
        if terms.value == "conference":
            return await targyalas_kihirdet(interaction, r["kid"], f"🕊️ **{nev}** (AI) asztalhoz ült.")
        if "kid" in r:
            return await kihirdet(interaction, r["kid"], f"🏳️ **{nev}** (AI) megadta magát.")
        await interaction.followup.send(r["szoveg"])

    @app_commands.command(name="surrender", description="Megadod magad: a győztesek békekonferencián döntenek a feltételekről")
    @app_commands.autocomplete(war_id=active_war_autocomplete)
    async def surrender(self, interaction: discord.Interaction, war_id: int):
        async with get_session() as session:
            en, war, hiba = await self._fo_hadviselo(session, interaction.user.id, war_id)
            if hiba:
                return await interaction.response.send_message(hiba, ephemeral=True)
            pont = float((war.defender_war_score if en.id == war.attacker_id else war.attacker_war_score) or 0.0)
            await interaction.response.send_message(
                f"🏳️ Biztosan megadod magad ebben a háborúban: **{war.name}**?\nA győztesek **{max(25.0, pont):.0f} pontból** követelhetnek "
                "(1 pont az országod 1%-a). A döntésükbe nem szólhatsz bele, és nem vonható vissza. Ha a végsőkig harcolsz és "
                "kapitulálsz, 100 pontjuk lesz.", view=MegadasView(war.id, en.id, interaction.user.id), ephemeral=True)

    @app_commands.command(name="conference", description="A folyamatban lévő békekonferenciák állása és a követelések")
    async def conference(self, interaction: discord.Interaction):
        await interaction.response.defer()
        async with get_session() as session:
            lista = [(await targyalas_embed(session, k), targyalas_panel(k)) if k.nyertes_oldal == "kozos"
                     else (await konferencia_embed(session, k), panel(k.id)) for k in (await session.scalars(
                select(bk.Bekekonferencia).where(bk.Bekekonferencia.status == "nyitott").limit(5))).all()]
        if not lista:
            return await interaction.followup.send("🕊️ Most nem zajlik békekonferencia.", ephemeral=True)
        for e, v in lista:
            await interaction.followup.send(embed=e, view=v)

    # -----------------------------------------------------------------
    # 7. GM PARANCSOK: Ütemezés, Régióátadás, Kényszerített béke
    # -----------------------------------------------------------------
    @app_commands.command(name="set_tempo", description="[GM] Várakozás a frissen elfoglalt régiók mögött, és kulcscsaták beállítása")
    @app_commands.describe(minutes_between_attacks="Hány percet kell várni, mielőtt elfoglalt régióból tovább lehet támadni (0 = nincs)")
    @app_commands.autocomplete(war_id=active_war_autocomplete)
    @gm_only()
    async def set_tempo(
        self,
        interaction: discord.Interaction,
        war_id: int,
        minutes_between_attacks: int,
        key_battles_enabled: Optional[bool] = None,
    ):
        if minutes_between_attacks < 0:
            return await interaction.response.send_message("❌ A perc nem lehet negatív.", ephemeral=True)

        async with get_session() as session:
            war = await session.get(War, war_id)
            if not war:
                return await interaction.response.send_message("❌ Nincs ilyen háború.", ephemeral=True)

            war.min_turn_minutes = minutes_between_attacks
            if key_battles_enabled is not None:
                war.key_battles_enabled = key_battles_enabled
            await session.commit()

            txt = f"{minutes_between_attacks} perc" if minutes_between_attacks > 0 else "nincs"
            kb_txt = "Engedélyezve" if getattr(war, "key_battles_enabled", True) else "Kikapcsolva"
            await interaction.response.send_message(
                f"⏱️ A **{war.name}** beállításai frissítve: várakozás a frissen elfoglalt régiók mögött = **{txt}**, Kulcscsaták = **{kb_txt}**."
            )

    @app_commands.command(name="transfer_state", description="[GM] Régió átadása másik országnak (béke, revízió, egyezmény)")
    @app_commands.autocomplete(state_name=state_autocomplete, new_owner_tag=country_autocomplete)
    @gm_only()
    async def transfer_state(self, interaction: discord.Interaction, state_name: str, new_owner_tag: str, reason: str = "Nemzetközi szerződés"):
        async with get_session() as session:
            state = await session.scalar(select(State).where(State.name.ilike(state_name.strip())))
            if not state:
                return await interaction.response.send_message(f"❌ Nem található `{state_name}` régió.", ephemeral=True)

            new_owner = await session.scalar(select(Country).where(Country.tag == new_owner_tag.upper()))
            if not new_owner:
                return await interaction.response.send_message(f"❌ Nem található `{new_owner_tag.upper()}` ország.", ephemeral=True)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            info = await transfer_state_ownership(session, state, new_owner, rnd, reason)
            await session.commit()

            await interaction.response.send_message(
                f"🗺️ **Területi változás ({reason}):** **{info['state_name']}** átkerült "
                f"**{info['old_owner_tag']}** → **{info['new_owner_name']} ({info['new_owner_tag']})** fennhatósága alá!\n"
                f"• Átcsatolt lakosság: `{info['population']:,}` fő | Acél: `{info['steel']:.0f}` | Olaj: `{info['oil']:.0f}` | Alumínium: `{info['aluminium']:.0f}` | Kikötők: `{info['coastal']}`."
            )

    @app_commands.command(name="force_peace", description="[GM] Aktív háború azonnali lezárása")
    @app_commands.autocomplete(war_id=active_war_autocomplete)
    @gm_only()
    async def force_peace(self, interaction: discord.Interaction, war_id: int):
        async with get_session() as session:
            war = await session.get(War, war_id)
            if not war or war.status != "active":
                return await interaction.response.send_message("❌ Nincs ilyen aktív háború.", ephemeral=True)

            war.status = "ended"
            gs = await session.scalar(select(GameState).limit(1))
            war.ended_round = gs.current_round if gs else None
            await session.execute(
                text("DELETE FROM state_occupations WHERE war_id = :wid AND is_captured = 0"),
                {"wid": war.id},
            )
            await session.commit()
            await interaction.response.send_message(f"🕊️ **[GM]** A **{war.name}** háború azonnali békével lezárult (a lezáratlan ostromok törölve).")

    @app_commands.command(name="gm_leader", description="[GM] Egy oldal vezetőjének cseréje: ő köt békét, és az ő területén múlik a kapituláció")
    @app_commands.describe(war_id="Melyik háború", uj_vezeto="A háború egyik résztvevője, ő vezeti ezután az oldalát",
                           uj_nev="A háború új neve (elhagyható)")
    @app_commands.autocomplete(war_id=active_war_autocomplete, uj_vezeto=resztvevo_autocomplete)
    @gm_only()
    async def gm_leader(self, interaction: discord.Interaction, war_id: int, uj_vezeto: str,
                        uj_nev: Optional[app_commands.Range[str, 1, 100]] = None):
        await interaction.response.defer()
        async with ZAR:
            async with get_session() as session:
                war = await session.get(War, war_id)
                if not war or war.status != "active":
                    return await interaction.followup.send("❌ Nincs ilyen aktív háború (békekonferencia alatt nem cserélhető vezető).", ephemeral=True)
                uj = await session.scalar(select(Country).where(Country.tag == uj_vezeto.strip().upper()))
                resztvevok = (await session.scalars(select(WarParticipant).where(WarParticipant.war_id == war.id))).all()
                resz = next((p for p in resztvevok if uj and p.country_id == uj.id), None)
                if not resz:
                    return await interaction.followup.send("❌ Ez az ország nem vesz részt ebben a háborúban.", ephemeral=True)
                mezo = "attacker_id" if resz.side == "attacker" else "defender_id"
                regi = await session.get(Country, getattr(war, mezo))
                if regi.id == uj.id and not uj_nev:
                    return await interaction.followup.send(f"ℹ️ Ezt az oldalt már **{uj.name}** vezeti.", ephemeral=True)
                setattr(war, mezo, uj.id)
                for p in resztvevok:
                    if p.side == resz.side:
                        p.is_leader = p.country_id == uj.id
                if uj_nev:
                    war.name = uj_nev.strip() or war.name
                gs = await session.scalar(select(GameState).limit(1))
                session.add(RoundLog(round_number=gs.current_round if gs else 1, country_id=uj.id, event_type="WAR",
                                     description=f"{war.name}: a {'támadók' if resz.side == 'attacker' else 'védők'} vezetője {uj.name} (eddig {regi.name})"))
                veszett, hatar = await bk.kapitulacio_allas(session, war, uj)
                nev = war.name
                await session.commit()
        await interaction.followup.send(
            f"👑 **[GM]** A **{nev}** {'támadóit' if resz.side == 'attacker' else 'védőit'} mostantól **{uj.name}** vezeti"
            + (f" **{regi.name}** helyett" if regi.id != uj.id else "") + ". Ő tárgyal a békéről, és ezen az oldalon az ő kapitulációja zárja le a háborút "
            f"(most a területe {veszett * 100:.0f}%-a veszett el, a határ {hatar * 100:.0f}%).")

    @app_commands.command(name="gm_conference", description="[GM] Békekonferencia megnyitása vagy megszakítása (utána a háború folytatódik)")
    @app_commands.describe(muvelet="Megnyitás vagy megszakítás", vesztes_tag="A vesztes fő hadviselő (csak megnyitáskor)",
                           pontok="A győztesek pontkerete, 5-200 (csak megnyitáskor)")
    @app_commands.choices(muvelet=[app_commands.Choice(name="Megnyitás", value="nyit"),
                                   app_commands.Choice(name="Megszakítás (a háború folytatódik)", value="szakit")])
    @app_commands.autocomplete(war_id=nyitott_haboru_autocomplete, vesztes_tag=country_autocomplete)
    @gm_only()
    async def gm_conference(self, interaction: discord.Interaction, war_id: int, muvelet: app_commands.Choice[str],
                            vesztes_tag: Optional[str] = None, pontok: app_commands.Range[int, 5, 200] = 100):
        await interaction.response.defer()
        async with ZAR:
            async with get_session() as session:
                war = await session.get(War, war_id)
                if muvelet.value == "szakit":
                    k = await session.scalar(select(bk.Bekekonferencia).where(
                        bk.Bekekonferencia.war_id == war_id, bk.Bekekonferencia.status == "nyitott"))
                    if not k or not war:
                        return await interaction.followup.send("❌ Ebben a háborúban nem zajlik konferencia.", ephemeral=True)
                    k.status, k.soros, war.status = "megszakitva", None, "active"
                    nev = war.name
                    await session.commit()
                    return await interaction.followup.send(f"⚔️ **[GM]** A békekonferencia megszakadt, a **{nev}** folytatódik.")
                if not war or war.status != "active":
                    return await interaction.followup.send("❌ Nincs ilyen aktív háború.", ephemeral=True)
                vesztes = await session.scalar(select(Country).where(Country.tag == (vesztes_tag or "").upper()))
                if not vesztes or vesztes.id not in (war.attacker_id, war.defender_id):
                    return await interaction.followup.send("❌ Add meg a vesztest: a háború egyik fő hadviselője legyen.", ephemeral=True)
                k = await bk.megnyit(session, war, "attacker" if vesztes.id == war.defender_id else "defender", float(pontok), "GM-döntés")
                kid = k.id if k else None
                await session.commit()
            if kid is None:
                return await interaction.followup.send("⛓️ A függetlenségi háború elbukott, az alattvaló az ura kezén marad.")
            await kihirdet(interaction, kid, "🕊️ **[GM]** Békekonferencia nyílt.")


async def setup(bot: commands.Bot):
    await bot.add_cog(WarCog(bot))

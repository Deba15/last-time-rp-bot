"""Gépi (játékos nélküli) országok körönkénti döntései.

Körzárás után, az új kör elején fut le, ugyanazokkal a szabályokkal, mint a játékosoké:
költségvetés igazítása, adósságtörlesztés, kutatás indítása, beruházás az építési
kapacitás erejéig, hadiipari gyártósorok és alakulatok felállítása.

Gépi ország: nincs hozzárendelt Discord-felhasználó és aktív (nem feloszlott, nem
megszállt). Az alattvalók (gyarmat, báb) csak a gazdaságukkal foglalkoznak, hadsereget
az uruk tart helyettük.

Minden ország külön próbálkozik: ha egynél hiba van, a többi és maga a körzárás megy tovább.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Set

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from database.models import Budget, Country, GameState, RoundLog, TechProject
from simulation.utils import clamp, nz
from utils.formatters import format_currency

logger = logging.getLogger(__name__)

# --- költségvetés (a GDP arányában) -----------------------------------------
HADUGY_BEKE = 0.025
HADUGY_HABORU = 0.08
HADUGY_ALATTVALO = 0.01
HADUGY_KORLATOZOTT = 0.015      # békeszerződéses fegyverkorlátozás alatt
LEPES = 0.005                   # körönként ennyivel mozdít egy tételen
MIN_ARANY = 0.005
FELSO = {"education_ratio": 0.05, "infrastructure_ratio": 0.04, "healthcare_ratio": 0.04,
         "research_ratio": 0.03, "welfare_ratio": 0.045}

# --- tartalék és költés --------------------------------------------------------
TARTALEK_BEKE = 0.05            # a GDP ennyi része marad a kincstárban
TARTALEK_HABORU = 0.10
KUTATAS_KERET = 0.25            # a szabad pénz legfeljebb ennyi része megy kutatásra
HADSEREG_KERET = 0.30           # ...és ennyi alakulatok felállítására
MIN_BERUHAZAS = 0.004           # a GDP ennyi része alatt nem éri meg beruházni

# --- hadsereg ------------------------------------------------------------------
# a fenntartás a hadügyi keret legfeljebb ennyi része legyen
FENNTARTAS_ARANY = 0.85
MAX_UJ_BEKE = 4
MAX_UJ_HABORU = 12
SOROK_BEKE = {"gyalogsagi": 20.0, "tuzerseg": 10.0}
SOROK_HABORU = {"gyalogsagi": 45.0, "tuzerseg": 25.0, "pancelos": 15.0, "repulo": 10.0}

# kutatás: melyik hatás mennyit ér egy gépi kormánynak
KUTATAS_SULY = {"growth": 3.0, "rp": 2.5, "stab": 2.0, "prod": 1.5, "steel": 1.0, "alu": 1.0, "oil": 1.0,
                "rubber": 0.8, "inf": 1.2, "arm": 0.8, "air": 0.6, "nav": 0.5, "strat": 0.3, "cipher": 0.3,
                "elec": 0.3, "air_def": 0.3, "nuclear": 0.0}


def _jatekos_nelkul(c: Country) -> bool:
    return not c.discord_user_id and (c.status or "active") == "active"


async def _haboruban(session: AsyncSession) -> Set[int]:
    try:
        from cogs.war import War, WarParticipant
    except Exception:
        return set()
    sorok = await session.execute(
        select(WarParticipant.country_id).join(War, War.id == WarParticipant.war_id).where(War.status == "active"))
    return {r[0] for r in sorok.all()}


# ---------------------------------------------------------------------------
# 1. Költségvetés
# ---------------------------------------------------------------------------

async def _koltsegvetes(session: AsyncSession, c: Country, kor: int, haboruban: bool, korlatozott: bool) -> List[str]:
    from simulation.economy import get_or_create_economic_policy
    pol = await get_or_create_economic_policy(session, c.id)
    gdp = max(1.0, float(c.gdp or 0.0))
    elozo = await session.scalar(select(Budget).where(Budget.country_id == c.id, Budget.round_number == kor - 1))
    egyenleg = float(elozo.balance) if elozo is not None else 0.0
    adossag = float(c.national_debt or 0.0) / gdp
    jegyzet: List[str] = []

    if c.overlord_id:
        cel_had = HADUGY_ALATTVALO
    elif korlatozott:
        cel_had = HADUGY_KORLATOZOTT
    else:
        cel_had = HADUGY_HABORU if haboruban else HADUGY_BEKE
    regi_had = float(pol.military_ratio or 0.02)
    if haboruban:
        pol.military_ratio = max(regi_had, cel_had)
    elif regi_had > cel_had:
        pol.military_ratio = max(cel_had, regi_had - 0.01)
    else:
        pol.military_ratio = min(cel_had, regi_had + 0.01)

    tetelek = ("education_ratio", "infrastructure_ratio", "healthcare_ratio", "research_ratio", "welfare_ratio")
    if egyenleg < 0 or adossag > 0.40:
        for t in tetelek:
            setattr(pol, t, max(MIN_ARANY, float(getattr(pol, t) or 0.02) - LEPES))
        if pol.military_ratio > cel_had * 0.6 and not haboruban:
            pol.military_ratio = max(MIN_ARANY, pol.military_ratio - LEPES)
        jegyzet.append("megszorítás")
    elif egyenleg > gdp * 0.03 and adossag < 0.20:
        for t in ("education_ratio", "infrastructure_ratio", "healthcare_ratio"):
            setattr(pol, t, min(FELSO[t], float(getattr(pol, t) or 0.02) + LEPES))
        jegyzet.append("bővülő kiadások")
    if abs(pol.military_ratio - regi_had) > 1e-9:
        jegyzet.append(f"hadügy {regi_had * 100:.1f}% → {pol.military_ratio * 100:.1f}%")
    return jegyzet


# ---------------------------------------------------------------------------
# 2. Adósság
# ---------------------------------------------------------------------------

def _torlesztes(c: Country) -> Optional[str]:
    gdp = max(1.0, float(c.gdp or 0.0))
    adossag = float(c.national_debt or 0.0)
    szabad = float(c.treasury or 0.0) - gdp * 0.10
    if adossag <= 0 or szabad <= 0:
        return None
    osszeg = min(adossag, szabad * 0.5)
    if osszeg < gdp * 0.002:
        return None
    c.treasury = float(c.treasury or 0.0) - osszeg
    c.national_debt = max(0.0, adossag - osszeg)
    return f"törlesztés {format_currency(osszeg, c.currency_symbol or '$')}"


# ---------------------------------------------------------------------------
# 3. Kutatás
# ---------------------------------------------------------------------------

async def _kutatas(session: AsyncSession, c: Country, keret: float, partmenti: bool) -> List[str]:
    from cogs.research import current_game_year, get_max_research_slots, researched_set
    from simulation.tech_tree import available, cost_and_rp

    futo = (await session.scalars(select(TechProject).where(TechProject.country_id == c.id))).all()
    szabad_hely = get_max_research_slots(c) - len(futo)
    if szabad_hely <= 0 or keret <= 0:
        return []
    have = await researched_set(session, c.id)
    ev = await current_game_year(session)
    gdp = float(c.gdp or 0.0)
    futok = {p.tech_key for p in futo}

    jeloltek = []
    for t in available(have):
        if t["key"] in futok:
            continue
        calc = cost_and_rp(t["key"], ev, gdp)
        if calc["years_ahead"]:
            continue    # előrefutó kutatás drága, a gépi kormány kivárja
        ertek = 0.0
        for hatas, v in t["fx"].items():
            suly = KUTATAS_SULY.get(hatas, 0.3)
            if hatas == "nav" and not partmenti:
                suly = 0.0
            ertek += suly * (1.0 if v > 0 else 0.0)
        if ertek <= 0:
            continue
        jeloltek.append((ertek / max(0.5, t["cost"]), -t["year"], t, calc))
    jeloltek.sort(key=lambda x: (x[0], x[1]), reverse=True)

    inditott = []
    for _, _, t, calc in jeloltek[:szabad_hely]:
        if calc["cost"] > keret or calc["cost"] > float(c.treasury or 0.0):
            continue
        c.treasury = float(c.treasury or 0.0) - calc["cost"]
        keret -= calc["cost"]
        session.add(TechProject(country_id=c.id, tech_key=t["key"], progress_rp=0.0,
                                required_rp=calc["required_rp"], is_licensed=False))
        inditott.append(t["name"])
    return [f"kutatás: {', '.join(inditott)}"] if inditott else []


# ---------------------------------------------------------------------------
# 4. Hadsereg
# ---------------------------------------------------------------------------

async def _hadsereg(session: AsyncSession, c: Country, keret: float, haboruban: bool) -> List[str]:
    from cogs.military import (UNIT_CATALOG, EQUIPMENT_TIERS, calculate_manpower_stats, calculate_military_summary,
                               get_country_resources, get_or_create_unit)
    from simulation import hadiipar as hi
    from simulation.economy import get_or_create_economic_policy

    jegyzet: List[str] = []
    summary = await calculate_military_summary(session, c)
    profile = summary["profile"]
    tech = float(c.technology_level or 0.0)
    res = await get_country_resources(session, c.id)
    partmenti = (res.get("coastal_provinces", 0) or 0) > 0

    # gyártósorok: ha nincs beállítva, vagy háború/béke váltás van
    a = await hi.allapot(session, c)
    cel_sorok = dict(SOROK_HABORU if haboruban else SOROK_BEKE)
    if tech < 1.5:
        cel_sorok.pop("pancelos", None)
    if float(res.get("aluminium", 0) or 0) <= 0 or tech < 2.0:
        cel_sorok.pop("repulo", None)
    if sorok_kulonbozik(hi.sorok(a), cel_sorok):
        hi.set_sorok(a, cel_sorok)
        jegyzet.append("hadiipar: " + ("háborús termelés" if haboruban else "békeidős termelés"))

    # mennyi fenntartást bír el a hadügyi keret
    pol = await get_or_create_economic_policy(session, c.id)
    gdp = float(c.gdp or 0.0)
    birhato = gdp * float(pol.military_ratio or 0.02) * FENNTARTAS_ARANY
    fenntartas = float(summary.get("upkeep", 0.0) or 0.0)
    if not haboruban and fenntartas >= birhato:
        return jegyzet

    # mit állít fel: gyalogság és tüzérség 3:1, páncélos háborúban, ha van tech hozzá
    tier_cfg = EQUIPMENT_TIERS.get(profile.equipment_tier or "standard", EQUIPMENT_TIERS["standard"])
    terv = ["infantry", "infantry", "infantry", "field_artillery"]
    if haboruban and tech >= 1.5:
        terv.append("armored_car")
    _, _, szabad_mp = await calculate_manpower_stats(session, c, profile)
    max_uj = MAX_UJ_HABORU if haboruban else MAX_UJ_BEKE
    infra_kedv = min(0.15, float(c.infrastructure_level or 1.0) * 0.015)

    felallitott: Dict[str, int] = {}
    i = 0
    probalkozas = 0
    while sum(felallitott.values()) < max_uj and probalkozas < max_uj * 3:
        probalkozas += 1
        kod = terv[i % len(terv)]
        i += 1
        spec = UNIT_CATALOG.get(kod)
        if not spec or tech < float(spec["min_tech"]):
            continue
        if profile.treaty_restricted and spec.get("banned_by_treaty"):
            continue
        if not haboruban and fenntartas + float(spec["upkeep"]) > birhato:
            break
        if szabad_mp < spec["manpower"]:
            break
        igeny = hi.egyseg_igeny(kod, spec, tier_cfg["cost_mult"])
        if hi.hiany(a, igeny, 1):
            continue
        ar = hi.kikepzesi_koltseg(spec, tier_cfg["cost_mult"], kod) * (1.0 - infra_kedv)
        if ar > keret or ar > float(c.treasury or 0.0):
            break
        rec = await get_or_create_unit(session, c.id, kod)
        c.treasury = float(c.treasury or 0.0) - ar
        keret -= ar
        hi.levon(a, igeny, 1)
        rec.training_count = (rec.training_count or 0) + 1
        rec.training_rounds_left = max(rec.training_rounds_left or 0, spec["train_rounds"])
        szabad_mp -= spec["manpower"]
        fenntartas += float(spec["upkeep"])
        felallitott[spec["name"]] = felallitott.get(spec["name"], 0) + 1
    if felallitott:
        jegyzet.append("felállít: " + ", ".join(f"{db}× {nev}" for nev, db in felallitott.items()))
    return jegyzet


def sorok_kulonbozik(regi: Dict[str, float], uj: Dict[str, float]) -> bool:
    kulcsok = set(regi) | set(uj)
    return any(abs(float(regi.get(k, 0.0)) - float(uj.get(k, 0.0))) > 0.5 for k in kulcsok)


# ---------------------------------------------------------------------------
# 5. Beruházás
# ---------------------------------------------------------------------------

async def _beruhazas(session: AsyncSession, c: Country, kor: int, osszeg_keret: float, haboruban: bool) -> List[str]:
    from cogs.economy_actions import (BERUHAZAS_HATAS, SZEKTOR_HATEKONYSAG_PLAFON, EconomyActionsCog,
                                      KoriBefizetes, RoundInvestment, _kori_osszeg, _novekmeny)
    from database.models import Sector

    gdp = max(100_000.0, float(c.gdp or 0.0))
    kapacitas = EconomyActionsCog._calculate_construction_capacity(None, c)
    hasznalt = float((await session.scalar(select(func.coalesce(func.sum(RoundInvestment.amount), 0.0)).where(
        RoundInvestment.country_id == c.id, RoundInvestment.round_number == kor))) or 0.0)
    keret = min(osszeg_keret, max(0.0, kapacitas - hasznalt), float(c.treasury or 0.0))
    if keret < gdp * MIN_BERUHAZAS:
        return []

    # a leggyengébb két mutató kap többet, a maradék az iparba (háborúban a hadiiparba) megy
    mutatok = sorted(
        [("infrastructure", float(c.infrastructure_level or 3.0) / 10.0),
         ("technology", float(c.technology_level or 3.0) / 10.0),
         ("literacy", nz(c.literacy_rate, 0.5))],
        key=lambda x: x[1])
    szektor = "sector:military_industry" if haboruban else "sector:industry"
    elosztas = [(mutatok[0][0], 0.45), (mutatok[1][0], 0.30), (szektor, 0.25)]

    sym = c.currency_symbol or "$"
    reszek = []
    for cel, arany in elosztas:
        osszeg = keret * arany
        if osszeg <= 0:
            continue
        elozo = await _kori_osszeg(session, c.id, kor, cel)
        if cel in BERUHAZAS_HATAS:
            egyutt, plafon, *_ = BERUHAZAS_HATAS[cel]
            gain = _novekmeny(lambda x: ((x / gdp) ** 0.75) * egyutt, elozo, elozo + osszeg, plafon)
            if gain <= 0:
                continue
            if cel == "infrastructure":
                c.infrastructure_level = clamp(float(c.infrastructure_level or 3.0) + gain, 0.5, 10.0)
                reszek.append(f"infrastruktúra +{gain:.2f}")
            elif cel == "technology":
                c.technology_level = clamp(float(c.technology_level or 3.0) + gain, 0.5, 10.0)
                reszek.append(f"technológia +{gain:.2f}")
            else:
                c.literacy_rate = clamp(nz(c.literacy_rate, 0.5) + gain, 0.05, 1.0)
                reszek.append(f"írástudás +{gain * 100:.1f} pont")
        else:
            nev = cel.split(":", 1)[1]
            s = next((x for x in c.sectors if x.name == nev), None)
            if s is None:
                s = Sector(country_id=c.id, name=nev, output=gdp * 0.05, employment=0.10, growth_rate=0.02,
                           efficiency=0.50)
                session.add(s)
            s.output = float(s.output or 0.0) + osszeg * 0.85
            s.efficiency = clamp(float(s.efficiency or 0.5) + _novekmeny(
                lambda x: x / gdp * 0.6, elozo, elozo + osszeg, SZEKTOR_HATEKONYSAG_PLAFON), 0.1, 1.5)
            reszek.append("hadiipar" if nev == "military_industry" else "ipar")
        c.treasury = float(c.treasury or 0.0) - osszeg
        c.construction_used_this_round = float(c.construction_used_this_round or 0.0) + osszeg
        session.add(RoundInvestment(country_id=c.id, round_number=kor, amount=osszeg))
        session.add(KoriBefizetes(country_id=c.id, round_number=kor, celpont=cel, amount=osszeg))
    if not reszek:
        return []
    return [f"beruházás {format_currency(keret, sym)} ({', '.join(reszek)})"]


# ---------------------------------------------------------------------------
# Belépési pont
# ---------------------------------------------------------------------------

async def egy_orszag(session: AsyncSession, c: Country, kor: int, haborus: Set[int]) -> List[str]:
    haboruban = c.id in haborus
    korlatozott = False
    try:
        from cogs.military import get_or_create_profile
        korlatozott = bool((await get_or_create_profile(session, c.id)).treaty_restricted)
    except Exception:
        pass

    jegyzet = await _koltsegvetes(session, c, kor, haboruban, korlatozott)
    t = _torlesztes(c)
    if t:
        jegyzet.append(t)

    gdp = max(1.0, float(c.gdp or 0.0))
    tartalek = gdp * (TARTALEK_HABORU if haboruban else TARTALEK_BEKE)
    szabad = max(0.0, float(c.treasury or 0.0) - tartalek)
    if szabad <= 0:
        return jegyzet

    partmenti = True
    if not c.overlord_id:
        try:
            from cogs.military import get_country_resources
            partmenti = ((await get_country_resources(session, c.id)).get("coastal_provinces", 0) or 0) > 0
        except Exception:
            pass
    jegyzet += await _kutatas(session, c, szabad * KUTATAS_KERET, partmenti)
    if not c.overlord_id:
        hadsereg_keret = szabad * (HADSEREG_KERET * 2 if haboruban else HADSEREG_KERET)
        jegyzet += await _hadsereg(session, c, hadsereg_keret, haboruban)

    szabad = max(0.0, float(c.treasury or 0.0) - tartalek)
    jegyzet += await _beruhazas(session, c, kor, szabad, haboruban)
    return jegyzet


async def process_ai_round(session: AsyncSession, kor: int, **_: Any) -> Dict[str, List[str]]:
    """Az új kör elején minden gépi ország meghozza a döntéseit. kor: az új (most induló) kör."""
    gs = await session.scalar(select(GameState).limit(1))
    if gs is not None and (gs.config or {}).get("gepi_orszagok_ki"):
        return {}
    orszagok = (await session.scalars(select(Country).options(selectinload(Country.sectors)))).all()
    haborus = await _haboruban(session)
    from database.models import State
    letezo = {r[0] for r in (await session.execute(select(State.country_id).distinct())).all()}
    eredmeny: Dict[str, List[str]] = {}
    for c in orszagok:
        if not _jatekos_nelkul(c) or c.id not in letezo:
            continue    # játékos ország, vagy terület nélküli, csak papíron létező ország
        try:
            jegyzet = await egy_orszag(session, c, kor, haborus)
        except Exception:
            logger.exception("Gépi ország döntése hibára futott: %s", c.tag)
            continue
        if jegyzet:
            eredmeny[c.tag] = jegyzet
            session.add(RoundLog(round_number=kor, country_id=c.id, event_type="AI_TURN",
                                 description=("Gépi kormányzat: " + "; ".join(jegyzet))[:500]))
    await session.flush()
    return eredmeny

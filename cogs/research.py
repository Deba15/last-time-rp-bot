import math
from typing import Dict, Any, Optional, List

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import (
    Column,
    Integer,
    Float,
    String,
    Boolean,
    ForeignKey,
    UniqueConstraint,
    select,
    text,
)
from sqlalchemy.ext.asyncio import AsyncSession

from database.engine import engine, get_session
from database.models import Base, Country, GameState, RoundLog, Modifier
from simulation.utils import clamp
from cogs.country import country_autocomplete


# =====================================================================
# ADATBÁZIS MODELLEK (1919–1955+ Katonai, Nukleáris és Ipari K+F)
# =====================================================================

class ResearchProfile(Base):
    __tablename__ = "research_profiles"

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), unique=True, index=True, nullable=False)
    infantry_weapons = Column(Integer, default=1)      # 1..8: Gyalogsági és tüzérségi fegyverzet
    armor_mechanization = Column(Integer, default=1)   # 1..8: Páncélosok és gépesítés
    aviation_radar = Column(Integer, default=1)        # 1..8: Repülés, sugárhajtás és légvédelem
    naval_engineering = Column(Integer, default=1)     # 1..8: Haditengerészet és tengeralattjárók
    industry_logistics = Column(Integer, default=1)    # 1..8: Hadiipar, autarkia és kohászat
    rocketry_nuclear = Column(Integer, default=1)      # 1..8: Rakétatechnika és atomkutatás
    electronics_intel = Column(Integer, default=1)     # 1..8: Elektronika, rejtjelezés és számítástechnika
    economy_medicine = Column(Integer, default=1)      # 1..8: Polgári tudomány, agrárkémia és orvostudomány
    research_focus = Column(String, default="balanced")


class ResearchProject(Base):
    __tablename__ = "research_projects"
    __table_args__ = (UniqueConstraint("country_id", "branch", name="uq_country_research_branch"),)

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    branch = Column(String, index=True, nullable=False)
    target_level = Column(Integer, nullable=False)
    progress_rp = Column(Float, default=0.0)
    required_rp = Column(Float, nullable=False)
    is_licensed = Column(Boolean, default=False)
    is_active = Column(Boolean, default=True)


# =====================================================================
# 1919–1955+ KUTATÁSI FÁK ÉS KORSZAK-LÉPCSŐK (8 ÁG × 8 SZINT)
# =====================================================================

MAX_TECH_LEVEL = 8

LEVEL_ERA_YEARS: Dict[int, int] = {
    1: 1919,
    2: 1925,
    3: 1933,
    4: 1939,
    5: 1943,
    6: 1946,
    7: 1950,
    8: 1954,
}

LEVEL_RP_MULTIPLIERS: Dict[int, float] = {
    2: 1.00,
    3: 1.50,
    4: 2.30,
    5: 3.45,
    6: 5.15,
    7: 7.50,
    8: 10.75,
}

LEVEL_COST_MULTIPLIERS: Dict[int, float] = {
    2: 1.00,
    3: 1.45,
    4: 2.15,
    5: 3.20,
    6: 4.75,
    7: 7.00,
    8: 10.20,
}

TECH_TREE: Dict[str, Dict[str, Any]] = {
    "infantry_weapons": {
        "name": "🪖 Gyalogsági és tüzérségi fegyverzet",
        "short": "Gyalogság & tüzérség",
        "levels": {
            1: ("I. vh. lövészárok-felszerelés", "Alapvető ismétlőpuskák, könnyű géppuskák és tábori ágyúk."),
            2: ("Géppisztolyok és páncéltörő ágyúk", "+5% gyalogsági/tüzérségi harcérték, hatékonyabb védelem."),
            3: ("Tüzérségi tűzvezetés és nehéz aknavetők", "+10% gyalogsági/tüzérségi harcérték, gyorsabb tűzösszpontosítás."),
            4: ("Önjáró lövegek és kézi páncéltörő vetők", "+16% gyalogsági/tüzérségi harcérték, áttörő tűztámogatás."),
            5: ("Gépkarabélyok (StG) és rakéta-sorozatvetők", "+22% gyalogsági/tüzérségi harcérték."),
            6: ("Hidegháborús rohamkarabélyok és hátrasiklás nélküli lövegek", "+29% gyalogsági/tüzérségi harcérték."),
            7: ("Páncélozott gyalogsági harcjárművek és éjjellátók", "+36% gyalogsági/tüzérségi harcérték."),
            8: ("Irányított páncéltörő rakéták (ATGM) és légideszant-doktrína", "+45% gyalogsági/tüzérségi harcérték."),
        },
        "base_cost": 5000.0,
        "base_rp": 140.0,
    },
    "armor_mechanization": {
        "name": "🛡️ Páncélosok és gépesítés",
        "short": "Páncélosok",
        "levels": {
            1: ("Korai gyalogsági kísérő harckocsik", "Lassú, szegecselt páncélzatú kísérleti járművek."),
            2: ("Könnyű harckocsik és teherautó-logisztika", "+5% páncélos/motorizált harcérték."),
            3: ("Közepes áttörő harckocsik és rádiós irányítás", "+10% páncélos/motorizált harcérték."),
            4: ("Döntött páncélzat és nehéz áttörő harckocsik", "+16% páncélos/motorizált harcérték."),
            5: ("Önálló páncéloshadosztályok és nehéz páncélvadászok", "+22% páncélos/motorizált harcérték."),
            6: ("Első generációs általános harckocsik (MBT)", "+29% páncélos/motorizált harcérték."),
            7: ("Stabilizált lövegek és infravörös éjszakai harcászat", "+36% páncélos/motorizált harcérték."),
            8: ("Kompozit páncélzat és NBC-védett gépesített hadtestek", "+45% páncélos/motorizált harcérték."),
        },
        "base_cost": 6500.0,
        "base_rp": 160.0,
    },
    "aviation_radar": {
        "name": "🛩️ Repülés, sugárhajtás és légvédelem",
        "short": "Légierő & sugárhajtás",
        "levels": {
            1: ("Vászonborítású kétfedelű repülőgépek", "Felderítés és könnyű légi harc."),
            2: ("Teljes fémépítésű monoplán vadászok", "+5% légierő harcérték."),
            3: ("Zuhanóbombázók és nehéz légvédelmi tüzérség", "+10% légierő harcérték, +5% légvédelmi védelem."),
            4: ("Hosszú hatótávú nehézbombázók és partvidéki radarlánc", "+16% légierő harcérték, +10% légvédelmi védelem."),
            5: ("Első generációs sugárhajtású vadászok (Me 262 / Meteor)", "+22% légierő harcérték, +14% légvédelmi védelem."),
            6: ("Nyilazott szárnyú sugárhajtású elfogóvadászok", "+29% légierő harcérték, +18% légvédelmi védelem."),
            7: ("Hangsebesség feletti vadászok és föld-levegő rakéták (SAM)", "+36% légierő harcérték, +24% légvédelmi védelem."),
            8: ("Stratégiai sugárhajtású bombázók és korai előrejelző pajzs", "+45% légierő harcérték, +30% légvédelmi védelem."),
        },
        "base_cost": 7000.0,
        "base_rp": 165.0,
    },
    "naval_engineering": {
        "name": "⚓ Haditengerészet és tengeralattjárók",
        "short": "Haditengerészet",
        "levels": {
            1: ("Nagy háborús Dreadnought doktrína", "Hagyományos sorhajók és partvédelmi rombolók."),
            2: ("Hosszú hatótávú óceáni tengeralattjárók", "+5% flottaharcérték."),
            3: ("Washingtoni-osztályú nehézcirkálók és mágneses torpedók", "+10% flottaharcérték."),
            4: ("Fedélzeti repülés és flottahordozó-csoportok", "+16% flottaharcérték."),
            5: ("Szuper-csatahajók, szonár és mélységi bombák", "+22% flottaharcérték."),
            6: ("Sugárhajtású fedélzeti repülés és katapultos szuperhordozók", "+29% flottaharcérték."),
            7: ("Rakétás rombolók és Snorkel-tengeralattjárók", "+36% flottaharcérték."),
            8: ("Atommeghajtású tengeralattjárók és hajó elleni rakéták", "+45% flottaharcérték."),
        },
        "base_cost": 7500.0,
        "base_rp": 170.0,
    },
    "industry_logistics": {
        "name": "🏭 Hadiipar, autarkia és kohászat",
        "short": "Hadiipar & Autarkia",
        "levels": {
            1: ("Hagyományos fegyvergyártás", "Alapvető lőszer- és fegyverüzemek."),
            2: ("Szintetikus üzemanyag- és gumigyártás I.", "+15 virtuális olaj és +8 virtuális gumi a hadiiparnak."),
            3: ("Futószalagos szabványosított hadiipar", "-8% hazai gyártási költség, +25 virt. olaj / +12 gumi."),
            4: ("Fejlett ötvözetek és mélyfúrásos kitermelés", "-12% gyártási költség, +35 virt. olaj / +18 gumi / +10 acél & alumínium."),
            5: ("Totális hadigazdasági szabványosítás", "-16% gyártási költség, +50 virt. olaj / +25 gumi / +15 acél & alumínium."),
            6: ("Automatizált nehézipari szerszámgépek", "-20% gyártási költség, +65 virt. olaj / +32 gumi / +22 acél & alumínium."),
            7: ("Petrolkémiai komplexumok és nagyteljesítményű kohászat", "-24% gyártási költség, +85 virt. olaj / +40 gumi / +30 acél & alumínium."),
            8: ("Precíziós nehézipar és ipari robotika előfutárai", "-28% gyártási költség, +110 virt. olaj / +50 gumi / +40 acél & alumínium."),
        },
        "base_cost": 6000.0,
        "base_rp": 150.0,
    },
    "rocketry_nuclear": {
        "name": "☢️ Rakétatechnika és atomkutatás",
        "short": "Rakéták & atomprogram",
        "levels": {
            1: ("Kísérleti szilárd hajtóanyagú rakéták és magfizika", "Alapvető rakétakísérletek és elméleti atomfizika."),
            2: ("Folyékony hajtóanyagú rakéták és urándúsítási elmélet", "+3% stratégiai csapásmérő erő."),
            3: ("Kísérleti atomreaktorok (nehézvíz / grafitmoderátor)", "+6% stratégiai csapásmérő erő, nukleáris ipari alapok."),
            4: ("Ballisztikus csapásmérő rakéták (V-2) és plutónium-elválasztás", "+10% stratégiai csapásmérő erő."),
            5: ("Első generációs maghasadásos atombomba", "+15% stratégiai erő és elrettentés (nukleáris státusz)."),
            6: ("Közepes hatótávolságú ballisztikus rakéták (MRBM)", "+20% stratégiai erő és sorozatgyártott nukleáris töltetek."),
            7: ("Termonukleáris (hidrogén-) fegyverek és atomerőművek", "+26% stratégiai erő, +25 virtuális olaj/energia."),
            8: ("Interkontinentális ballisztikus rakéták (ICBM) és űrrakéták", "+32% stratégiai erő, +40 virtuális olaj/energia."),
        },
        "base_cost": 8000.0,
        "base_rp": 180.0,
    },
    "electronics_intel": {
        "name": "📡 Elektronika, rejtjelezés és számítástechnika",
        "short": "Elektronika & hírszerzés",
        "levels": {
            1: ("Vezetékes tábori távíró és kézi rejtjelező könyvek", "Hagyományos katonai híradás."),
            2: ("Hordozható katonai rádióhálózatok", "+5 kémelhárítási bónusz, +2% összharcérték."),
            3: ("Mechanikus rotációs rejtjelező gépek (Enigma-típus)", "+12 kémelhárítási bónusz, +4% összharcérték."),
            4: ("Elektromechanikus kódfejtő gépek (Bombe) és mikrohullám", "+20 kémelhárítási bónusz, +6% összharcérték."),
            5: ("Első elektroncsöves számítógépek (ENIAC / Colossus)", "+28 kémelhárítás, +8% összharcérték, +8% RP termelés."),
            6: ("Korai tranzisztorok és rádióelektronikai zavarás (ECM)", "+35 kémelhárítás, +10% összharcérték, +12% RP termelés."),
            7: ("Integrált tűzvezető számítógépek és telemetria", "+42 kémelhárítás, +13% összharcérték, +16% RP termelés."),
            8: ("Félvezetős nagyszámítógépek és globális jelhírszerzés", "+50 kémelhárítás, +16% összharcérték, +22% RP termelés."),
        },
        "base_cost": 6200.0,
        "base_rp": 155.0,
    },
    "economy_medicine": {
        "name": "🧬 Polgári tudomány, agrárkémia és orvostudomány",
        "short": "Polgári tudomány & orvoslás",
        "levels": {
            1: ("Klasszikus ipari és mezőgazdasági technológiák", "Alapvető közegészségügy és agrártermelés."),
            2: ("Műtrágya-ipar és gépesített mezőgazdaság", "+0.3% GDP növekedés."),
            3: ("Szulfonamidok, vérbankok és modern tábori sebészet", "+0.6% GDP növekedés, hatékonyabb hadikórházak."),
            4: ("Penicillin tömeggyártása és modern vegyipar", "+1.0% GDP növekedés, +0.5% stabilitás/kör."),
            5: ("Nemzeti oltóanyag-programok és modern közegészségügy", "+1.4% GDP növekedés, +1.0% stabilitás/kör, +6% RP termelés."),
            6: ("„Zöld forradalom” nemesített vetőmagok és új antibiotikumok", "+1.8% GDP növekedés, +1.2% stabilitás/kör, +10% RP termelés."),
            7: ("Műanyag- és szintetikus polimer-forradalom", "+2.3% GDP növekedés, +1.5% stabilitás/kör, +15% RP termelés."),
            8: ("Molekuláris biológia és automatizált polgári gazdaság", "+2.8% GDP növekedés, +1.8% stabilitás/kör, +20% RP termelés."),
        },
        "base_cost": 5500.0,
        "base_rp": 145.0,
    },
}

BRANCH_CHOICES = [
    app_commands.Choice(name="🪖 Gyalogsági és tüzérségi fegyverzet", value="infantry_weapons"),
    app_commands.Choice(name="🛡️ Páncélosok és gépesítés", value="armor_mechanization"),
    app_commands.Choice(name="🛩️ Repülés, sugárhajtás és légvédelem", value="aviation_radar"),
    app_commands.Choice(name="⚓ Haditengerészet és tengeralattjárók", value="naval_engineering"),
    app_commands.Choice(name="🏭 Hadiipar, autarkia és kohászat", value="industry_logistics"),
    app_commands.Choice(name="☢️ Rakétatechnika és atomkutatás", value="rocketry_nuclear"),
    app_commands.Choice(name="📡 Elektronika, rejtjelezés és számítástechnika", value="electronics_intel"),
    app_commands.Choice(name="🧬 Polgári tudomány, agrárkémia és orvostudomány", value="economy_medicine"),
]

FOCUS_LABELS = {
    "balanced": "Kiegyensúlyozott tudományos program (+0% speciális bónusz)",
    "land": "Szárazföldi fegyverkezés (+25% RP gyalogság/páncélos ágra)",
    "air_naval": "Légierő és flotta (+25% RP repülés/flotta ágra)",
    "industrial": "Hadiipar és polgári tudomány (+25% RP ipari/orvosi ágra)",
    "strategic": "Atomprogram, rakéták és elektronika (+25% RP atom/elektronika ágra)",
}


# =====================================================================
# SEGÉDFÜGGVÉNYEK (Más modulok is meghívhatják)
# =====================================================================

async def get_or_create_research_profile(session: AsyncSession, country_id: int) -> ResearchProfile:
    prof = await session.scalar(
        select(ResearchProfile).where(ResearchProfile.country_id == country_id)
    )
    if not prof:
        prof = ResearchProfile(country_id=country_id)
        session.add(prof)
        await session.flush()
    return prof


def get_max_research_slots(country: Country) -> int:
    """Alapból 2 kutatóintézeti rekesz; magas tech-szintnél 3-4 rekesz nyílik meg."""
    tech = country.technology_level or 1.0
    if tech >= 7.0:
        return 4
    if tech >= 4.0:
        return 3
    return 2


def get_research_cost_and_rp(
    branch: str, target_level: int, current_year: int, country: Optional[Country] = None
) -> Dict[str, Any]:
    info = TECH_TREE[branch]
    era_year = LEVEL_ERA_YEARS.get(target_level, 1936)
    years_ahead = max(0, era_year - current_year)
    ahead_mult = min(2.20, 1.0 + years_ahead * 0.15) if years_ahead > 0 else 1.0

    cost_mult = LEVEL_COST_MULTIPLIERS.get(target_level, 1.0)
    rp_mult = LEVEL_RP_MULTIPLIERS.get(target_level, 1.0)

    gdp_val = max(1_000_000.0, float(getattr(country, "gdp", 1_000_000.0) or 1_000_000.0))
    scaled_base = (info["base_cost"] * 1_000.0) + (gdp_val * 0.008)
    cost = round(scaled_base * cost_mult * ahead_mult, 2)
    req_rp = round(info["base_rp"] * rp_mult * ahead_mult, 1)

    return {
        "cost": cost,
        "required_rp": req_rp,
        "era_year": era_year,
        "years_ahead": years_ahead,
        "ahead_mult": ahead_mult,
    }


async def calculate_daily_rp(session: AsyncSession, country: Country, profile: ResearchProfile) -> float:
    """Kiszámítja az ország körönkénti kutatási pont (RP) termelését."""
    tech_base = 18.0 + ((country.technology_level or 1.0) * 4.5)
    infra_bonus = (country.infrastructure_level or 1.0) * 2.0

    budget_mult = 1.0
    mod_mult = 1.0
    try:
        from simulation.economy import get_or_create_economic_policy, get_country_modifier_sum
        policy = await get_or_create_economic_policy(session, country.id)
        edu_r = float(policy.education_ratio or 0.02)
        res_r = float(policy.research_ratio or 0.02)
        budget_mult = 0.85 + (edu_r * 3.0) + (res_r * 4.5)

        tech_mod = await get_country_modifier_sum(session, country.id, "TECH_RESEARCH")
        mod_mult = max(0.5, 1.0 + tech_mod)
    except Exception:
        pass

    elec_lvl = getattr(profile, "electronics_intel", 1) or 1
    med_lvl = getattr(profile, "economy_medicine", 1) or 1
    elec_rp_map = {1: 0.0, 2: 0.0, 3: 0.0, 4: 0.0, 5: 0.08, 6: 0.12, 7: 0.16, 8: 0.22}
    med_rp_map = {1: 0.0, 2: 0.0, 3: 0.0, 4: 0.0, 5: 0.06, 6: 0.10, 7: 0.15, 8: 0.20}
    science_bonus_mult = 1.0 + elec_rp_map.get(elec_lvl, 0.0) + med_rp_map.get(med_lvl, 0.0)

    stab_mult = 0.75 + ((country.stability or 0.5) * 0.5)
    return round((tech_base + infra_bonus) * budget_mult * mod_mult * stab_mult * science_bonus_mult, 1)


async def get_research_bonuses(session: AsyncSession, country_id: int) -> Dict[str, Any]:
    """
    Visszaadja a kifejlesztett katonai, nukleáris, hírszerzési és ipari bónuszokat:
    - Visszafelé kompatibilis minden meglévő kulccsal (infantry_mult, armor_mult, air_mult, naval_mult, stb.)
    - Új kulcsok: strategic_strike_mult, nuclear_armed, electronics_combat_mult, synthetic_steel, synthetic_aluminium
    """
    prof = await get_or_create_research_profile(session, country_id)

    inf_lvl = prof.infantry_weapons or 1
    arm_lvl = prof.armor_mechanization or 1
    air_lvl = prof.aviation_radar or 1
    nav_lvl = prof.naval_engineering or 1
    ind_lvl = prof.industry_logistics or 1
    nuc_lvl = getattr(prof, "rocketry_nuclear", 1) or 1
    elec_lvl = getattr(prof, "electronics_intel", 1) or 1
    med_lvl = getattr(prof, "economy_medicine", 1) or 1

    combat_scale = {1: 1.00, 2: 1.05, 3: 1.10, 4: 1.16, 5: 1.22, 6: 1.29, 7: 1.36, 8: 1.45}
    air_def_map = {1: 0.0, 2: 0.0, 3: 0.05, 4: 0.10, 5: 0.14, 6: 0.18, 7: 0.24, 8: 0.30}

    synth_oil_map = {1: 0.0, 2: 15.0, 3: 25.0, 4: 35.0, 5: 50.0, 6: 65.0, 7: 85.0, 8: 110.0}
    synth_rub_map = {1: 0.0, 2: 8.0, 3: 12.0, 4: 18.0, 5: 25.0, 6: 32.0, 7: 40.0, 8: 50.0}
    synth_metal_map = {1: 0.0, 2: 0.0, 3: 0.0, 4: 10.0, 5: 15.0, 6: 22.0, 7: 30.0, 8: 40.0}
    prod_disc_map = {1: 1.0, 2: 1.0, 3: 0.92, 4: 0.88, 5: 0.84, 6: 0.80, 7: 0.76, 8: 0.72}

    nuc_oil_bonus = 40.0 if nuc_lvl >= 8 else (25.0 if nuc_lvl >= 7 else 0.0)
    strat_strike_map = {1: 1.00, 2: 1.03, 3: 1.06, 4: 1.10, 5: 1.15, 6: 1.20, 7: 1.26, 8: 1.32}

    cipher_map = {1: 0, 2: 5, 3: 12, 4: 20, 5: 28, 6: 35, 7: 42, 8: 50}
    elec_combat_map = {1: 1.00, 2: 1.02, 3: 1.04, 4: 1.06, 5: 1.08, 6: 1.10, 7: 1.13, 8: 1.16}
    med_growth_map = {1: 0.0, 2: 0.003, 3: 0.006, 4: 0.010, 5: 0.014, 6: 0.018, 7: 0.023, 8: 0.028}

    return {
        "profile": prof,
        "infantry_mult": combat_scale.get(inf_lvl, 1.0),
        "armor_mult": combat_scale.get(arm_lvl, 1.0),
        "air_mult": combat_scale.get(air_lvl, 1.0),
        "naval_mult": combat_scale.get(nav_lvl, 1.0),
        "air_defense_bonus": air_def_map.get(air_lvl, 0.0),
        "prod_cost_mult": prod_disc_map.get(ind_lvl, 1.0),
        "synthetic_oil": synth_oil_map.get(ind_lvl, 0.0) + nuc_oil_bonus,
        "synthetic_rubber": synth_rub_map.get(ind_lvl, 0.0),
        "synthetic_steel": synth_metal_map.get(ind_lvl, 0.0),
        "synthetic_aluminium": synth_metal_map.get(ind_lvl, 0.0),
        "cipher_bonus": cipher_map.get(elec_lvl, 0),
        "electronics_combat_mult": elec_combat_map.get(elec_lvl, 1.0),
        "strategic_strike_mult": strat_strike_map.get(nuc_lvl, 1.0),
        "nuclear_armed": nuc_lvl >= 5,
        "med_growth_bonus": med_growth_map.get(med_lvl, 0.0),
    }


async def process_research_round(session: AsyncSession, current_round: int) -> Dict[int, List[str]]:
    """Körzáráskor előreviszi a kutatási projekteket, lezárja a kész technológiákat és alkalmazza a polgári tudomány hatásait."""
    countries = (await session.scalars(select(Country))).all()
    completed_by_country: Dict[int, List[str]] = {}

    for country in countries:
        prof = await get_or_create_research_profile(session, country.id)

        # Polgári tudomány és orvostudomány folyamatos gazdasági/stabilitási hatása
        med_lvl = getattr(prof, "economy_medicine", 1) or 1
        med_growth_map = {1: 0.0, 2: 0.003, 3: 0.006, 4: 0.010, 5: 0.014, 6: 0.018, 7: 0.023, 8: 0.028}
        med_stab_map = {1: 0.0, 2: 0.0, 3: 0.0, 4: 0.005, 5: 0.010, 6: 0.012, 7: 0.015, 8: 0.018}
        g_bonus = med_growth_map.get(med_lvl, 0.0)
        s_bonus = med_stab_map.get(med_lvl, 0.0)

        if g_bonus > 0:
            existing_mod = await session.scalar(
                select(Modifier).where(
                    Modifier.country_id == country.id,
                    Modifier.name == "Tudományos és Orvosi Fejlődés",
                )
            )
            if existing_mod:
                existing_mod.value = g_bonus
                existing_mod.is_active = True
            else:
                session.add(
                    Modifier(
                        country_id=country.id,
                        name="Tudományos és Orvosi Fejlődés",
                        modifier_type="GROWTH",
                        value=g_bonus,
                        description="Agrárkémiai, orvostudományi és polgári technológiai hozadék",
                        applied_round=current_round,
                        expires_round=None,
                        is_active=True,
                    )
                )
        if s_bonus > 0:
            country.stability = clamp((country.stability or 0.5) + s_bonus, 0.0, 0.95)

        projects = (
            await session.scalars(
                select(ResearchProject).where(
                    ResearchProject.country_id == country.id,
                    ResearchProject.is_active == True,
                )
            )
        ).all()

        if not projects:
            continue

        total_rp = await calculate_daily_rp(session, country, prof)
        rp_per_slot = total_rp / len(projects)
        notes: List[str] = []

        for proj in projects:
            focus_mult = 1.0
            if prof.research_focus == "land" and proj.branch in ("infantry_weapons", "armor_mechanization"):
                focus_mult = 1.25
            elif prof.research_focus == "air_naval" and proj.branch in ("aviation_radar", "naval_engineering"):
                focus_mult = 1.25
            elif prof.research_focus == "industrial" and proj.branch in ("industry_logistics", "economy_medicine"):
                focus_mult = 1.25
            elif prof.research_focus == "strategic" and proj.branch in ("rocketry_nuclear", "electronics_intel"):
                focus_mult = 1.25

            gained = rp_per_slot * focus_mult
            proj.progress_rp = (proj.progress_rp or 0.0) + gained

            if proj.progress_rp >= proj.required_rp:
                proj.is_active = False
                setattr(prof, proj.branch, proj.target_level)
                country.technology_level = round(clamp((country.technology_level or 1.0) + 0.20, 1.0, 10.0), 2)

                branch_info = TECH_TREE[proj.branch]
                lvl_title, _ = branch_info["levels"][proj.target_level]
                msg = f"{branch_info['short']} {proj.target_level}. szint: {lvl_title}"
                notes.append(msg)

                session.add(
                    RoundLog(
                        round_number=current_round,
                        country_id=country.id,
                        event_type="RESEARCH_COMPLETE",
                        description=f"Kutatás befejezve — {msg}",
                    )
                )

        if notes:
            completed_by_country[country.id] = notes

    return completed_by_country


# =====================================================================
# INTERAKTÍV KUTATÁSI FA BÖNGÉSZŐ (/research tree)
# =====================================================================

def _build_tree_embed(branch_key: str, current_year: int) -> discord.Embed:
    if branch_key == "overview":
        embed = discord.Embed(
            title="🧬 Kutatási fa (1919–1955+)",
            description=(
                f"Minden ág **8 szintből** áll (1–5: *Két világháború között és II. vh.*, 6–8: *1945 utáni hidegháborús és atomkorszak*).\n"
                f"Aktuális játékbeli év: **`{current_year}`** *(Ha egy szintet a történelmi évszáma előtt kutatsz, több RP kell hozzá, és drágább.)*\n"
                f"Az alsó menüben kiválasztott ágnál látod a költségeket és a hatásokat."
            ),
            color=discord.Color.dark_teal(),
        )
        for code, info in TECH_TREE.items():
            lvls = info["levels"]
            summary_txt = (
                f"• `1–4.` {lvls[2][0]} → **{lvls[4][0]}** *(1939)*\n"
                f"• `5–8.` {lvls[5][0]} → **{lvls[8][0]}** *(1954)*"
            )
            embed.add_field(name=info["name"], value=summary_txt[:1024], inline=False)
        return embed

    info = TECH_TREE[branch_key]
    embed = discord.Embed(
        title=f"{info['name']} (1–8. szint)",
        description=f"Aktuális játékbeli év: **`{current_year}`** | Másik ágat az alsó menüben választhatsz.",
        color=discord.Color.teal(),
    )
    for lvl, (title, desc) in info["levels"].items():
        era_y = LEVEL_ERA_YEARS[lvl]
        if lvl == 1:
            cost_info = "Kezdő alapszint"
        else:
            calc = get_research_cost_and_rp(branch_key, lvl, current_year)
            ahead_str = f" ⚠️ *+{int((calc['ahead_mult']-1)*100)}% korszak-felár*" if calc["years_ahead"] > 0 else ""
            cost_info = f"RP: `{calc['required_rp']:.0f}` | Költség: `${calc['cost']:,.0f}`{ahead_str}"
        embed.add_field(
            name=f"Szint {lvl}/8 [{era_y}] — {title}",
            value=f"{desc}\n└ *{cost_info}*",
            inline=False,
        )
    return embed


class TechTreeSelect(discord.ui.Select):
    def __init__(self, current_year: int):
        self.current_year = current_year
        options = [
            discord.SelectOption(
                label="🌐 Összes tudományág áttekintése (1–8. szint)",
                value="overview",
                description="Mind a 8 kutatási ág összefoglalója",
            )
        ]
        for code, info in TECH_TREE.items():
            options.append(
                discord.SelectOption(
                    label=info["short"],
                    value=code,
                    description=f"Részletes 1–8. szintű lista és RP-igények ({info['short']})",
                )
            )
        super().__init__(placeholder="Válassz kutatási ágat a részletekhez...", options=options)

    async def callback(self, interaction: discord.Interaction):
        embed = _build_tree_embed(self.values[0], self.current_year)
        await interaction.response.edit_message(embed=embed, view=self.view)


class TechTreeView(discord.ui.View):
    def __init__(self, current_year: int):
        super().__init__(timeout=240)
        self.add_item(TechTreeSelect(current_year))


# =====================================================================
# DISCORD COG ÉS SLASH PARANCSOK (/research)
# =====================================================================

class ResearchCog(commands.GroupCog, group_name="research", description="Kutatás: technológiai ágak, projektek és licencek"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            res = await conn.execute(text("PRAGMA table_info(research_profiles)"))
            cols = {row[1] for row in res.fetchall()}
            if cols:
                migrations = {
                    "rocketry_nuclear": "INTEGER DEFAULT 1",
                    "electronics_intel": "INTEGER DEFAULT 1",
                    "economy_medicine": "INTEGER DEFAULT 1",
                }
                for col_name, col_def in migrations.items():
                    if col_name not in cols:
                        await conn.execute(
                            text(f"ALTER TABLE research_profiles ADD COLUMN {col_name} {col_def}")
                        )

    async def _get_player_country(self, session: AsyncSession, user_id: int) -> Optional[Country]:
        return await session.scalar(select(Country).where(Country.discord_user_id == user_id))

    async def _get_current_game_year(self, session: AsyncSession) -> int:
        gs = await session.scalar(select(GameState).limit(1))
        if not gs:
            return 1936
        cur_round = gs.current_round or 0
        years_per_round = float(gs.game_years_per_round or 0.5)
        return int((gs.start_year or 1936) + int(cur_round * years_per_round))

    @app_commands.command(name="status", description="Országod 8 kutatási ága, aktív projektjei és RP-termelése")
    async def status(self, interaction: discord.Interaction):
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            prof = await get_or_create_research_profile(session, country.id)
            cur_year = await self._get_current_game_year(session)
            projects = (
                await session.scalars(
                    select(ResearchProject).where(
                        ResearchProject.country_id == country.id,
                        ResearchProject.is_active == True,
                    )
                )
            ).all()

            slots = get_max_research_slots(country)
            rp_rate = await calculate_daily_rp(session, country, prof)

            embed = discord.Embed(
                title=f"🔬 Kutatás — {country.name} ({country.tag})",
                description=(
                    f"• **Általános Tech-szint:** `{country.technology_level:.2f} / 10.0` | **Év:** `{cur_year}`\n"
                    f"• **Kutatóintézeti kapacitás:** `{len(projects)} / {slots}` aktív rekesz | **Termelés:** `{rp_rate:.1f} RP/kör`\n"
                    f"• **Kutatási fókusz:** `{FOCUS_LABELS.get(prof.research_focus, prof.research_focus)}`"
                ),
                color=discord.Color.teal(),
            )

            tree_lines = []
            for code, info in TECH_TREE.items():
                cur_lvl = getattr(prof, code, 1) or 1
                lvl_name, _ = info["levels"][cur_lvl]
                tree_lines.append(f"• **{info['short']}** — **{cur_lvl}/{MAX_TECH_LEVEL}** (*{lvl_name}*)")

            embed.add_field(
                name="📚 Jelenlegi technológiai szintek (1–8)",
                value="\n".join(tree_lines)[:1024],
                inline=False,
            )

            if projects:
                proj_lines = []
                for p in projects:
                    info = TECH_TREE[p.branch]
                    lvl_name, _ = info["levels"][p.target_level]
                    pct = min(100.0, (p.progress_rp / p.required_rp) * 100.0)
                    lic_tag = " 📜*(Licenc)*" if p.is_licensed else ""
                    proj_lines.append(
                        f"• **{info['short']} → {p.target_level}. szint** (*{lvl_name}*){lic_tag}: "
                        f"`{p.progress_rp:.0f} / {p.required_rp:.0f} RP` (**{pct:.0f}%**)"
                    )
                embed.add_field(name="⚗️ Folyamatban lévő projektek", value="\n".join(proj_lines)[:1024], inline=False)
            else:
                embed.add_field(
                    name="⚗️ Folyamatban lévő projektek",
                    value="*Nincs futó kutatás. Új projektet a `/research start` paranccsal indíthatsz.*",
                    inline=False,
                )

            await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="tree", description="A teljes 1919–1955+ kutatási fa és korszak-lépcsők böngészése")
    @app_commands.choices(branch=BRANCH_CHOICES)
    async def tree(self, interaction: discord.Interaction, branch: Optional[app_commands.Choice[str]] = None):
        async with get_session() as session:
            cur_year = await self._get_current_game_year(session)

        selected_key = branch.value if branch else "overview"
        embed = _build_tree_embed(selected_key, cur_year)
        view = TechTreeView(cur_year)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @app_commands.command(name="focus", description="Kutatási fókusz beállítása (+25% RP sebesség a választott irányra)")
    @app_commands.choices(
        focus=[
            app_commands.Choice(name="Kiegyensúlyozott program", value="balanced"),
            app_commands.Choice(name="Szárazföldi fegyverkezés (gyalogság + páncélosok)", value="land"),
            app_commands.Choice(name="Légierő és flotta", value="air_naval"),
            app_commands.Choice(name="Hadiipar és polgári tudomány", value="industrial"),
            app_commands.Choice(name="Atomprogram, rakéták és elektronika", value="strategic"),
        ]
    )
    async def focus(self, interaction: discord.Interaction, focus: app_commands.Choice[str]):
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            prof = await get_or_create_research_profile(session, country.id)
            prof.research_focus = focus.value
            await session.commit()

            await interaction.response.send_message(
                f"🧭 **{country.name}** új tudományos irányt jelölt ki: **{focus.name}**."
            )

    @app_commands.command(name="start", description="Új katonai, nukleáris vagy ipari kutatási projekt indítása")
    @app_commands.choices(branch=BRANCH_CHOICES)
    async def start(self, interaction: discord.Interaction, branch: app_commands.Choice[str]):
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            prof = await get_or_create_research_profile(session, country.id)
            cur_lvl = getattr(prof, branch.value, 1) or 1
            if cur_lvl >= MAX_TECH_LEVEL:
                return await interaction.response.send_message(
                    f"🏆 A **{branch.name}** ág már elérte a maximális {MAX_TECH_LEVEL}. szintet!", ephemeral=True
                )

            active_projects = (
                await session.scalars(
                    select(ResearchProject).where(
                        ResearchProject.country_id == country.id,
                        ResearchProject.is_active == True,
                    )
                )
            ).all()

            if any(p.branch == branch.value for p in active_projects):
                return await interaction.response.send_message(
                    "❌ Ezen a kutatási területen már folyamatban van egy projekt!", ephemeral=True
                )

            slots = get_max_research_slots(country)
            if len(active_projects) >= slots:
                return await interaction.response.send_message(
                    f"❌ Minden kutatóintézeti rekeszed foglalt (`{len(active_projects)}/{slots}`)!", ephemeral=True
                )

            cur_year = await self._get_current_game_year(session)
            next_lvl = cur_lvl + 1
            info = TECH_TREE[branch.value]
            calc = get_research_cost_and_rp(branch.value, next_lvl, cur_year)
            cost = calc["cost"]
            req_rp = calc["required_rp"]
            sym = country.currency_symbol or "$"

            if (country.treasury or 0.0) < cost:
                return await interaction.response.send_message(
                    f"❌ Nincs elég fedezet a kutatás elindításához! Költség: `{sym}{cost:,.2f}`, egyenleg: `{sym}{country.treasury:,.2f}`.",
                    ephemeral=True,
                )

            country.treasury -= cost
            existing_old = await session.scalar(
                select(ResearchProject).where(
                    ResearchProject.country_id == country.id,
                    ResearchProject.branch == branch.value,
                )
            )
            if existing_old:
                existing_old.target_level = next_lvl
                existing_old.progress_rp = 0.0
                existing_old.required_rp = req_rp
                existing_old.is_licensed = False
                existing_old.is_active = True
            else:
                session.add(
                    ResearchProject(
                        country_id=country.id,
                        branch=branch.value,
                        target_level=next_lvl,
                        progress_rp=0.0,
                        required_rp=req_rp,
                        is_licensed=False,
                        is_active=True,
                    )
                )

            await session.commit()
            lvl_title, _ = info["levels"][next_lvl]
            ahead_note = (
                f"\n⚠️ *Korszak-előtti kutatás ({calc['era_year']} vs. {cur_year}): +{int((calc['ahead_mult']-1)*100)}% RP- és költségfelár.*"
                if calc["years_ahead"] > 0
                else ""
            )
            await interaction.response.send_message(
                f"🔬 **{country.name}** elindította a kutatást: **{info['short']} → {next_lvl}. szint (*{lvl_title}*)**.\n"
                f"• Finanszírozás: `{sym}{cost:,.2f}` | Szükséges kutatási pont: `{req_rp:.0f} RP`.{ahead_note}"
            )

    @app_commands.command(name="license", description="Technológiai licenc vásárlása egy fejlettebb országtól (-40% kutatási idő és költség)")
    @app_commands.autocomplete(partner_tag=country_autocomplete)
    @app_commands.choices(branch=BRANCH_CHOICES)
    async def license(
        self,
        interaction: discord.Interaction,
        partner_tag: str,
        branch: app_commands.Choice[str],
    ):
        async with get_session() as session:
            buyer = await self._get_player_country(session, interaction.user.id)
            if not buyer:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            seller = await session.scalar(select(Country).where(Country.tag == partner_tag.upper()))
            if not seller or seller.id == buyer.id:
                return await interaction.response.send_message("❌ Érvénytelen partnerország.", ephemeral=True)

            b_prof = await get_or_create_research_profile(session, buyer.id)
            s_prof = await get_or_create_research_profile(session, seller.id)

            b_lvl = getattr(b_prof, branch.value, 1) or 1
            s_lvl = getattr(s_prof, branch.value, 1) or 1
            if s_lvl <= b_lvl:
                return await interaction.response.send_message(
                    f"❌ **{seller.name}** nem rendelkezik magasabb technológiai szinttel ezen az ágon (te: `{b_lvl}`, Ő: `{s_lvl}`).",
                    ephemeral=True,
                )

            active_projects = (
                await session.scalars(
                    select(ResearchProject).where(
                        ResearchProject.country_id == buyer.id,
                        ResearchProject.is_active == True,
                    )
                )
            ).all()
            if any(p.branch == branch.value for p in active_projects):
                return await interaction.response.send_message("❌ Ezen az ágon már fut kutatásod!", ephemeral=True)

            slots = get_max_research_slots(buyer)
            if len(active_projects) >= slots:
                return await interaction.response.send_message("❌ Nincs szabad kutatási rekeszed!", ephemeral=True)

            cur_year = await self._get_current_game_year(session)
            next_lvl = b_lvl + 1
            info = TECH_TREE[branch.value]
            calc = get_research_cost_and_rp(branch.value, next_lvl, cur_year)
            base_cost = calc["cost"]
            license_fee = round(base_cost * 0.45, 2)
            state_cost = round(base_cost * 0.35, 2)
            total_cost = round(license_fee + state_cost, 2)
            req_rp = round(calc["required_rp"] * 0.60, 1)
            sym = buyer.currency_symbol or "$"

            if (buyer.treasury or 0.0) < total_cost:
                return await interaction.response.send_message(
                    f"❌ A licencdíj és honosítás összesen `{sym}{total_cost:,.2f}`-ba kerül.", ephemeral=True
                )

            buyer.treasury -= total_cost
            seller.treasury = (seller.treasury or 0.0) + license_fee

            existing_old = await session.scalar(
                select(ResearchProject).where(
                    ResearchProject.country_id == buyer.id,
                    ResearchProject.branch == branch.value,
                )
            )
            if existing_old:
                existing_old.target_level = next_lvl
                existing_old.progress_rp = 0.0
                existing_old.required_rp = req_rp
                existing_old.is_licensed = True
                existing_old.is_active = True
            else:
                session.add(
                    ResearchProject(
                        country_id=buyer.id,
                        branch=branch.value,
                        target_level=next_lvl,
                        progress_rp=0.0,
                        required_rp=req_rp,
                        is_licensed=True,
                        is_active=True,
                    )
                )

            await session.commit()
            await interaction.response.send_message(
                f"📜 **{buyer.name}** technológiai licencet vásárolt **{seller.name}** országától (**{info['short']} → {next_lvl}. szint**)!\n"
                f"• Licencdíj ({seller.tag} részére): `{sym}{license_fee:,.2f}` | Honosítás: `{sym}{state_cost:,.2f}` | Csökkentett RP igény: `{req_rp:.0f} RP`."
            )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ResearchCog(bot))
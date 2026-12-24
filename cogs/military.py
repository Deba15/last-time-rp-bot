from simulation.utils import nz
import copy
import json
import math
import random
from pathlib import Path
from typing import Dict, Any, Optional, Tuple, List

import discord
from utils.cimkek import NYERSANYAG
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
    func,
    text,
)
from sqlalchemy.ext.asyncio import AsyncSession

from database.engine import engine, get_session
from database.models import Base, Country, State, Province, GameState, Modifier, RoundLog
from simulation.utils import clamp
from utils.formatters import format_currency

CATALOG_JSON_PATH = Path("data/unit_catalog.json")
EMERGENCY_BUY_COST_MULT = 2.25  # +125% vészhelyzeti importfelár a hazai prod_cost-hoz képest

# Sorozási törvények: a lakosság hány százaléka hívható be. 5%-ig nincs hátránya,
# fölötte minden további százalékpont évi 0,2% növekedést vesz el a gazdaságtól.
SOROZASI_TORVENYEK = [
    (1.5, "Önkéntes hadsereg"),
    (2.5, "Korlátozott sorozás"),
    (5.0, "Kiterjesztett sorozás"),
    (7.5, "Szolgálati kötelezettség"),
    (10.0, "Általános sorozás"),
    (15.0, "Háborús mozgósítás"),
    (20.0, "Teljes mozgósítás"),
]
SOROZAS_INGYENES_HATAR = 5.0


def sorozas_buntetes(pct: float) -> float:
    """Évi növekedésvesztés százalékpontban (pl. 10% sorozás -> 1.0)."""
    return max(0.0, (pct - SOROZAS_INGYENES_HATAR) * 0.2)


def sorozas_nev(rate: float) -> str:
    """'Korlátozott sorozás (2,5%)' — a legközelebbi alatta lévő törvény neve."""
    pct = float(rate or 0.0) * 100
    nev = SOROZASI_TORVENYEK[0][1]
    for hatar, n in SOROZASI_TORVENYEK:
        if pct + 1e-6 >= hatar:
            nev = n
    return f"{nev} ({pct:.1f}%)".replace(".", ",").replace(",0%", "%")


def _sorozas_choice_label(pct: float, nev: str) -> str:
    b = sorozas_buntetes(pct)
    hatas = "nincs gazdasági hátrány" if b == 0 else f"−{b:.1f}% növekedés évente".replace(".", ",")
    return f"{nev} · {pct:g}% · {hatas}".replace(".", ",")


# =====================================================================
# ADATBÁZIS MODELLEK (1921–1949 Katonai & Testreszabható Haderő)
# =====================================================================

class MilitaryProfile(Base):
    __tablename__ = "military_profiles"

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), unique=True, index=True, nullable=False)
    conscription_rate = Column(Float, default=0.025)  # 0.005 .. 0.20 (békeidős alap 2.5%)
    loyalty = Column(Float, default=0.80)  # 0.0 .. 1.0 (tiszti kar és legénység lojalitása)
    doctrine = Column(String, default="trench_defense")  # trench_defense / mobile_warfare / mass_assault / grand_fleet
    fortification_level = Column(Integer, default=0)  # 0..10 (pl. Maginot / Árpád-vonal)
    treaty_restricted = Column(Boolean, default=False)  # Versailles / Trianon típusú fegyverkorlátozás
    equipment_tier = Column(String, default="standard")  # austerity / standard / elite
    support_focus = Column(String, default="balanced")  # balanced / firepower_heavy / mobility_recon / fortress_guard


class MilitaryUnit(Base):
    __tablename__ = "military_units"
    __table_args__ = (UniqueConstraint("country_id", "unit_code", name="uq_country_unit"),)

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    unit_code = Column(String, index=True, nullable=False)
    active_count = Column(Integer, default=0)
    reserve_count = Column(Integer, default=0)
    training_count = Column(Integer, default=0)  # Újonc / kiképzés alatt álló állomány
    training_rounds_left = Column(Integer, default=0)


class MilitaryVariant(Base):
    """Játékos vagy GM által létrehozott, egyedi elnevezésű és hangolású alakulat-sablon."""
    __tablename__ = "military_variants"
    __table_args__ = (UniqueConstraint("country_id", "variant_code", name="uq_country_variant"),)

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    variant_code = Column(String, index=True, nullable=False)
    base_unit_code = Column(String, nullable=False)
    custom_name = Column(String, nullable=False)
    tuning = Column(String, default="standard")  # standard / heavy_kit / mobility_kit / firepower_kit / budget_kit
    active_count = Column(Integer, default=0)
    reserve_count = Column(Integer, default=0)
    training_count = Column(Integer, default=0)
    training_rounds_left = Column(Integer, default=0)


class WarPlan(Base):
    __tablename__ = "war_plans"
    __table_args__ = (UniqueConstraint("planner_id", "target_id", name="uq_war_plan_pair"),)

    id = Column(Integer, primary_key=True)
    planner_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    target_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    codename = Column(String, nullable=False)
    preparation = Column(Float, default=0.05)
    created_round = Column(Integer, default=1)


# =====================================================================
# ALAPÉRTELMEZETT 1921–1949 RÉSZLETES ESZKÖZKATALÓGUS (25 EGYSÉG — MAKRO LÉPTÉK)
# =====================================================================

DEFAULT_UNIT_CATALOG: Dict[str, Dict[str, Any]] = {
    # --- 1. GYALOGSÁG ÉS KÜLÖNLEGES ALAKULATOK ---
    "militia": {
        "name": "🔰 Nemzetőrség / milícia dandár",
        "category": "Gyalogság",
        "role": "Helyőrség és területvédelem",
        "buy_cost": 5_500_000.0,
        "prod_cost": 4_000_000.0,
        "upkeep": 2_750_000.0,
        "manpower": 10000,
        "power": 6.0,
        "soft_attack": 6.0,
        "hard_attack": 1.0,
        "defense": 8.0,
        "anti_air": 0.5,
        "recon": 1.0,
        "terrain_bonus": {"urban": 0.15},
        "train_rounds": 1,
        "min_tech": 1.0,
        "coastal_required": False,
        "banned_by_treaty": False,
        "resources": {},
    },
    "infantry": {
        "name": "🪖 Reguláris gyalogos hadosztály",
        "category": "Gyalogság",
        "role": "A frontvonal alapegysége",
        "buy_cost": 10_000_000.0,
        "prod_cost": 7_500_000.0,
        "upkeep": 5_000_000.0,
        "manpower": 12000,
        "power": 11.0,
        "soft_attack": 11.0,
        "hard_attack": 2.5,
        "defense": 13.0,
        "anti_air": 1.0,
        "recon": 2.0,
        "terrain_bonus": {},
        "train_rounds": 1,
        "min_tech": 1.0,
        "coastal_required": False,
        "banned_by_treaty": False,
        "resources": {"steel": 1},
    },
    "mountaineers": {
        "name": "⛰️ Hegyi vadászdandár",
        "category": "Gyalogság",
        "role": "Hegységi és dombvidéki elit gyalogság",
        "buy_cost": 14_500_000.0,
        "prod_cost": 11_000_000.0,
        "upkeep": 6_750_000.0,
        "manpower": 8000,
        "power": 14.0,
        "soft_attack": 13.0,
        "hard_attack": 3.0,
        "defense": 16.0,
        "anti_air": 1.5,
        "recon": 4.0,
        "terrain_bonus": {"mountain": 0.35, "hills": 0.20},
        "train_rounds": 2,
        "min_tech": 1.5,
        "coastal_required": False,
        "banned_by_treaty": False,
        "resources": {"steel": 1},
    },
    "marines": {
        "name": "🌊 Tengerészgyalogos dandár",
        "category": "Gyalogság",
        "role": "Partraszálló és folyami átkelő alakulat",
        "buy_cost": 16_000_000.0,
        "prod_cost": 12_000_000.0,
        "upkeep": 7_500_000.0,
        "manpower": 8000,
        "power": 15.0,
        "soft_attack": 15.0,
        "hard_attack": 3.5,
        "defense": 14.0,
        "anti_air": 1.5,
        "recon": 3.5,
        "terrain_bonus": {"amphibious": 0.45, "hills": 0.10},
        "train_rounds": 2,
        "min_tech": 2.0,
        "coastal_required": True,
        "banned_by_treaty": False,
        "resources": {"steel": 2},
    },
    "cavalry": {
        "name": "🐎 Lovassági dandár",
        "category": "Gyalogság",
        "role": "Gyors manőver és felderítés, üzemanyag nélkül",
        "buy_cost": 13_500_000.0,
        "prod_cost": 10_000_000.0,
        "upkeep": 6_500_000.0,
        "manpower": 6000,
        "power": 13.5,
        "soft_attack": 14.0,
        "hard_attack": 2.0,
        "defense": 10.0,
        "anti_air": 1.0,
        "recon": 6.0,
        "terrain_bonus": {"plains": 0.15},
        "train_rounds": 1,
        "min_tech": 1.0,
        "coastal_required": False,
        "banned_by_treaty": False,
        "resources": {},
    },
    "motorized": {
        "name": "🚛 Motorizált lövészdandár",
        "category": "Gyalogság",
        "role": "Gyors reagálású teherautós gyalogság",
        "buy_cost": 28_000_000.0,
        "prod_cost": 21_000_000.0,
        "upkeep": 15_500_000.0,
        "manpower": 8000,
        "power": 24.0,
        "soft_attack": 24.0,
        "hard_attack": 6.0,
        "defense": 22.0,
        "anti_air": 3.0,
        "recon": 7.0,
        "terrain_bonus": {"plains": 0.15},
        "train_rounds": 1,
        "min_tech": 2.5,
        "coastal_required": False,
        "banned_by_treaty": True,
        "resources": {"steel": 3, "oil": 2, "rubber": 1},
    },

    # --- 2. PÁNCÉLOSOK ÉS GÉPESÍTETT ERŐK ---
    "armored_car": {
        "name": "🚙 Páncélautó- és felderítő osztály",
        "category": "Páncélosok",
        "role": "Korai páncélozott felderítés és rendfenntartás",
        "buy_cost": 24_000_000.0,
        "prod_cost": 18_000_000.0,
        "upkeep": 12_500_000.0,
        "manpower": 2000,
        "power": 20.0,
        "soft_attack": 20.0,
        "hard_attack": 7.0,
        "defense": 15.0,
        "anti_air": 2.0,
        "recon": 10.0,
        "terrain_bonus": {"plains": 0.20, "mountain": -0.20},
        "train_rounds": 1,
        "min_tech": 1.5,
        "coastal_required": False,
        "banned_by_treaty": False,
        "resources": {"steel": 3, "oil": 1, "rubber": 1},
    },
    "light_armor": {
        "name": "🛡️ Könnyű harckocsi-ezred",
        "category": "Páncélosok",
        "role": "Gyors áttörés és átkaroló manőverek",
        "buy_cost": 45_000_000.0,
        "prod_cost": 34_000_000.0,
        "upkeep": 24_000_000.0,
        "manpower": 2500,
        "power": 38.0,
        "soft_attack": 36.0,
        "hard_attack": 18.0,
        "defense": 26.0,
        "anti_air": 2.0,
        "recon": 8.0,
        "terrain_bonus": {"plains": 0.25, "mountain": -0.25, "urban": -0.15},
        "train_rounds": 2,
        "min_tech": 2.5,
        "coastal_required": False,
        "banned_by_treaty": True,
        "resources": {"steel": 6, "oil": 3, "rubber": 1},
    },
    "medium_armor": {
        "name": "⚙️ Közepes harckocsi-hadosztály",
        "category": "Páncélosok",
        "role": "A 30-as évek végének sokoldalú harckocsija",
        "buy_cost": 64_000_000.0,
        "prod_cost": 48_000_000.0,
        "upkeep": 34_000_000.0,
        "manpower": 3000,
        "power": 54.0,
        "soft_attack": 48.0,
        "hard_attack": 36.0,
        "defense": 42.0,
        "anti_air": 3.0,
        "recon": 6.0,
        "terrain_bonus": {"plains": 0.25, "mountain": -0.25, "urban": -0.10},
        "train_rounds": 2,
        "min_tech": 3.5,
        "coastal_required": False,
        "banned_by_treaty": True,
        "resources": {"steel": 9, "oil": 4, "tungsten": 1, "rubber": 1},
    },
    "heavy_armor": {
        "name": "🚜 Nehéz áttörő páncélos hadosztály",
        "category": "Páncélosok",
        "role": "Erődvonalak és ellenséges harckocsik ellen",
        "buy_cost": 85_000_000.0,
        "prod_cost": 64_000_000.0,
        "upkeep": 45_000_000.0,
        "manpower": 3500,
        "power": 72.0,
        "soft_attack": 56.0,
        "hard_attack": 54.0,
        "defense": 62.0,
        "anti_air": 3.0,
        "recon": 3.0,
        "terrain_bonus": {"plains": 0.15, "mountain": -0.35},
        "train_rounds": 2,
        "min_tech": 4.5,
        "coastal_required": False,
        "banned_by_treaty": True,
        "resources": {"steel": 12, "oil": 6, "tungsten": 2, "chromium": 2},
    },

    # --- 3. TÜZÉRSÉG ÉS TÁMOGATÓ FEGYVERNEMEK ---
    "field_artillery": {
        "name": "💣 Tábori tüzérségi ezred",
        "category": "Tüzérség",
        "role": "Gyalogsági tűztámogatás és zárótűz",
        "buy_cost": 22_000_000.0,
        "prod_cost": 16_500_000.0,
        "upkeep": 11_500_000.0,
        "manpower": 2500,
        "power": 22.0,
        "soft_attack": 28.0,
        "hard_attack": 8.0,
        "defense": 20.0,
        "anti_air": 1.0,
        "recon": 2.0,
        "terrain_bonus": {"hills": 0.10},
        "train_rounds": 1,
        "min_tech": 1.5,
        "coastal_required": False,
        "banned_by_treaty": False,
        "resources": {"steel": 3},
    },
    "heavy_artillery": {
        "name": "💥 Nehéztüzérségi és ostromlöveg ezred",
        "category": "Tüzérség",
        "role": "Erődrombolás és mélységi tüzérségi csapás",
        "buy_cost": 35_000_000.0,
        "prod_cost": 26_000_000.0,
        "upkeep": 18_500_000.0,
        "manpower": 3000,
        "power": 35.0,
        "soft_attack": 42.0,
        "hard_attack": 18.0,
        "defense": 26.0,
        "anti_air": 1.0,
        "recon": 2.0,
        "terrain_bonus": {"urban": 0.15},
        "train_rounds": 1,
        "min_tech": 2.5,
        "coastal_required": False,
        "banned_by_treaty": True,
        "resources": {"steel": 6, "tungsten": 1},
    },
    "anti_tank": {
        "name": "🎯 Páncéltörő tüzérezred (AT)",
        "category": "Tüzérség",
        "role": "Ellenséges harckocsi-ékek megállítása",
        "buy_cost": 23_000_000.0,
        "prod_cost": 17_000_000.0,
        "upkeep": 11_000_000.0,
        "manpower": 2000,
        "power": 21.0,
        "soft_attack": 10.0,
        "hard_attack": 34.0,
        "defense": 25.0,
        "anti_air": 1.0,
        "recon": 2.5,
        "terrain_bonus": {"hills": 0.10, "urban": 0.15},
        "train_rounds": 1,
        "min_tech": 2.5,
        "coastal_required": False,
        "banned_by_treaty": False,
        "resources": {"steel": 3, "tungsten": 1},
    },
    "anti_air": {
        "name": "🔭 Légvédelmi tüzérezred (AA)",
        "category": "Tüzérség",
        "role": "Ellenséges bombázók és csatarepülők elhárítása",
        "buy_cost": 24_000_000.0,
        "prod_cost": 18_000_000.0,
        "upkeep": 12_000_000.0,
        "manpower": 2000,
        "power": 20.0,
        "soft_attack": 12.0,
        "hard_attack": 12.0,
        "defense": 22.0,
        "anti_air": 28.0,
        "recon": 3.0,
        "terrain_bonus": {"urban": 0.15},
        "train_rounds": 1,
        "min_tech": 2.5,
        "coastal_required": False,
        "banned_by_treaty": False,
        "resources": {"steel": 3, "aluminium": 1},
    },
    "engineers": {
        "name": "⛏️ Műszaki és utász ezred",
        "category": "Tüzérség",
        "role": "Erődostrom, aknamentesítés és folyóátkelés",
        "buy_cost": 21_000_000.0,
        "prod_cost": 15_500_000.0,
        "upkeep": 10_500_000.0,
        "manpower": 3000,
        "power": 19.0,
        "soft_attack": 16.0,
        "hard_attack": 14.0,
        "defense": 28.0,
        "anti_air": 1.0,
        "recon": 4.0,
        "terrain_bonus": {"urban": 0.25, "mountain": 0.20, "hills": 0.15},
        "train_rounds": 1,
        "min_tech": 2.0,
        "coastal_required": False,
        "banned_by_treaty": False,
        "resources": {"steel": 2},
    },

    # --- 4. LÉGIERŐ ---
    "recon_air": {
        "name": "👁️ Felderítő és futár repülőszázad",
        "category": "Légierő",
        "role": "Légi felderítés és tüzérségi tűzvezetés",
        "buy_cost": 36_000_000.0,
        "prod_cost": 27_000_000.0,
        "upkeep": 18_000_000.0,
        "manpower": 300,
        "power": 28.0,
        "soft_attack": 18.0,
        "hard_attack": 8.0,
        "defense": 24.0,
        "anti_air": 10.0,
        "recon": 16.0,
        "terrain_bonus": {},
        "train_rounds": 1,
        "min_tech": 2.0,
        "coastal_required": False,
        "banned_by_treaty": False,
        "resources": {"aluminium": 3, "oil": 2, "rubber": 1},
    },
    "fighter": {
        "name": "🛩️ Vadászrepülő-század",
        "category": "Légierő",
        "role": "Légtérfölény kivívása és elfogás",
        "buy_cost": 65_000_000.0,
        "prod_cost": 49_000_000.0,
        "upkeep": 34_000_000.0,
        "manpower": 400,
        "power": 56.0,
        "soft_attack": 32.0,
        "hard_attack": 16.0,
        "defense": 52.0,
        "anti_air": 45.0,
        "recon": 8.0,
        "terrain_bonus": {},
        "train_rounds": 2,
        "min_tech": 3.0,
        "coastal_required": False,
        "banned_by_treaty": True,
        "resources": {"aluminium": 6, "oil": 4, "rubber": 2},
    },
    "cas": {
        "name": "🦅 Zuhanóbombázó / csatarepülő-század",
        "category": "Légierő",
        "role": "Közvetlen légi támogatás páncélosok és erődök ellen",
        "buy_cost": 78_000_000.0,
        "prod_cost": 59_000_000.0,
        "upkeep": 41_000_000.0,
        "manpower": 500,
        "power": 68.0,
        "soft_attack": 54.0,
        "hard_attack": 44.0,
        "defense": 36.0,
        "anti_air": 14.0,
        "recon": 6.0,
        "terrain_bonus": {"plains": 0.15},
        "train_rounds": 2,
        "min_tech": 3.5,
        "coastal_required": False,
        "banned_by_treaty": True,
        "resources": {"aluminium": 7, "oil": 5, "rubber": 2},
    },
    "bomber": {
        "name": "💣 Taktikai és nehézbombázó-század",
        "category": "Légierő",
        "role": "Mélységi csapások és erődrendszerek bombázása",
        "buy_cost": 105_000_000.0,
        "prod_cost": 79_000_000.0,
        "upkeep": 55_000_000.0,
        "manpower": 700,
        "power": 88.0,
        "soft_attack": 76.0,
        "hard_attack": 38.0,
        "defense": 44.0,
        "anti_air": 16.0,
        "recon": 7.0,
        "terrain_bonus": {"urban": 0.15},
        "train_rounds": 2,
        "min_tech": 4.0,
        "coastal_required": False,
        "banned_by_treaty": True,
        "resources": {"aluminium": 10, "oil": 8, "chromium": 1},
    },

    # --- 5. HADITENGERÉSZET ---
    "coastal_patrol": {
        "name": "🚤 Partvédő naszád- és torpedóflottilla",
        "category": "Haditengerészet",
        "role": "Olcsó partvédelem és kikötőbiztosítás",
        "buy_cost": 55_000_000.0,
        "prod_cost": 42_000_000.0,
        "upkeep": 27_000_000.0,
        "manpower": 600,
        "power": 44.0,
        "soft_attack": 38.0,
        "hard_attack": 28.0,
        "defense": 40.0,
        "anti_air": 12.0,
        "recon": 8.0,
        "terrain_bonus": {},
        "train_rounds": 1,
        "min_tech": 1.5,
        "coastal_required": True,
        "banned_by_treaty": False,
        "resources": {"steel": 5, "oil": 2},
    },
    "destroyer": {
        "name": "🚢 Rombolóflottilla",
        "category": "Haditengerészet",
        "role": "Tengeralattjáró-elhárítás és flottakíséret",
        "buy_cost": 115_000_000.0,
        "prod_cost": 88_000_000.0,
        "upkeep": 57_500_000.0,
        "manpower": 1400,
        "power": 92.0,
        "soft_attack": 74.0,
        "hard_attack": 64.0,
        "defense": 84.0,
        "anti_air": 28.0,
        "recon": 12.0,
        "terrain_bonus": {},
        "train_rounds": 2,
        "min_tech": 2.5,
        "coastal_required": True,
        "banned_by_treaty": False,
        "resources": {"steel": 11, "oil": 5},
    },
    "cruiser": {
        "name": "⛴️ Könnyű- és nehézcirkáló kötelék",
        "category": "Haditengerészet",
        "role": "Kereskedelmi útvonalak védelme és óceáni portya",
        "buy_cost": 195_000_000.0,
        "prod_cost": 150_000_000.0,
        "upkeep": 97_500_000.0,
        "manpower": 2400,
        "power": 155.0,
        "soft_attack": 135.0,
        "hard_attack": 120.0,
        "defense": 145.0,
        "anti_air": 40.0,
        "recon": 10.0,
        "terrain_bonus": {},
        "train_rounds": 3,
        "min_tech": 3.0,
        "coastal_required": True,
        "banned_by_treaty": False,
        "resources": {"steel": 18, "oil": 9, "chromium": 2},
    },
    "submarine": {
        "name": "🤿 Tengeralattjáró-flottilla",
        "category": "Haditengerészet",
        "role": "Kereskedelmi blokád és rajtaütésszerű torpedótámadás",
        "buy_cost": 145_000_000.0,
        "prod_cost": 110_000_000.0,
        "upkeep": 70_000_000.0,
        "manpower": 600,
        "power": 118.0,
        "soft_attack": 90.0,
        "hard_attack": 115.0,
        "defense": 85.0,
        "anti_air": 4.0,
        "recon": 14.0,
        "terrain_bonus": {},
        "train_rounds": 2,
        "min_tech": 3.5,
        "coastal_required": True,
        "banned_by_treaty": True,
        "resources": {"steel": 14, "chromium": 3},
    },
    "battleship": {
        "name": "⚓ Csatahajó (Dreadnought) Kötelék",
        "category": "Haditengerészet",
        "role": "Nehézpáncélzatú tengeri tűzerő és partlövés",
        "buy_cost": 360_000_000.0,
        "prod_cost": 280_000_000.0,
        "upkeep": 190_000_000.0,
        "manpower": 4500,
        "power": 285.0,
        "soft_attack": 250.0,
        "hard_attack": 265.0,
        "defense": 290.0,
        "anti_air": 55.0,
        "recon": 6.0,
        "terrain_bonus": {"amphibious": 0.25},
        "train_rounds": 4,
        "min_tech": 4.0,
        "coastal_required": True,
        "banned_by_treaty": True,
        "resources": {"steel": 28, "oil": 16, "chromium": 6},
    },
    "carrier": {
        "name": "🛫 Repülőgép-hordozó csoport",
        "category": "Haditengerészet",
        "role": "Tengeri légifölény és távoli csapásmérés",
        "buy_cost": 420_000_000.0,
        "prod_cost": 330_000_000.0,
        "upkeep": 210_000_000.0,
        "manpower": 4000,
        "power": 330.0,
        "soft_attack": 300.0,
        "hard_attack": 270.0,
        "defense": 250.0,
        "anti_air": 95.0,
        "recon": 18.0,
        "terrain_bonus": {"amphibious": 0.30},
        "train_rounds": 4,
        "min_tech": 5.5,
        "coastal_required": True,
        "banned_by_treaty": True,
        "resources": {"steel": 24, "aluminium": 16, "oil": 18, "chromium": 4},
    },
}


# =====================================================================
# TESTRESZABÁSI PROFILOK (FELSZERELTSÉG, TÁMOGATÓ FÓKUSZ, VARIÁNSOK)
# =====================================================================

DOCTRINE_LABELS = {
    "trench_defense": "Állóháború és mélységi védelem (+12% védekezés)",
    "mobile_warfare": "Villámháborús manőverhadviselés (+12% támadás)",
    "mass_assault": "Tömeges gyalogsági roham (-15% gyalogsági fenntartás)",
    "grand_fleet": "Flottafölény doktrína (+15% tengeri erő)",
}

EQUIPMENT_TIERS: Dict[str, Dict[str, Any]] = {
    "austerity": {
        "label": "Tartalékos / spórolós felszerelés (-20% költség, -12% harcérték)",
        "cost_mult": 0.80,
        "upkeep_mult": 0.80,
        "power_mult": 0.88,
        "loyalty_bonus": -0.02,
    },
    "standard": {
        "label": "Szabványos reguláris hadsereg (100% költség, 100% harcérték)",
        "cost_mult": 1.00,
        "upkeep_mult": 1.00,
        "power_mult": 1.00,
        "loyalty_bonus": 0.0,
    },
    "elite": {
        "label": "Elit / gárda felszerelés (+35% költség, +22% harcérték)",
        "cost_mult": 1.35,
        "upkeep_mult": 1.35,
        "power_mult": 1.22,
        "loyalty_bonus": 0.05,
    },
}

READINESS_CONFIG: Dict[str, Dict[str, Any]] = {
    "peacetime": {"label": "Békeidős", "upkeep_mult": 0.90, "power_mult": 1.00, "stab_delta": 0.0},
    "partial": {"label": "Részleges mozgósítás", "upkeep_mult": 1.25, "power_mult": 1.00, "stab_delta": 0.0},
    "general": {"label": "Általános hadiállapot", "upkeep_mult": 1.60, "power_mult": 1.00, "stab_delta": 0.0},
}

SUPPORT_FOCUSES: Dict[str, Dict[str, Any]] = {
    "balanced": {
        "label": "Kiegyensúlyozott hadrend",
        "upkeep_mult": 1.00,
    },
    "firepower_heavy": {
        "label": "Tűzerő- és tüzérségi fölény (+15% tüzérség/bombázó, +15% fenntartás)",
        "upkeep_mult": 1.15,
    },
    "mobility_recon": {
        "label": "Mozgékonyság és felderítés (+15% lovasság/motorizált/könnyű páncélos, +20% fenntartás)",
        "upkeep_mult": 1.20,
    },
    "fortress_guard": {
        "label": "Erőd- és légvédelmi hadrend (+20% erőd- és légvédelmi bónusz, -5% egység, +15% erőd fenntartás)",
        "upkeep_mult": 0.95,
    },
}

VARIANT_TUNINGS: Dict[str, Dict[str, Any]] = {
    "standard": {
        "label": "Kiegyensúlyozott hadosztály-sablon (1.0x)",
        "cost_mult": 1.00,
        "upkeep_mult": 1.00,
        "power_mult": 1.00,
        "hard_mult": 1.00,
        "defense_mult": 1.00,
        "recon_mult": 1.00,
    },
    "heavy_kit": {
        "label": "Nehézpáncélzatú / megerősített (+20% költség, +25% védelem és páncéltörés)",
        "cost_mult": 1.20,
        "upkeep_mult": 1.20,
        "power_mult": 1.15,
        "hard_mult": 1.25,
        "defense_mult": 1.25,
        "recon_mult": 0.90,
    },
    "firepower_kit": {
        "label": "Tűzerő-fókuszú (+18% költség, +25% támadó tűzerő)",
        "cost_mult": 1.18,
        "upkeep_mult": 1.18,
        "power_mult": 1.18,
        "hard_mult": 1.15,
        "defense_mult": 0.95,
        "recon_mult": 1.00,
    },
    "mobility_kit": {
        "label": "Gyorsreagálású / felderítő (+12% költség, +35% felderítés, +12% erő)",
        "cost_mult": 1.12,
        "upkeep_mult": 1.10,
        "power_mult": 1.12,
        "hard_mult": 1.00,
        "defense_mult": 0.95,
        "recon_mult": 1.35,
    },
    "budget_kit": {
        "label": "Egyszerűsített tömeggyártás (-20% költség, -12% harcérték)",
        "cost_mult": 0.80,
        "upkeep_mult": 0.80,
        "power_mult": 0.88,
        "hard_mult": 0.88,
        "defense_mult": 0.90,
        "recon_mult": 0.95,
    },
}

TREATY_MAX_MANPOWER = 120_000
# országonkénti békeszerződéses létszámkorlát (fő): Versailles (100 000 + 15 000 haditengerész),
# Saint-Germain, Trianon, Neuilly; a többi korlátozott országra a TREATY_MAX_MANPOWER vonatkozik
TREATY_CAPS = {"GER": 115_000, "AUS": 30_000, "HUN": 35_000, "BUL": 20_000}


def treaty_cap(country) -> int:
    return TREATY_CAPS.get(getattr(country, "tag", ""), TREATY_MAX_MANPOWER)


def load_unit_catalog() -> Dict[str, Dict[str, Any]]:
    """Betölti a data/unit_catalog.json fájlt, vagy frissíti az új makrogazdasági árakkal."""
    catalog = copy.deepcopy(DEFAULT_UNIT_CATALOG)
    try:
        CATALOG_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
        needs_rewrite = True
        if CATALOG_JSON_PATH.exists():
            raw = json.loads(CATALOG_JSON_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                sample_inf = raw.get("infantry", {})
                # Régi mikrodolláros vagy alacsony upkeep-ű JSON automatikus felismerése és migrációja
                if (
                    isinstance(sample_inf, dict)
                    and float(sample_inf.get("prod_cost", 0.0)) >= 100_000.0
                    and float(sample_inf.get("upkeep", 0.0)) >= 4_000_000.0
                ):
                    needs_rewrite = False
                    for code, entry in raw.items():
                        if isinstance(entry, dict) and "name" in entry and "power" in entry:
                            base = copy.deepcopy(DEFAULT_UNIT_CATALOG.get(code, DEFAULT_UNIT_CATALOG["infantry"]))
                            base.update(entry)
                            catalog[code] = base
        if needs_rewrite:
            for code, entry in catalog.items():
                if isinstance(entry, dict) and "prod_cost" in entry:
                    entry["buy_cost"] = round(float(entry["prod_cost"]) * EMERGENCY_BUY_COST_MULT, 2)
            CATALOG_JSON_PATH.write_text(
                json.dumps(catalog, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        else:
            for code, entry in catalog.items():
                if isinstance(entry, dict) and "prod_cost" in entry:
                    entry["buy_cost"] = round(float(entry["prod_cost"]) * EMERGENCY_BUY_COST_MULT, 2)
    except Exception:
        pass
    return catalog


UNIT_CATALOG: Dict[str, Dict[str, Any]] = load_unit_catalog()


# =====================================================================
# SEGÉDFÜGGVÉNYEK ÉS AUTOCOMPLETE
# =====================================================================

def _is_gm(interaction: discord.Interaction) -> bool:
    if interaction.permissions.administrator:
        return True
    roles = getattr(interaction.user, "roles", [])
    return any(r.name.lower() in ("gm", "game master", "admin") for r in roles)


async def unit_autocomplete(
    interaction: discord.Interaction, current: str
) -> List[app_commands.Choice[str]]:
    """Élő kereső a 25+ alapegységhez ÉS a játékos saját egyedi variánsaihoz."""
    q = (current or "").strip().lower()
    choices: List[app_commands.Choice[str]] = []

    try:
        async with get_session() as session:
            country = await session.scalar(
                select(Country).where(Country.discord_user_id == interaction.user.id)
            )
            if country:
                variants = (
                    await session.scalars(
                        select(MilitaryVariant).where(MilitaryVariant.country_id == country.id)
                    )
                ).all()
                for v in variants:
                    base_spec = UNIT_CATALOG.get(v.base_unit_code, {})
                    label = f"⭐ {v.custom_name} [{base_spec.get('category', 'Egyedi')}]"
                    if not q or q in label.lower() or q in v.variant_code.lower():
                        choices.append(
                            app_commands.Choice(name=label[:100], value=f"var:{v.variant_code}")
                        )
    except Exception:
        pass

    for code, spec in UNIT_CATALOG.items():
        label = f"{spec['name']} ({spec['category']} | {code})"
        if not q or q in label.lower() or q in code.lower():
            choices.append(app_commands.Choice(name=label[:100], value=code))
        if len(choices) >= 25:
            break

    return choices[:25]


async def _own_variant_autocomplete(
    interaction: discord.Interaction, current: str
) -> List[app_commands.Choice[str]]:
    q = (current or "").strip().lower()
    choices: List[app_commands.Choice[str]] = []
    try:
        async with get_session() as session:
            country = await session.scalar(
                select(Country).where(Country.discord_user_id == interaction.user.id)
            )
            if country:
                variants = (
                    await session.scalars(
                        select(MilitaryVariant).where(MilitaryVariant.country_id == country.id)
                    )
                ).all()
                for v in variants:
                    label = f" {v.custom_name} ({v.variant_code})"
                    if not q or q in label.lower():
                        choices.append(app_commands.Choice(name=label[:100], value=v.variant_code))
    except Exception:
        pass
    return choices[:25]


async def _military_country_ac(
    interaction: discord.Interaction, current: str
) -> List[app_commands.Choice[str]]:
    q = (current or "").strip().lower()
    async with get_session() as session:
        countries = (await session.scalars(select(Country))).all()
        choices: List[app_commands.Choice[str]] = []
        for c in countries:
            label = f"{c.name} ({c.tag})"
            if not q or q in label.lower() or q in c.tag.lower():
                choices.append(app_commands.Choice(name=label[:100], value=c.tag))
            if len(choices) >= 25:
                break
        return choices


async def get_or_create_profile(session: AsyncSession, country_id: int) -> MilitaryProfile:
    profile = await session.scalar(
        select(MilitaryProfile).where(MilitaryProfile.country_id == country_id)
    )
    if not profile:
        profile = MilitaryProfile(country_id=country_id, conscription_rate=0.025)
        session.add(profile)
        await session.flush()
    return profile


async def get_or_create_unit(session: AsyncSession, country_id: int, unit_code: str) -> MilitaryUnit:
    unit = await session.scalar(
        select(MilitaryUnit).where(
            MilitaryUnit.country_id == country_id,
            MilitaryUnit.unit_code == unit_code,
        )
    )
    if not unit:
        unit = MilitaryUnit(country_id=country_id, unit_code=unit_code)
        session.add(unit)
        await session.flush()
    return unit


FEGYVER_AJANLAT_ORA = 48
SZALLITASI_DIJ = 0.10   # az előállítási ár ennyi része
FEGYVER_EMBARGO = "❌ Népszövetségi szankció tiltja a fegyverszállítást a két ország között."


def _szallitasi_dij(count: int, spec: Dict[str, Any], szint: Dict[str, Any], hangolas: Dict[str, Any]) -> float:
    """Az előállítási ár 10%-a."""
    return round(count * spec["prod_cost"] * szint["cost_mult"] * hangolas["cost_mult"] * SZALLITASI_DIJ, 2)


async def _egyseg_atad(session: AsyncSession, rec: Any, alap_kod: str, cel_id: int, count: int) -> None:
    """Előbb a raktárból, aztán a frontról vesz el; a másik ország raktárába kerül."""
    raktarbol = min(rec.reserve_count or 0, count)
    rec.reserve_count = (rec.reserve_count or 0) - raktarbol
    if count > raktarbol:
        rec.active_count = (rec.active_count or 0) - (count - raktarbol)
    cel = await get_or_create_unit(session, cel_id, alap_kod)
    cel.reserve_count = (cel.reserve_count or 0) + count


class FegyverAjanlatGomb(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"fegy:(?P<elado>\d+):(?P<vevo>\d+):(?P<db>\d+):(?P<ar>\d+):(?P<v>[in]):(?P<egyseg>.+)",
):
    """Az egész ajánlat az azonosítóban van, ezért a gomb a bot újraindítása után is működik."""

    _folyamatban: set = set()   # üzenet-id-k: két gyors kattintás ne adja el kétszer

    def __init__(self, elado: int, vevo: int, db: int, ar: int, egyseg: str, v: str):
        super().__init__(discord.ui.Button(
            label="Megveszem" if v == "i" else "Visszautasítás", emoji="✅" if v == "i" else "❌",
            style=discord.ButtonStyle.success if v == "i" else discord.ButtonStyle.danger,
            custom_id=f"fegy:{elado}:{vevo}:{db}:{ar}:{v}:{egyseg}"))
        self.elado, self.vevo, self.db, self.ar, self.egyseg, self.v = elado, vevo, db, ar, egyseg, v

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["elado"]), int(match["vevo"]), int(match["db"]), int(match["ar"]), match["egyseg"], match["v"])

    async def callback(self, interaction: discord.Interaction):
        uzenet = interaction.message.id
        if uzenet in self._folyamatban:
            return await interaction.response.send_message("Ezt az ajánlatot már elbírálták.", ephemeral=True)
        self._folyamatban.add(uzenet)
        lezarva = False
        try:
            lezarva = await self._dont(interaction)
        finally:
            if not lezarva:   # lezárt ajánlat bent marad, hogy ne lehessen újra elfogadni
                self._folyamatban.discard(uzenet)

    async def _dont(self, interaction: discord.Interaction) -> bool:
        """Igazat ad, ha az ajánlat lezárult."""
        from simulation import hadiipar as hi
        from simulation.nepszovetseg import kereskedelem_tiltva
        from utils.permissions import is_admin, is_gm

        async def nem(szoveg: str) -> bool:
            await interaction.response.send_message(szoveg, ephemeral=True)
            return False

        async def vege(szoveg: str) -> bool:
            await interaction.response.edit_message(content=szoveg, view=None)
            return True

        async with get_session() as session:
            elado, vevo = await session.get(Country, self.elado), await session.get(Country, self.vevo)
            if not elado or not vevo:
                return await vege("❌ Az egyik ország már nem létezik.")
            en = interaction.user.id
            # játékos helyett GM sem dönthet, és a saját eladását senki nem hagyhatja jóvá
            donthet = en == vevo.discord_user_id or (
                not vevo.discord_user_id and en != elado.discord_user_id and (is_gm(interaction) or is_admin(interaction)))
            if self.v == "n":
                if en == elado.discord_user_id:
                    return await vege(f"🚫 **{elado.name}** visszavonta az ajánlatot.")
                if donthet:
                    return await vege(f"🚫 **{vevo.name}** visszautasította az ajánlatot.")
            if not donthet:
                return await nem("❌ Erről csak a vevő ország vezetője dönthet (játékos nélküli országnál egy másik GM).")
            if (discord.utils.utcnow() - interaction.message.created_at).total_seconds() > FEGYVER_AJANLAT_ORA * 3600:
                return await vege("⌛ Az ajánlat lejárt.")
            if await kereskedelem_tiltva(session, elado.id, vevo.id):
                return await nem(FEGYVER_EMBARGO)

            if self.egyseg not in hi.TIPUSOK:
                return await vege("❌ Ez egy régi típusú ajánlat, már nem érvényes.")
            nev = hi.igeny_szoveg({self.egyseg: self.db})
            e_all, v_all = await hi.allapot(session, elado), await hi.allapot(session, vevo)
            if int(hi.keszlet(e_all)[self.egyseg]) < self.db:
                return await nem("❌ Az eladó raktárában most nincs meg ennyi.")
            if (vevo.treasury or 0.0) < self.ar:
                return await nem(f"❌ Nincs elég pénz a kincstárban: `{format_currency(vevo.treasury or 0.0, vevo.currency_symbol or '$')}`.")
            dij = round(hi.hadianyag_ertek({self.egyseg: self.db}) * SZALLITASI_DIJ, 2)
            if (elado.treasury or 0.0) + self.ar < dij:
                return await nem("❌ Az eladónak nincs fedezete a szállítási díjra.")

            vevo.treasury = (vevo.treasury or 0.0) - self.ar
            elado.treasury = (elado.treasury or 0.0) + self.ar - dij
            hi.levon(e_all, {self.egyseg: self.db}, 1)
            hi.hozzaad(v_all, {self.egyseg: self.db}, 1)
            gs = await session.scalar(select(GameState).limit(1))
            sym = elado.currency_symbol or "$"
            for c in (elado, vevo):
                session.add(RoundLog(round_number=gs.current_round if gs else 1, country_id=c.id, event_type="ARMS_TRANSFER",
                                     description=f"Fegyvereladás, {elado.tag} → {vevo.tag}: {nev}, {format_currency(self.ar, sym)}"))
            await session.commit()
            if self.ar:
                szoveg = (f"🤝 **{vevo.name}** megvette: **{nev}**, ára `{format_currency(self.ar, sym)}`. "
                          f"A szállítmány a hadianyag-raktárába került, a pénz **{elado.name}** kincstárába.")
            else:
                szoveg = f"🎁 **{vevo.name}** elfogadta **{elado.name}** ajándékát: **{nev}**. A szállítmány a hadianyag-raktárába került."
        try:
            return await vege(szoveg)
        except discord.HTTPException:   # az üzlet már megköttetett, az üzenet frissítése nem fontos
            return True


async def get_country_resources(session: AsyncSession, country_id: int) -> Dict[str, Any]:
    """
    Összegzi az ország teljes rendelkezésre álló stratégiai nyersanyagait:
    - HOI4 tartományi kitermelés + bányafejlesztések + világpiaci és szerződéses kereskedelem
    - K+F szintetikus nyersanyagok (Hadiipar & Autarkia + Atomerőművek)
    - Partvidéki tartományok száma
    """
    coastal = await session.scalar(
        select(func.count(Province.id))
        .join(State, Province.state_id == State.id)
        .where(State.country_id == country_id, Province.coastal == True)
    )

    eco_res: Dict[str, float] = {
        "steel": 0.0,
        "oil": 0.0,
        "aluminium": 0.0,
        "tungsten": 0.0,
        "chromium": 0.0,
        "rubber": 0.0,
    }
    try:
        from simulation.economy import get_country_resources as get_effective_eco_res
        fetched = await get_effective_eco_res(session, country_id)
        for k in eco_res:
            eco_res[k] = float(fetched.get(k, 0.0) or 0.0)
    except Exception:
        stmt = (
            select(
                func.coalesce(func.sum(Province.steel), 0.0),
                func.coalesce(func.sum(Province.oil), 0.0),
                func.coalesce(func.sum(Province.aluminium), 0.0),
                func.coalesce(func.sum(Province.tungsten), 0.0),
                func.coalesce(func.sum(Province.chromium), 0.0),
                func.coalesce(func.sum(Province.rubber), 0.0),
            )
            .join(State, Province.state_id == State.id)
            .where(State.country_id == country_id)
        )
        row = (await session.execute(stmt)).one()
        eco_res = {
            "steel": float(row[0] or 0.0),
            "oil": float(row[1] or 0.0),
            "aluminium": float(row[2] or 0.0),
            "tungsten": float(row[3] or 0.0),
            "chromium": float(row[4] or 0.0),
            "rubber": float(row[5] or 0.0),
        }

    res_bonuses: Dict[str, Any] = {}
    try:
        from cogs.research import get_research_bonuses
        res_bonuses = await get_research_bonuses(session, country_id)
    except Exception:
        pass

    return {
        "steel": eco_res["steel"] + float(res_bonuses.get("synthetic_steel", 0.0)),
        "oil": eco_res["oil"] + float(res_bonuses.get("synthetic_oil", 0.0)),
        "aluminium": eco_res["aluminium"] + float(res_bonuses.get("synthetic_aluminium", 0.0)),
        "tungsten": eco_res["tungsten"],
        "chromium": eco_res["chromium"],
        "rubber": eco_res["rubber"] + float(res_bonuses.get("synthetic_rubber", 0.0)),
        "coastal_provinces": int(coastal or 0),
    }


async def calculate_manpower_stats(
    session: AsyncSession, country: Country, profile: MilitaryProfile
) -> Tuple[int, int, int]:
    """
    Visszaadja: (teljes toborozható keret, jelenleg lekötött létszám, szabad létszám).
    A tartalékos állomány (reserve_count) 50%-os emberállományt köt le.
    """
    pop = max(0, int(country.total_population or 0))
    total_pool = int(pop * (profile.conscription_rate or 0.025))
    if profile.treaty_restricted:
        total_pool = min(total_pool, treaty_cap(country))

    units = (
        await session.scalars(
            select(MilitaryUnit).where(MilitaryUnit.country_id == country.id)
        )
    ).all()
    variants = (
        await session.scalars(
            select(MilitaryVariant).where(MilitaryVariant.country_id == country.id)
        )
    ).all()

    used = 0
    for u in units:
        spec = UNIT_CATALOG.get(u.unit_code)
        if spec:
            eff_units = (u.active_count or 0) + (u.training_count or 0) + ((u.reserve_count or 0) * 0.50)
            used += int(round(eff_units * spec["manpower"]))

    for v in variants:
        spec = UNIT_CATALOG.get(v.base_unit_code)
        if spec:
            eff_units = (v.active_count or 0) + (v.training_count or 0) + ((v.reserve_count or 0) * 0.50)
            used += int(round(eff_units * spec["manpower"]))

    free_pool = max(0, total_pool - used)
    return total_pool, used, free_pool


def _unit_focus_multiplier(support_focus: str, unit_code: str, category: str) -> float:
    if support_focus == "firepower_heavy" and (category == "Tüzérség" or unit_code in ("bomber", "cas")):
        return 1.15
    if support_focus == "mobility_recon" and unit_code in ("cavalry", "motorized", "armored_car", "light_armor"):
        return 1.15
    if support_focus == "fortress_guard" and unit_code in ("anti_air", "anti_tank", "engineers", "militia"):
        return 1.20
    return 1.0


def _unit_research_multiplier(res_bonuses: Dict[str, Any], unit_code: str, category: str) -> float:
    if unit_code == "motorized":
        return float(res_bonuses.get("armor_mult", 1.0))
    if category in ("Gyalogság", "Tüzérség"):
        return float(res_bonuses.get("infantry_mult", 1.0))
    if category == "Páncélosok":
        return float(res_bonuses.get("armor_mult", 1.0))
    if category == "Légierő":
        mult = float(res_bonuses.get("air_mult", 1.0))
        if unit_code == "bomber":
            mult *= float(res_bonuses.get("strategic_strike_mult", 1.0))
        return mult
    if category == "Haditengerészet":
        return float(res_bonuses.get("naval_mult", 1.0))
    return 1.0


def _fort_upkeep_per_level(country: Country) -> float:
    return max(5_000_000.0, (country.gdp or 0.0) * 0.0015)


async def generate_starting_armies(
    session: AsyncSession,
    overwrite: bool = False,
    dry_run: bool = False,
) -> list[str]:
    """
    Algoritmikusan kiosztja az induló haderőt minden országnak.
    - overwrite=False: kihagyja azokat az országokat, amelyeknek már van egysége.
    - dry_run=True: csak kiszámolja a várható hadrendet adatbázis-írás nélkül.
    """
    catalog = globals().get("UNIT_CATALOG") or DEFAULT_UNIT_CATALOG
    countries = (await session.scalars(select(Country))).all()
    report_lines: list[str] = []

    unit_weights = [
        ("infantry", 0.52),
        ("cavalry", 0.12),
        ("field_artillery", 0.12),
        ("light_armor", 0.08),
        ("fighter", 0.08),
        ("destroyer", 0.08),
    ]

    for country in countries:
        existing_units = (
            await session.scalars(
                select(MilitaryUnit).where(MilitaryUnit.country_id == country.id)
            )
        ).all()

        has_any = any(
            ((u.active_count or 0) + (u.reserve_count or 0) + (u.training_count or 0)) > 0
            for u in existing_units
        )
        if has_any and not overwrite:
            report_lines.append(f"⏭️ **{country.tag}**: már rendelkezik haderővel (kihagyva)")
            continue

        if overwrite and not dry_run:
            for u in existing_units:
                u.active_count = 0
                u.reserve_count = 0
                u.training_count = 0
                u.training_rounds_left = 0

        profile = await get_or_create_profile(session, country.id)
        res = await get_country_resources(session, country.id)

        pop = max(100_000, int(country.total_population or 0))
        tech = float(country.technology_level or 2.0)
        treasury = max(0.0, float(country.treasury or 0.0))
        gdp = max(0.0, float(country.gdp or 0.0))

        # 1. Emberállomány-keret (békeidős 2.5%, szerződéses korlátnál 1.5% / országonkénti felső határ)
        is_restricted = bool(getattr(profile, "treaty_restricted", False))
        base_rate = 0.015 if is_restricted else 0.025
        if not dry_run:
            profile.conscription_rate = base_rate
            if not profile.doctrine:
                profile.doctrine = "trench_defense"

        total_pool = int(pop * base_rate)
        if is_restricted:
            total_pool = min(total_pool, treaty_cap(country))

        # Az induló sereg a békeidős keret legfeljebb 55%-át köti le
        usable_mp = int(total_pool * 0.55)

        # 2. Fenntartási plafon: ne lépje túl az induló kincstár 10%-át
        max_upkeep_budget = min(treasury * 0.10, max(5_000_000.0, treasury * 0.10)) if treasury > 0 else 0.0

        # 3. Kiosztható fegyvernemek szűrése tech, nyersanyag, partvidék és békeszerződés alapján
        eligible: list[tuple[str, float]] = []
        for code, weight in unit_weights:
            spec = catalog.get(code)
            if not spec:
                continue
            if tech < spec.get("min_tech", 1.0):
                continue
            if is_restricted and spec.get("banned_by_treaty", False):
                continue
            if spec.get("coastal_required", False) and res.get("coastal_provinces", 0) <= 0:
                continue

            req_res = spec.get("resources", {})
            if any(res.get(r_name, 0.0) < req_val for r_name, req_val in req_res.items()):
                continue

            eligible.append((code, weight))

        fallback_code = (
            "infantry"
            if ("infantry" in catalog and res.get("steel", 0.0) >= 1)
            else ("militia" if "militia" in catalog else next(iter(catalog)))
        )
        if not eligible:
            eligible = [(fallback_code, 1.0)]

        weight_sum = sum(w for _, w in eligible)
        allocated: dict[str, tuple[int, int]] = {}
        spent_upkeep = 0.0

        for code, weight in eligible:
            spec = catalog[code]
            share = weight / weight_sum
            unit_mp = max(1, int(spec["manpower"]))

            # Átlagos fenntartás 40% aktív (1.0x) + 60% tartalék (0.45x) mellett = 0.67x
            avg_upkeep = spec["upkeep"] * 0.67

            by_mp = int((usable_mp * share) // unit_mp)
            by_budget = int((max_upkeep_budget * share) // max(1.0, avg_upkeep))
            count = min(by_mp, by_budget)

            if code == "destroyer" and count > 0 and res.get("coastal_provinces", 0) >= 4:
                count = max(count, 2)

            if count > 0:
                active = math.ceil(count * 0.40)
                reserve = count - active
                allocated[code] = (active, reserve)
                spent_upkeep += (active * spec["upkeep"]) + (reserve * spec["upkeep"] * 0.45)

        if not allocated and fallback_code in catalog:
            fb_spec = catalog[fallback_code]
            allocated[fallback_code] = (0, 1)
            spent_upkeep += fb_spec["upkeep"] * 0.45

        if not dry_run:
            for code, (act, rsv) in allocated.items():
                u_rec = await get_or_create_unit(session, country.id, code)
                u_rec.active_count = act
                u_rec.reserve_count = rsv
            # az új haderő alapból hadseregcsoportokba kerül (felülírásnál a régi csoportok helyett)
            from simulation import hadseregcsoport as hcs
            from database.models import HadseregcsoportEgyseg
            if overwrite:
                for regi in await hcs.csoportok(session, country.id):
                    for e in (await session.scalars(select(HadseregcsoportEgyseg).where(
                            HadseregcsoportEgyseg.csoport_id == regi.id))).all():
                        await session.delete(e)
                    await session.delete(regi)
                await session.flush()
            await session.flush()
            await hcs.alap_beosztas(session, country)

        summary_parts = [f"{code}: {a}+{r}" for code, (a, r) in allocated.items()]
        report_lines.append(
            f"✅ **{country.tag}**: {', '.join(summary_parts)} *(fenntartás: ~{format_currency(spent_upkeep)}/kör)*"
        )

    return report_lines


async def calculate_military_summary(
    session: AsyncSession, country: Country, kivalasztas: Optional[Dict[str, float]] = None
) -> Dict[str, Any]:
    """Kiszámítja az ország katonai erejét, harcászati mutatóit és fenntartási költségét.

    kivalasztas: ha meg van adva, csak ezek az alakulatok számítanak, ennyi aktív darabbal
    ('u:<egységkód>' / 'v:<variánskód>' -> darab). Így számoljuk egy front erejét."""
    profile = await get_or_create_profile(session, country.id)
    units = (
        await session.scalars(
            select(MilitaryUnit).where(MilitaryUnit.country_id == country.id)
        )
    ).all()
    variants = (
        await session.scalars(
            select(MilitaryVariant).where(MilitaryVariant.country_id == country.id)
        )
    ).all()
    resources = await get_country_resources(session, country.id)

    res_bonuses: Dict[str, Any] = {}
    try:
        from cogs.research import get_research_bonuses
        res_bonuses = await get_research_bonuses(session, country.id)
    except Exception:
        pass

    mil_mod_bonus = 0.0
    try:
        from simulation.economy import get_country_modifier_sum
        mil_mod_bonus = await get_country_modifier_sum(session, country.id, "MILITARY")
    except Exception:
        pass

    tier_cfg = EQUIPMENT_TIERS.get(profile.equipment_tier or "standard", EQUIPMENT_TIERS["standard"])
    focus_cfg = SUPPORT_FOCUSES.get(profile.support_focus or "balanced", SUPPORT_FOCUSES["balanced"])

    raw_upkeep = 0.0
    motorized_upkeep = 0.0
    non_motorized_upkeep = 0.0
    oil_needed = 0.0
    land_power = 0.0
    motorized_power = 0.0
    naval_power = 0.0
    air_power = 0.0

    soft_attack = 0.0
    hard_attack = 0.0
    defense = 0.0
    anti_air = 0.0
    recon = 0.0

    active_total = 0
    reserve_total = 0
    training_total = 0
    categories_present = set()

    from simulation.szukseglet import helyzet as nyersanyag_helyzet, harcertek_szorzo
    nyersanyag = await nyersanyag_helyzet(session, country)

    def _accumulate_entry(
        spec: Dict[str, Any],
        code: str,
        act: int,
        res: int,
        trn: int,
        tuning_cfg: Dict[str, Any],
    ):
        nonlocal raw_upkeep, motorized_upkeep, non_motorized_upkeep, oil_needed
        nonlocal land_power, motorized_power, naval_power, air_power
        nonlocal soft_attack, hard_attack, defense, anti_air, recon
        nonlocal active_total, reserve_total, training_total

        if act == 0 and res == 0 and trn == 0:
            return

        categories_present.add(spec["category"])
        active_total += act
        reserve_total += res
        training_total += trn

        eff_count = act + (trn * 0.45) + (res * 0.15)
        focus_mult = _unit_focus_multiplier(profile.support_focus or "balanced", code, spec["category"])
        # kutatási szorzó, és levonás, ha a felszereléséhez hiányzik gumi, volfrám vagy króm
        branch_res_mult = (_unit_research_multiplier(res_bonuses, code, spec["category"])
                           * harcertek_szorzo(nyersanyag, spec))

        unit_upkeep = spec["upkeep"] * tier_cfg["upkeep_mult"] * tuning_cfg["upkeep_mult"]
        if profile.doctrine == "mass_assault" and code in ("infantry", "militia"):
            unit_upkeep *= 0.85

        entry_upkeep = (act * unit_upkeep) + (res * unit_upkeep * 0.45) + (trn * unit_upkeep * 0.75)
        raw_upkeep += entry_upkeep
        is_motorized = (code == "motorized") or (spec["category"] in ("Páncélosok", "Légierő", "Haditengerészet"))
        if is_motorized:
            motorized_upkeep += entry_upkeep
            oil_needed += (act + trn * 0.60 + res * 0.20) * float(spec.get("resources", {}).get("oil", 0.0))
        else:
            non_motorized_upkeep += entry_upkeep

        pwr = (
            eff_count
            * spec["power"]
            * tier_cfg["power_mult"]
            * tuning_cfg["power_mult"]
            * focus_mult
            * branch_res_mult
        )
        if spec["category"] == "Haditengerészet":
            naval_power += pwr
        elif spec["category"] == "Légierő":
            air_power += pwr
        else:
            land_power += pwr
            if is_motorized:
                motorized_power += pwr

        soft_attack += (
            eff_count
            * spec.get("soft_attack", spec["power"])
            * tier_cfg["power_mult"]
            * tuning_cfg["power_mult"]
            * focus_mult
            * branch_res_mult
        )
        hard_attack += (
            eff_count
            * spec.get("hard_attack", spec["power"] * 0.3)
            * tier_cfg["power_mult"]
            * tuning_cfg["hard_mult"]
            * focus_mult
            * branch_res_mult
        )
        defense += (
            eff_count
            * spec.get("defense", spec["power"])
            * tier_cfg["power_mult"]
            * tuning_cfg["defense_mult"]
            * focus_mult
            * branch_res_mult
        )
        anti_air += eff_count * spec.get("anti_air", 1.0) * focus_mult
        recon += eff_count * spec.get("recon", 2.0) * tuning_cfg["recon_mult"]

    for u in units:
        spec = UNIT_CATALOG.get(u.unit_code)
        if spec:
            if kivalasztas is not None:
                _accumulate_entry(spec, u.unit_code, kivalasztas.get(f"u:{u.unit_code}", 0), 0, 0,
                                  VARIANT_TUNINGS["standard"])
                continue
            _accumulate_entry(
                spec,
                u.unit_code,
                u.active_count or 0,
                u.reserve_count or 0,
                u.training_count or 0,
                VARIANT_TUNINGS["standard"],
            )

    for v in variants:
        spec = UNIT_CATALOG.get(v.base_unit_code)
        if spec:
            t_cfg = VARIANT_TUNINGS.get(v.tuning or "standard", VARIANT_TUNINGS["standard"])
            if kivalasztas is not None:
                _accumulate_entry(spec, v.base_unit_code, kivalasztas.get(f"v:{v.variant_code}", 0), 0, 0, t_cfg)
                continue
            _accumulate_entry(
                spec,
                v.base_unit_code,
                v.active_count or 0,
                v.reserve_count or 0,
                v.training_count or 0,
                t_cfg,
            )

    # Rétegzett szorzók: outfit (focus), tech, készültség, háborús állapot
    m_tech = 1.00 + max(0.0, float(country.technology_level or 3.0) - 2.0) * 0.08
    r_key = getattr(profile, "readiness", None)
    m_readiness = READINESS_CONFIG[r_key]["upkeep_mult"] if r_key in READINESS_CONFIG else 1.00

    m_war = 1.00
    try:
        from cogs.war import War, WarParticipant
        in_war = await session.scalar(
            select(War.id)
            .join(WarParticipant, WarParticipant.war_id == War.id)
            .where(War.status == "active", WarParticipant.country_id == country.id)
            .limit(1)
        )
        if in_war:
            m_war = 1.25
    except Exception:
        pass

    base_mult = focus_cfg["upkeep_mult"] * m_tech * m_readiness * m_war
    mot_total = motorized_upkeep * base_mult
    non_mot_total = non_motorized_upkeep * base_mult

    # Olajhiány-felár (0% ha van elég olaj, max +30% a motorizált/légi/tengeri szegmensre; >50% hiánynál harcérték-csökkenés)
    oil_pwr_mult = 1.0
    shortage_ratio = 0.0
    if oil_needed > 0.0:   # az ipar is ugyanebből az olajból él
        olaj = nyersanyag["oil"]
        shortage_ratio = 1.0 - olaj["fedezet"] if olaj["hianyos"] else 0.0
    if shortage_ratio > 0.0:
        mot_total *= (1.0 + 0.30 * shortage_ratio)
        if shortage_ratio > 0.50:
            oil_pwr_mult = 1.0 - 0.20 * ((shortage_ratio - 0.50) / 0.50)
            land_power = (land_power - motorized_power) + (motorized_power * oil_pwr_mult)
            air_power *= oil_pwr_mult
            naval_power *= oil_pwr_mult

    # GDP-arányos éves erődítmény-fenntartás
    fort_mult = 1.15 if profile.support_focus == "fortress_guard" else 1.00
    fort_upkeep = _fort_upkeep_per_level(country) * (profile.fortification_level or 0) * fort_mult
    final_upkeep = round(non_mot_total + mot_total + fort_upkeep, 2)

    if profile.doctrine == "grand_fleet":
        naval_power *= 1.15

    # Kombinált fegyvernemi szinergia (+2.5% / aktív haderőnem, max +10%)
    combined_arms_bonus = 1.0 + min(0.10, max(0, len(categories_present) - 1) * 0.025)

    tech_mult = 0.8 + ((country.technology_level or 3.0) * 0.1)
    effective_loyalty = clamp(profile.loyalty + tier_cfg["loyalty_bonus"], 0.0, 1.0)
    loyalty_mult = 0.6 + (effective_loyalty * 0.5)
    elec_mult = float(res_bonuses.get("electronics_combat_mult", 1.0))
    mod_mult = max(0.50, 1.0 + mil_mod_bonus)
    global_mult = tech_mult * loyalty_mult * combined_arms_bonus * elec_mult * mod_mult

    air_def_bonus = float(res_bonuses.get("air_defense_bonus", 0.0))
    total_raw_power = land_power + air_power + naval_power
    effective_power = round(total_raw_power * global_mult, 1)

    return {
        "profile": profile,
        "units": units,
        "variants": variants,
        "resources": resources,
        "research_bonuses": res_bonuses,
        "upkeep": final_upkeep,
        "annual_upkeep": final_upkeep,
        "effective_power": effective_power,
        "land_power": round(land_power * global_mult, 1),
        "air_power": round(air_power * global_mult, 1),
        "naval_power": round(naval_power * global_mult, 1),
        "soft_attack": round(soft_attack * global_mult, 1),
        "hard_attack": round(hard_attack * global_mult, 1),
        "defense": round(defense * global_mult, 1),
        "anti_air": round(anti_air * tech_mult * (1.0 + air_def_bonus), 1),
        "recon": round(recon, 1),
        "combined_arms_bonus": combined_arms_bonus,
        "active_total": active_total,
        "reserve_total": reserve_total,
        "training_total": training_total,
    }


async def process_military_round(
    session: AsyncSession,
    current_round: int,
    game_years: Optional[float] = None,
    mil_budget_map: Optional[Dict[int, float]] = None,
) -> Dict[int, Dict[str, Any]]:
    """Körzáráskor futó fedezet-alapú hadsereg-ciklus (fenntartás, kiképzés, lojalitás, dezertálás)."""
    gy = (
        float(game_years)
        if game_years is not None
        else float((await session.scalar(select(GameState.game_years_per_round).limit(1))) or 1.0)
    )
    countries = (await session.scalars(select(Country))).all()
    results: Dict[int, Dict[str, Any]] = {}

    for country in countries:
        summary = await calculate_military_summary(session, country)
        profile: MilitaryProfile = summary["profile"]
        annual_upkeep = summary["upkeep"]
        period_upkeep = round(annual_upkeep * gy, 2)
        graduated_notes = []

        for u in summary["units"]:
            if (u.training_count or 0) > 0:
                u.training_rounds_left = max(0, (u.training_rounds_left or 1) - 1)
                if u.training_rounds_left == 0:
                    finished = u.training_count
                    u.active_count = (u.active_count or 0) + finished
                    u.training_count = 0
                    spec = UNIT_CATALOG.get(u.unit_code, {"name": u.unit_code})
                    graduated_notes.append(f"{finished}x {spec['name']} kiképzése befejeződött")

        for v in summary["variants"]:
            if (v.training_count or 0) > 0:
                v.training_rounds_left = max(0, (v.training_rounds_left or 1) - 1)
                if v.training_rounds_left == 0:
                    finished = v.training_count
                    v.active_count = (v.active_count or 0) + finished
                    v.training_count = 0
                    graduated_notes.append(f"{finished}x ⭐ {v.custom_name} kiképzése befejeződött")

        if period_upkeep > 0:
            if mil_budget_map is not None:
                budget_paid = float(mil_budget_map.get(country.id, 0.0))
                diff = budget_paid - period_upkeep
                if diff >= 0:
                    loyalty_bonus = min(0.02, 0.005 + (diff / max(1.0, period_upkeep)) * 0.01)
                    profile.loyalty = clamp((profile.loyalty or 0.8) + loyalty_bonus, 0.0, 1.0)
                    if hasattr(profile, "doctrine_xp"):
                        xp_bonus = min(10.0, (diff / max(1.0, period_upkeep)) * 5.0)
                        profile.doctrine_xp = float(getattr(profile, "doctrine_xp", 0.0) or 0.0) + xp_bonus
                else:
                    shortfall = abs(diff)
                    country.treasury = (country.treasury or 0.0) - shortfall
                    session.add(
                        RoundLog(
                            round_number=current_round,
                            country_id=country.id,
                            event_type="MILITARY_UNDERFUNDED",
                            description=f"Hadügyi keret alulfinanszírozott: -{format_currency(shortfall)} pótlás a kincstárból.",
                        )
                    )
            else:
                country.treasury = (country.treasury or 0.0) - period_upkeep
                if (country.treasury or 0.0) > 0:
                    profile.loyalty = clamp((profile.loyalty or 0.8) + 0.01, 0.0, 1.0)

            if (country.treasury or 0.0) < 0:
                profile.loyalty = clamp((profile.loyalty or 0.8) - 0.08, 0.0, 1.0)
                if country.treasury < -(country.gdp or 0.0) * 0.05:
                    active_units = [u for u in summary["units"] if (u.active_count or 0) > 0]
                    if active_units:
                        biggest = max(active_units, key=lambda x: x.active_count or 0)
                        demob = max(1, int((biggest.active_count or 0) * 0.10))
                        biggest.active_count = max(0, (biggest.active_count or 0) - demob)
                        biggest.reserve_count = (biggest.reserve_count or 0) + demob
                        if (profile.fortification_level or 0) > 0:
                            profile.fortification_level -= 1
                        session.add(
                            RoundLog(
                                round_number=current_round,
                                country_id=country.id,
                                event_type="MILITARY_DESERTION",
                                description=f"Fizetésképtelenség: {demob}x {biggest.unit_code} tartalékba vonva, erődítmény romlott.",
                            )
                        )
                if (profile.loyalty or 0.8) < 0.30:
                    session.add(
                        RoundLog(
                            round_number=current_round,
                            country_id=country.id,
                            event_type="COUP_RISK",
                            description="FIGYELEM: Alacsony tiszti lojalitás (<30%) — katonai puccs kockázata!",
                        )
                    )
                auto_monetize = False
                try:
                    from simulation.crisis import get_or_create_monetary_state
                    monetary = await get_or_create_monetary_state(session, country.id)
                    auto_monetize = bool(getattr(monetary, "auto_monetize_deficit", False))
                except Exception:
                    pass
                if not auto_monetize:
                    country.national_debt = (country.national_debt or 0.0) + abs(country.treasury)
                    country.treasury = 0.0

        plans = (
            await session.scalars(select(WarPlan).where(WarPlan.planner_id == country.id))
        ).all()
        for wp in plans:
            wp.preparation = min(0.20, round((wp.preparation or 0.05) + 0.05, 2))

        if graduated_notes:
            session.add(
                RoundLog(
                    round_number=current_round,
                    country_id=country.id,
                    event_type="MILITARY_TRAINING",
                    description="; ".join(graduated_notes),
                )
            )

        results[country.id] = {
            "upkeep": period_upkeep,
            "annual_upkeep": annual_upkeep,
            "graduated": graduated_notes,
            "loyalty": profile.loyalty,
        }

    return results


# =====================================================================
# DISCORD COG ÉS SLASH PARANCSOK
# =====================================================================

class MilitaryCog(
    commands.GroupCog,
    group_name="military",
    description="Hadsereg: egységek, katalógus, gyártás és beállítások",
):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        """Létrehozza vagy visszafelé kompatibilisen frissíti a katonai táblákat."""
        self.bot.add_dynamic_items(FegyverAjanlatGomb)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            res = await conn.execute(text("PRAGMA table_info(military_profiles)"))
            cols = {row[1] for row in res.fetchall()}
            if cols:
                if "fortification_level" not in cols:
                    await conn.execute(
                        text("ALTER TABLE military_profiles ADD COLUMN fortification_level INTEGER DEFAULT 0")
                    )
                if "treaty_restricted" not in cols:
                    await conn.execute(
                        text("ALTER TABLE military_profiles ADD COLUMN treaty_restricted BOOLEAN DEFAULT 0")
                    )
                if "equipment_tier" not in cols:
                    await conn.execute(
                        text("ALTER TABLE military_profiles ADD COLUMN equipment_tier VARCHAR DEFAULT 'standard'")
                    )
                if "support_focus" not in cols:
                    await conn.execute(
                        text("ALTER TABLE military_profiles ADD COLUMN support_focus VARCHAR DEFAULT 'balanced'")
                    )

            # Régi 'artillery' kód migrálása 'heavy_artillery'-re, ha még nincs ütközés
            await conn.execute(
                text(
                    "UPDATE OR IGNORE military_units SET unit_code = 'heavy_artillery' WHERE unit_code = 'artillery'"
                )
            )

        # a meglévő seregek egyszeri alapbeosztása hadseregcsoportokba
        from simulation import hadseregcsoport as hcs
        async with get_session() as session:
            await hcs.egyszeri_potlas(session)

    async def _get_player_country(self, session: AsyncSession, user_id: int) -> Optional[Country]:
        return await session.scalar(
            select(Country).where(Country.discord_user_id == user_id)
        )

    async def _resolve_target_unit(
        self, session: AsyncSession, country_id: int, raw_code: str
    ) -> Optional[Tuple[bool, Any, Dict[str, Any], Dict[str, Any]]]:
        """
        Felold egy alapegységet vagy egyedi variánst (`var:<variant_code>`).
        Visszatér: (is_variant, db_record, base_spec, tuning_cfg)
        """
        if raw_code.startswith("var:"):
            v_code = raw_code[4:]
            var = await session.scalar(
                select(MilitaryVariant).where(
                    MilitaryVariant.country_id == country_id,
                    MilitaryVariant.variant_code == v_code,
                )
            )
            if not var:
                return None
            base_spec = UNIT_CATALOG.get(var.base_unit_code)
            if not base_spec:
                return None
            tuning_cfg = VARIANT_TUNINGS.get(var.tuning or "standard", VARIANT_TUNINGS["standard"])
            return True, var, base_spec, tuning_cfg

        spec = UNIT_CATALOG.get(raw_code)
        if not spec:
            return None
        u_rec = await get_or_create_unit(session, country_id, raw_code)
        return False, u_rec, spec, VARIANT_TUNINGS["standard"]

    # -----------------------------------------------------------------
    # 1. /military status
    # -----------------------------------------------------------------
    @app_commands.command(
        name="status",
        description="Országod (vagy más ország) részletes hadereje, harcászati mutatói és variánsai",
    )
    @app_commands.autocomplete(country_tag=_military_country_ac)
    @app_commands.describe(country_tag="Opcionális országkód (pl. HUN, GER) – idegen országra hírszerzési becslést ad")
    async def status(self, interaction: discord.Interaction, country_tag: Optional[str] = None):
        async with get_session() as session:
            own_country = await self._get_player_country(session, interaction.user.id)

            if country_tag:
                target = await session.scalar(
                    select(Country).where(Country.tag == country_tag.upper())
                )
                if not target:
                    return await interaction.response.send_message(
                        f"❌ Nem található `{country_tag.upper()}` kódú ország.", ephemeral=True
                    )
            else:
                target = own_country
                if not target:
                    return await interaction.response.send_message(
                        "❌ Nincs hozzád rendelt ország. Adj meg egy `country_tag`-et!", ephemeral=True
                    )

            is_own = (own_country and own_country.id == target.id) or _is_gm(interaction)
            summary = await calculate_military_summary(session, target)
            profile: MilitaryProfile = summary["profile"]
            res = summary["resources"]
            total_pool, used_mp, free_mp = await calculate_manpower_stats(session, target, profile)
            sym = target.currency_symbol or "$"

            fog = 1.0 if is_own else random.uniform(0.85, 1.15)
            treaty_badge = "📜 **Békeszerződéses fegyverkorlátozás alatt!**\n" if profile.treaty_restricted else ""
            syn_pct = (summary["combined_arms_bonus"] - 1.0) * 100

            embed = discord.Embed(
                title=f"⚔️ Vezérkari jelentés — {target.name} ({target.tag})",
                description=(
                    f"{treaty_badge}"
                    + ("Saját vezérkari jelentés" if is_own else "🕵️ *Katonai attasé jelentése (±15% becslés)*")
                ),
                color=discord.Color.dark_red() if is_own else discord.Color.orange(),
            )

            embed.add_field(
                name="📊 Összhaderő és harcászati mutatók",
                value=(
                    f"• **Összharcérték:** `{summary['effective_power'] * fog:,.1f}` pont *(Szinergia: `+{syn_pct:.1f}%`)*\n"
                    f"  *(Szárazföld: `{summary['land_power'] * fog:,.0f}` | Légierő: `{summary['air_power'] * fog:,.0f}` | Flotta: `{summary['naval_power'] * fog:,.0f}`)*\n"
                    f"• **Tűzerő / Páncéltörés / Védelem:** `{summary['soft_attack'] * fog:,.0f}` / `{summary['hard_attack'] * fog:,.0f}` / `{summary['defense'] * fog:,.0f}`\n"
                    f"• **Légvédelem / Felderítés:** `{summary['anti_air'] * fog:,.0f}` / `{summary['recon'] * fog:,.0f}`\n"
                    f"• **Fenntartás:** `{format_currency(summary['upkeep'] * fog, sym)}/év` | **Lojalitás:** `{profile.loyalty * 100:.0f}%`"
                ),
                inline=False,
            )

            embed.add_field(
                name="⚙️ Hadsereg-beállítások",
                value=(
                    f"• **Doktrína:** `{DOCTRINE_LABELS.get(profile.doctrine, profile.doctrine)}`\n"
                    f"• **Felszereltség:** `{profile.equipment_tier}` | **Fókusz:** `{profile.support_focus}`\n"
                    f"• **Erődvonalak:** `{profile.fortification_level}/10` szint"
                ),
                inline=True,
            )

            embed.add_field(
                name="👥 Emberállomány és nyersanyag",
                value=(
                    f"• **Sorozás:** {sorozas_nev(profile.conscription_rate)}\n"
                    f"• **Emberállomány:** `{int(free_mp * fog):,}` szabad / `{int(total_pool * fog):,}` fő keret\n"
                    f"• 🔩 `{res['steel']:.0f}` | 🛢️ `{res['oil']:.0f}` | 🪙 `{res['aluminium']:.0f}` | ⚙️ `{res['tungsten']:.0f}` | 🛡️ `{res['chromium']:.0f}` | 🌳 `{res['rubber']:.0f}` | ⚓ `{res['coastal_provinces']}`"
                ),
                inline=True,
            )

            unit_lines = []
            for v in summary["variants"]:
                act = int((v.active_count or 0) * fog)
                rsv = int((v.reserve_count or 0) * fog)
                trn = int((v.training_count or 0) * fog)
                if act == 0 and rsv == 0 and trn == 0:
                    continue
                trn_str = f" | 🔰 `{trn}` ({v.training_rounds_left} kör)" if trn > 0 else ""
                unit_lines.append(
                    f"• ⭐ **{v.custom_name}** (`{v.variant_code}`): Aktív `{act}` | Raktár `{rsv}`{trn_str}"
                )

            for u in summary["units"]:
                spec = UNIT_CATALOG.get(u.unit_code)
                if not spec:
                    continue
                act = int((u.active_count or 0) * fog)
                rsv = int((u.reserve_count or 0) * fog)
                trn = int((u.training_count or 0) * fog)
                if act == 0 and rsv == 0 and trn == 0:
                    continue
                trn_str = f" | 🔰 `{trn}` ({u.training_rounds_left} kör)" if trn > 0 else ""
                unit_lines.append(
                    f"• **{spec['name']}**: Aktív `{act}` | Raktár `{rsv}`{trn_str}"
                )

            embed.add_field(
                name="🎖️ Hadrend (alakulatok és elit variánsok)",
                value="\n".join(unit_lines)[:1024] if unit_lines else "*Nincs még felállított katonai alakulat.*",
                inline=False,
            )

            if is_own:
                plans = (
                    await session.scalars(select(WarPlan).where(WarPlan.planner_id == target.id))
                ).all()
                if plans:
                    plan_lines = []
                    for wp in plans:
                        t_c = await session.get(Country, wp.target_id)
                        t_tag = t_c.tag if t_c else f"#{wp.target_id}"
                        plan_lines.append(
                            f"• **{wp.codename}** (`{t_tag}` ellen) — Felkészültség: `+{wp.preparation * 100:.0f}% / +20%`"
                        )
                    embed.add_field(
                        name="🗺️ Aktív haditervek (`/military warplan`)",
                        value="\n".join(plan_lines)[:1024],
                        inline=False,
                    )

            await interaction.response.send_message(embed=embed, ephemeral=is_own)

    # -----------------------------------------------------------------
    # 2. /military catalog (Haderőnemre szűrhető + részletes adatlap)
    # -----------------------------------------------------------------
    @app_commands.command(
        name="catalog",
        description="Részletes 1921–1949 eszközkatalógus (szűrhető haderőnemre vagy konkrét egységre)",
    )
    @app_commands.choices(
        category=[
            app_commands.Choice(name="Összes haderőnem (áttekintő)", value="all"),
            app_commands.Choice(name="🪖 Gyalogság és különleges erők", value="Gyalogság"),
            app_commands.Choice(name="🛡️ Páncélosok és gépesített erők", value="Páncélosok"),
            app_commands.Choice(name="💥 Tüzérség és támogatók", value="Tüzérség"),
            app_commands.Choice(name="✈️ Légierő", value="Légierő"),
            app_commands.Choice(name="⚓ Haditengerészet", value="Haditengerészet"),
        ]
    )
    @app_commands.autocomplete(unit_detail=unit_autocomplete)
    @app_commands.describe(
        category="Haderőnem szűrő",
        unit_detail="Opcionális: egy konkrét egység teljes harcászati adatlapja",
    )
    async def catalog(
        self,
        interaction: discord.Interaction,
        category: Optional[app_commands.Choice[str]] = None,
        unit_detail: Optional[str] = None,
    ):
        if unit_detail:
            code = unit_detail[4:] if unit_detail.startswith("var:") else unit_detail
            spec = UNIT_CATALOG.get(code)
            if not spec:
                return await interaction.response.send_message(
                    "❌ Nem található ilyen egység a katalógusban.", ephemeral=True
                )

            res_req = ", ".join(f"{k}: {v}" for k, v in spec["resources"].items()) or "nincs nyersanyagigény"
            terrain_str = (
                ", ".join(f"{t}: {b:+.0%}" for t, b in spec.get("terrain_bonus", {}).items())
                or "semleges minden terepen"
            )
            embed = discord.Embed(
                title=f"📋 Egység adatlap — {spec['name']} (`{code}`)",
                description=f"**Haderőnem:** {spec['category']} | **Szerepkör:** {spec.get('role', '-')}",
                color=discord.Color.blue(),
            )
            embed.add_field(
                name="💰 Gazdasági és toborzási adatok",
                value=(
                    f"• Import ár: `{format_currency(spec['buy_cost'])}` | Hazai gyártás: `{format_currency(spec['prod_cost'])}`\n"
                    f"• Fenntartás: `{format_currency(spec['upkeep'])}/kör` | Kiképzés: `{spec['train_rounds']}` kör\n"
                    f"• Létszám: `{spec['manpower']:,}` fő | Tech követelmény: `{spec['min_tech']}`\n"
                    f"• Nyersanyag/egység: `{res_req}`"
                ),
                inline=False,
            )
            embed.add_field(
                name="⚔️ Harcászati statisztikák",
                value=(
                    f"• Alap harcérték: `{spec['power']}`\n"
                    f"• Élőerő elleni tűzerő: `{spec.get('soft_attack', spec['power'])}`\n"
                    f"• Páncéltörés / ostrom: `{spec.get('hard_attack', 0)}`\n"
                    f"• Védelem: `{spec.get('defense', spec['power'])}` | Légvédelem: `{spec.get('anti_air', 0)}` | Felderítés: `{spec.get('recon', 0)}`\n"
                    f"• Terepbónuszok: `{terrain_str}`"
                ),
                inline=False,
            )
            return await interaction.response.send_message(embed=embed, ephemeral=True)

        selected_cat = category.value if category else "all"

        if selected_cat == "all":
            embed = discord.Embed(
                title="📖 Katonai eszközkatalógus (1921–1949, összes haderőnem)",
                description=(
                    "Egy haderőnem (`/military catalog category:...`) vagy egy egység (`unit_detail`) teljes adatlapját is lekérheted.\n"
                    "`[📜]` = Békeszerződéses korlátozás alatt tiltott | `[⚓]` = Kikötő szükséges"
                ),
                color=discord.Color.blue(),
            )
            grouped: Dict[str, List[str]] = {}
            for code, spec in UNIT_CATALOG.items():
                tags = ("📜" if spec["banned_by_treaty"] else "") + ("⚓" if spec["coastal_required"] else "")
                tag_txt = f" [{tags}]" if tags else ""
                line = (
                    f"• `{code}` **{spec['name']}**{tag_txt} — "
                    f"Gyártás: `{format_currency(spec['prod_cost'])}` | Erő: `{spec['power']}` | Tech: `{spec['min_tech']}`"
                )
                grouped.setdefault(spec["category"], []).append(line)

            for cat_name, lines in grouped.items():
                embed.add_field(name=f"🔹 {cat_name}", value="\n".join(lines)[:1024], inline=False)

            return await interaction.response.send_message(embed=embed, ephemeral=True)

        embed = discord.Embed(
            title=f"📖 Eszközkatalógus — {selected_cat}",
            description="Részletes harcászati és gyártási mutatók az adott haderőnemhez:",
            color=discord.Color.blue(),
        )
        for code, spec in UNIT_CATALOG.items():
            if spec["category"] != selected_cat:
                continue
            res_req = ", ".join(f"{k}: {v}" for k, v in spec["resources"].items()) or "nincs"
            terrain_str = ", ".join(f"{t}:{b:+.0%}" for t, b in spec.get("terrain_bonus", {}).items()) or "-"
            tags = []
            if spec["coastal_required"]:
                tags.append("⚓ Kikötő")
            if spec["banned_by_treaty"]:
                tags.append("📜 Tiltott")
            tag_str = f" | {' '.join(tags)}" if tags else ""

            embed.add_field(
                name=f"{spec['name']} (`{code}`) — *{spec.get('role', '')}*",
                value=(
                    f"• Import: `{format_currency(spec['buy_cost'])}` | Hazai: `{format_currency(spec['prod_cost'])}` | Fenntartás: `{format_currency(spec['upkeep'])}/kör` | Tech: `{spec['min_tech']}`\n"
                    f"• Erő: `{spec['power']}` (Soft `{spec.get('soft_attack')}` / Hard `{spec.get('hard_attack')}` / Def `{spec.get('defense')}` / AA `{spec.get('anti_air')}` / Recon `{spec.get('recon')}`)\n"
                    f"• Létszám: `{spec['manpower']:,}` | Kiképzés: `{spec['train_rounds']}` kör | Nyersanyag: `{res_req}` | Terep: `{terrain_str}`{tag_str}"
                ),
                inline=False,
            )

        await interaction.response.send_message(embed=embed, ephemeral=True)

    # -----------------------------------------------------------------
    # 3. /military outfit & /military variant
    # -----------------------------------------------------------------
    @app_commands.command(
        name="outfit",
        description="Hadsereged felszereltségi színvonalának és hadrendi fókuszának testreszabása",
    )
    @app_commands.choices(
        equipment_tier=[
            app_commands.Choice(name="Tartalékos / spórolós (-20% költség, -12% harcérték)", value="austerity"),
            app_commands.Choice(name="Szabványos reguláris (100% költség, 100% harcérték)", value="standard"),
            app_commands.Choice(name="Elit / gárda felszerelés (+35% költség, +22% harcérték)", value="elite"),
        ],
        support_focus=[
            app_commands.Choice(name="Kiegyensúlyozott hadrend", value="balanced"),
            app_commands.Choice(name="Tűzerő- és tüzérségi fölény (+15% tüzérség/bombázó)", value="firepower_heavy"),
            app_commands.Choice(name="Mozgékonyság és felderítés (+15% gyors egységek)", value="mobility_recon"),
            app_commands.Choice(name="Erőd- és légvédelmi hadrend (+20% védelem/AA)", value="fortress_guard"),
        ],
    )
    async def outfit(
        self,
        interaction: discord.Interaction,
        equipment_tier: Optional[app_commands.Choice[str]] = None,
        support_focus: Optional[app_commands.Choice[str]] = None,
    ):
        if not equipment_tier and not support_focus:
            return await interaction.response.send_message(
                "❌ Válassz legalább egy beállítást (`equipment_tier` vagy `support_focus`)!", ephemeral=True
            )

        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            profile = await get_or_create_profile(session, country.id)
            changes = []
            if equipment_tier:
                profile.equipment_tier = equipment_tier.value
                changes.append(f"Felszereltség: **{equipment_tier.name}**")
            if support_focus:
                profile.support_focus = support_focus.value
                changes.append(f"Hadrendi fókusz: **{support_focus.name}**")

            await session.commit()
            await interaction.response.send_message(
                f"⚙️ **{country.name}** hadsereg-szabványai frissítve:\n• " + "\n• ".join(changes)
            )

    @app_commands.command(
        name="variant",
        description="Saját elnevezésű és műszaki hangolású elit hadosztály-sablon létrehozása",
    )
    @app_commands.autocomplete(base_unit=unit_autocomplete)
    @app_commands.choices(
        tuning=[
            app_commands.Choice(name="Kiegyensúlyozott hadosztály-sablon (1.0x)", value="standard"),
            app_commands.Choice(name="Nehézpáncélzatú / megerősített (+20% ár, +25% védelem és páncéltörés)", value="heavy_kit"),
            app_commands.Choice(name="Tűzerő-fókuszú (+18% ár, +25% támadó tűzerő)", value="firepower_kit"),
            app_commands.Choice(name="Gyorsreagálású / felderítő (+12% ár, +35% felderítés)", value="mobility_kit"),
            app_commands.Choice(name="Egyszerűsített tömeggyártás (-20% ár, -12% harcérték)", value="budget_kit"),
        ]
    )
    @app_commands.describe(
        base_unit="Melyik katalógus-egységre épüljön a sablon",
        custom_name="Az alakulat egyedi neve (pl. Szent László hadosztály)",
        tuning="Műszaki és harcászati hangolás",
    )
    async def variant(
        self,
        interaction: discord.Interaction,
        base_unit: str,
        custom_name: str,
        tuning: app_commands.Choice[str],
    ):
        clean_base = base_unit[4:] if base_unit.startswith("var:") else base_unit
        if clean_base not in UNIT_CATALOG:
            return await interaction.response.send_message("❌ Érvénytelen alapegység-típus.", ephemeral=True)

        name_clean = custom_name.strip()[:60]
        if len(name_clean) < 3:
            return await interaction.response.send_message(
                "❌ Adj meg legalább 3 karakter hosszú nevet!", ephemeral=True
            )

        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            existing = (
                await session.scalars(
                    select(MilitaryVariant).where(MilitaryVariant.country_id == country.id)
                )
            ).all()
            if len(existing) >= 8:
                return await interaction.response.send_message(
                    "❌ Legfeljebb 8 egyedi alakulat-sablont tarthatsz fenn országonként.", ephemeral=True
                )

            v_code = f"{country.tag.lower()}_{len(existing) + 1}"
            new_var = MilitaryVariant(
                country_id=country.id,
                variant_code=v_code,
                base_unit_code=clean_base,
                custom_name=name_clean,
                tuning=tuning.value,
            )
            session.add(new_var)
            await session.commit()

            base_spec = UNIT_CATALOG[clean_base]
            await interaction.response.send_message(
                f"⭐ **{country.name}** rendszeresített egy új egyedi alakulat-sablont!\n"
                f"• **Név:** `{name_clean}` (kód: `var:{v_code}`)\n"
                f"• **Alap:** {base_spec['name']}\n"
                f"• **Hangolás:** {tuning.name}\n"
                f"*A `/military produce` parancsban már választható.*"
            )

    @app_commands.command(
        name="variant_delete",
        description="?res (0 l?tsz?m?) egyedi alakulat-sablon t?rl?se, hogy ?j sablont hozhass l?tre",
    )
    @app_commands.autocomplete(variant_code=_own_variant_autocomplete)
    @app_commands.describe(variant_code="A t?rlend? egyedi sablon k?dja")
    async def variant_delete(self, interaction: discord.Interaction, variant_code: str):
        clean_code = variant_code[4:] if variant_code.startswith("var:") else variant_code.strip()
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message(" Nincs hozz?d rendelt orsz?g.", ephemeral=True)

            var = await session.scalar(
                select(MilitaryVariant).where(
                    MilitaryVariant.country_id == country.id,
                    MilitaryVariant.variant_code == clean_code,
                )
            )
            if not var:
                return await interaction.response.send_message(" Nem tal?lhat? ilyen egyedi sablon.", ephemeral=True)

            total_units = (var.active_count or 0) + (var.reserve_count or 0) + (var.training_count or 0)
            if total_units > 0:
                return await interaction.response.send_message(
                    f" A **{var.custom_name}** sablonhoz m?g `{total_units}` alakulat tartozik. "
                    "El?bb szereld le ?ket (`/military scrap`)!",
                    ephemeral=True,
                )

            deleted_name = var.custom_name
            await session.delete(var)
            await session.commit()

        await interaction.response.send_message(
            f" A **{deleted_name}** (`{clean_code}`) egyedi alakulat-sablon t?r?lve lett.",
            ephemeral=True,
        )

    # -----------------------------------------------------------------
    # 4. /military doctrine & /military conscription
    # -----------------------------------------------------------------
    @app_commands.command(name="doctrine", description="Katonai doktrína kiválasztása")
    @app_commands.choices(
        doctrine=[
            app_commands.Choice(name="Állóháború és mélységi védelem (+12% védekezés)", value="trench_defense"),
            app_commands.Choice(name="Villámháborús manőverhadviselés (+12% támadás)", value="mobile_warfare"),
            app_commands.Choice(name="Tömeges gyalogsági roham (-15% gyalogsági fenntartás)", value="mass_assault"),
            app_commands.Choice(name="Flottafölény doktrína (+15% tengeri erő)", value="grand_fleet"),
        ]
    )
    async def doctrine(self, interaction: discord.Interaction, doctrine: app_commands.Choice[str]):
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            profile = await get_or_create_profile(session, country.id)
            profile.doctrine = doctrine.value
            await session.commit()

            await interaction.response.send_message(
                f"🎖️ **{country.name}** új hadászati doktrínát fogadott el: **{doctrine.name.split(' (')[0]}**."
            )

    @app_commands.command(
        name="conscription",
        description="Sorozási törvény: a lakosság hány %-a hívható be (5%-ig ingyenes, fölötte lassítja a gazdaságot)",
    )
    @app_commands.describe(torveny="Melyik sorozási törvény legyen érvényben")
    @app_commands.choices(torveny=[
        app_commands.Choice(name=_sorozas_choice_label(pct, nev), value=pct) for pct, nev in SOROZASI_TORVENYEK
    ])
    async def conscription(self, interaction: discord.Interaction, torveny: app_commands.Choice[float]):
        percent = float(torveny.value)
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            profile = await get_or_create_profile(session, country.id)
            if profile.treaty_restricted and percent > 1.5:
                return await interaction.response.send_message(
                    f"📜 **A békeszerződés korlátozza a hadseregedet.** Csak önkéntes hadsereget tarthatsz "
                    f"(1,5%, legfeljebb `{treaty_cap(country):,}` fő). Ezt a `/military rearm` paranccsal "
                    "mondhatod fel, de az nemzetközi válságot okoz.",
                    ephemeral=True,
                )

            fo = lambda v: f"{int(v):,}".replace(",", " ")
            old_rate = float(profile.conscription_rate or 0.025)
            rate = percent / 100.0
            pop = int(country.total_population or 0)
            total_pool = int(pop * rate)
            _, used_mp, _ = await calculate_manpower_stats(session, country, profile)

            if total_pool < used_mp:
                return await interaction.response.send_message(
                    f"❌ Ezt a törvényt most nem vezetheted be: `{fo(used_mp)}` katonád szolgál, "
                    f"az új keret viszont csak `{fo(total_pool)}` fő lenne. Előbb szerelj le egységeket "
                    f"(`/military scrap`), vagy válassz magasabb fokozatot.",
                    ephemeral=True,
                )

            profile.conscription_rate = rate

            existing_mod = await session.scalar(
                select(Modifier).where(
                    Modifier.country_id == country.id,
                    Modifier.name == "Tömeges Sorozás Terhe",
                )
            )
            buntetes = sorozas_buntetes(percent)
            if buntetes > 0:
                penalty = -round(buntetes / 100.0, 4)
                gs = await session.scalar(select(GameState).limit(1))
                rnd = gs.current_round if gs else 1
                if existing_mod:
                    existing_mod.value = penalty
                    existing_mod.is_active = True
                    existing_mod.description = f"Magas ({percent:g}%) sorozás: a munkaerő a hadseregbe kerül"
                else:
                    session.add(
                        Modifier(
                            country_id=country.id,
                            name="Tömeges Sorozás Terhe",
                            modifier_type="GROWTH",
                            value=penalty,
                            description=f"Magas ({percent:g}%) sorozás: a munkaerő a hadseregbe kerül",
                            applied_round=rnd,
                            expires_round=None,
                            is_active=True,
                        )
                    )
            elif existing_mod:
                existing_mod.is_active = False

            await session.commit()

            hatas = ("Nincs gazdasági hátránya. 5%-ig a sorozás ingyenes."
                     if buntetes == 0 else
                     f"A gazdaság **évente {buntetes:.1f}%-kal lassabban nő**, amíg ez a törvény érvényben van "
                     f"(5% fölött minden százalékpont 0,2%-ot vesz el).".replace(f"{buntetes:.1f}", f"{buntetes:.1f}".replace(".", ",")))
            embed = discord.Embed(
                title=f"🎖️ Sorozási törvény: {torveny.name.split(' · ')[0]}",
                description=f"**{country.name}**: {sorozas_nev(old_rate)} → **{sorozas_nev(rate)}**",
                color=discord.Color.dark_red() if buntetes > 0 else discord.Color.dark_green(),
            )
            embed.add_field(
                name="👥 Emberállomány",
                value=(
                    f"• **Behívható:** `{fo(total_pool)}` fő *(a {fo(pop)} lakos {percent:g}%-a)*\n"
                    f"• **Már szolgál:** `{fo(used_mp)}` fő\n"
                    f"• **Még toborozható:** `{fo(total_pool - used_mp)}` fő"
                ).replace(f"{percent:g}%", f"{percent:g}%".replace(".", ",")),
                inline=False,
            )
            embed.add_field(name="📉 Gazdasági hatás", value=hatas, inline=False)
            embed.set_footer(text="A keret csak felső határ: pénzbe a felállított egységek kerülnek, nem a keret.")
            await interaction.response.send_message(embed=embed)

    # -----------------------------------------------------------------
    # 5. /military produce
    # -----------------------------------------------------------------
    @app_commands.command(
        name="produce",
        description="Hadosztály felállítása: hadianyag a raktárból + emberállomány + kiképzési költség",
    )
    @app_commands.autocomplete(unit=unit_autocomplete)
    async def produce(self, interaction: discord.Interaction, unit: str, count: int):
        if count <= 0:
            return await interaction.response.send_message("❌ Csak pozitív darabszámot gyárthatsz!", ephemeral=True)

        await interaction.response.defer()
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.followup.send("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            resolved = await self._resolve_target_unit(session, country.id, unit)
            if not resolved:
                return await interaction.followup.send("❌ Nem található ilyen egység vagy variáns.", ephemeral=True)

            is_var, rec, spec, tuning_cfg = resolved
            display_name = f"⭐ {rec.custom_name}" if is_var else spec["name"]

            profile = await get_or_create_profile(session, country.id)
            if profile.treaty_restricted and spec["banned_by_treaty"]:
                return await interaction.followup.send(
                    f"📜 **Békeszerződéses tilalom!** A **{display_name}** hazai gyártása tiltott.",
                    ephemeral=True,
                )

            if (country.technology_level or 0.0) < spec["min_tech"]:
                return await interaction.followup.send(
                    f"❌ Alacsony technológiai szint! Kell: `{spec['min_tech']}`, jelenlegi: `{country.technology_level:.1f}`.",
                    ephemeral=True,
                )

            res = await get_country_resources(session, country.id)
            if spec["coastal_required"] and res["coastal_provinces"] <= 0:
                return await interaction.followup.send(
                    "❌ Nincs tengerparti kikötőd hadihajók építéséhez!", ephemeral=True
                )

            _, _, free_mp = await calculate_manpower_stats(session, country, profile)
            needed_mp = count * spec["manpower"]
            if free_mp < needed_mp:
                return await interaction.followup.send(
                    f"❌ Nincs elég szabad emberállomány! Kell: `{needed_mp:,}` fő, szabad: `{free_mp:,}` fő.",
                    ephemeral=True,
                )

            from simulation import hadiipar as hi

            tier_cfg = EQUIPMENT_TIERS.get(profile.equipment_tier or "standard", EQUIPMENT_TIERS["standard"])
            szorzo = tier_cfg["cost_mult"] * tuning_cfg["cost_mult"]
            alap_kod = rec.base_unit_code if is_var else rec.unit_code
            igeny = hi.egyseg_igeny(alap_kod, spec, szorzo)
            allapot = await hi.allapot(session, country)
            hianyzik = hi.hiany(allapot, igeny, count)
            if hianyzik:
                sorok_txt = "\n".join(
                    f"• {hi.nev(t)}: kell `{hi.szam(kell)}`, a raktárban `{hi.szam(van)}`" for t, (kell, van) in hianyzik.items()
                )
                return await interaction.followup.send(
                    f"❌ Nincs elég hadianyag ehhez: **{count}× {display_name}**.\n{sorok_txt}\n"
                    "A hadianyagot a hadiipar gyártja körzáráskor. A gyártósorokat az `/attekintes` "
                    "Hadsereg lapján, a 🏭 Hadiipar gombbal állíthatod be.",
                    ephemeral=True,
                )

            infra_disc = min(0.15, (country.infrastructure_level or 1.0) * 0.015)
            total_cost = round(count * hi.kikepzesi_koltseg(spec, szorzo, alap_kod) * (1.0 - infra_disc), 2)
            sym = country.currency_symbol or "$"

            if (country.treasury or 0.0) < total_cost:
                return await interaction.followup.send(
                    f"❌ Nincs elég pénz a kiképzésre! Kell: `{format_currency(total_cost, sym)}`, egyenleg: `{format_currency(country.treasury, sym)}`.",
                    ephemeral=True,
                )

            country.treasury -= total_cost
            hi.levon(allapot, igeny, count)
            rec.training_count = (rec.training_count or 0) + count
            rec.training_rounds_left = max(rec.training_rounds_left or 0, spec["train_rounds"])
            await session.commit()

            await interaction.followup.send(
                f"🪖 **{country.name}** felállít **{count}× {display_name}** alakulatot.\n"
                f"• Hadianyag a raktárból: {hi.igeny_szoveg({k: v * count for k, v in igeny.items()})}\n"
                f"• Emberállomány: `{hi.szam(count * spec['manpower'])}` fő\n"
                f"• Felállítási költség (kiképzés, ellátás): `{format_currency(total_cost, sym)}`, a kiképzés **{rec.training_rounds_left} kör** "
                f"(addig 45%-os erővel harcolnak)."
            )

    # -----------------------------------------------------------------
    # 6. /military deploy, reserve, scrap, transfer
    # -----------------------------------------------------------------
    @app_commands.command(
        name="deploy",
        description="Raktárban lévő tartalék egységek mozgósítása az aktív frontvonalra",
    )
    @app_commands.autocomplete(unit=unit_autocomplete)
    async def deploy(self, interaction: discord.Interaction, unit: str, count: int):
        if count <= 0:
            return await interaction.response.send_message("❌ Pozitív darabszámot adj meg!", ephemeral=True)

        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            resolved = await self._resolve_target_unit(session, country.id, unit)
            if not resolved:
                return await interaction.response.send_message("❌ Érvénytelen egység.", ephemeral=True)
            is_var, rec, spec, _ = resolved
            display_name = f"⭐ {rec.custom_name}" if is_var else spec["name"]

            if (rec.reserve_count or 0) < count:
                return await interaction.response.send_message(
                    f"❌ Nincs ennyi tartalék a raktárban (elérhető: `{rec.reserve_count or 0}`).", ephemeral=True
                )

            rec.reserve_count -= count
            rec.active_count = (rec.active_count or 0) + count
            await session.commit()

            await interaction.response.send_message(
                f"🚨 **{country.name}** mozgósított **{count}x {display_name}** egységet a raktárból az aktív frontvonalra!"
            )

    @app_commands.command(
        name="reserve",
        description="Aktív egységek raktárba helyezése (75%-kal alacsonyabb fenntartás)",
    )
    @app_commands.autocomplete(unit=unit_autocomplete)
    async def reserve(self, interaction: discord.Interaction, unit: str, count: int):
        if count <= 0:
            return await interaction.response.send_message("❌ Pozitív darabszámot adj meg!", ephemeral=True)

        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            resolved = await self._resolve_target_unit(session, country.id, unit)
            if not resolved:
                return await interaction.response.send_message("❌ Érvénytelen egység.", ephemeral=True)
            is_var, rec, spec, _ = resolved
            display_name = f"⭐ {rec.custom_name}" if is_var else spec["name"]

            if (rec.active_count or 0) < count:
                return await interaction.response.send_message(
                    f"❌ Nincs ennyi aktív egységed (elérhető: `{rec.active_count or 0}`).", ephemeral=True
                )

            rec.active_count -= count
            rec.reserve_count = (rec.reserve_count or 0) + count
            await session.commit()

            await interaction.response.send_message(
                f"📦 **{country.name}** tartalékba helyezett **{count}x {display_name}** egységet."
            )

    @app_commands.command(name="scrap", description="Egységek eladása (25% visszatérítés) vagy leszerelése")
    @app_commands.autocomplete(unit=unit_autocomplete)
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Eladás (25% visszatérítés)", value="sell"),
            app_commands.Choice(name="Leszerelés (a hadianyag fele vissza a raktárba)", value="disband"),
        ],
    )
    async def scrap(
        self,
        interaction: discord.Interaction,
        unit: str,
        count: int,
        action: app_commands.Choice[str],
    ):
        if count <= 0:
            return await interaction.response.send_message("❌ Pozitív darabszámot adj meg!", ephemeral=True)

        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            resolved = await self._resolve_target_unit(session, country.id, unit)
            if not resolved:
                return await interaction.response.send_message("❌ Érvénytelen egység.", ephemeral=True)
            is_var, rec, spec, tuning_cfg = resolved
            display_name = f"⭐ {rec.custom_name}" if is_var else spec["name"]

            total_avail = (rec.reserve_count or 0) + (rec.active_count or 0)
            if total_avail < count:
                return await interaction.response.send_message(
                    f"❌ Nincs ennyi egységed (raktár + aktív összesen: `{total_avail}`).", ephemeral=True
                )

            rem = count
            from_res = min(rec.reserve_count or 0, rem)
            rec.reserve_count -= from_res
            rem -= from_res
            if rem > 0:
                rec.active_count -= rem

            refund = 0.0
            if action.value == "sell":
                profile = await get_or_create_profile(session, country.id)
                tier_cfg = EQUIPMENT_TIERS.get(
                    profile.equipment_tier or "standard", EQUIPMENT_TIERS["standard"]
                )
                refund = round(
                    count
                    * spec["prod_cost"]
                    * tier_cfg["cost_mult"]
                    * tuning_cfg["cost_mult"]
                    * 0.25,
                    2,
                )
                country.treasury = (country.treasury or 0.0) + refund

            vissza_txt = ""
            if action.value == "disband":
                from simulation import hadiipar as hi
                profile = await get_or_create_profile(session, country.id)
                tier_cfg = EQUIPMENT_TIERS.get(profile.equipment_tier or "standard", EQUIPMENT_TIERS["standard"])
                alap_kod = rec.base_unit_code if is_var else rec.unit_code
                igeny = hi.egyseg_igeny(alap_kod, spec, tier_cfg["cost_mult"] * tuning_cfg["cost_mult"])
                allapot = await hi.allapot(session, country)
                hi.hozzaad(allapot, igeny, count * hi.LESZERELES_VISSZA)
                vissza_txt = " A hadianyag fele visszakerült a raktárba: " + hi.igeny_szoveg(
                    {k: int(v * count * hi.LESZERELES_VISSZA) for k, v in igeny.items()}) + "."

            await session.commit()
            sym = country.currency_symbol or "$"
            msg = f"♻️ **{country.name}** leszerelt **{count}x {display_name}** egységet."
            if refund > 0:
                msg += f" Visszatérítés: `{format_currency(refund, sym)}`."
            msg += vissza_txt
            await interaction.response.send_message(msg)

    @app_commands.command(
        name="transfer",
        description="Fegyverszállítmány átadása másik országnak (10% szállítási díjjal)",
    )
    @app_commands.autocomplete(target_tag=_military_country_ac, unit=unit_autocomplete)
    async def transfer(
        self,
        interaction: discord.Interaction,
        target_tag: str,
        unit: str,
        count: int,
    ):
        if count <= 0:
            return await interaction.response.send_message("❌ Pozitív darabszámot adj meg!", ephemeral=True)

        clean_code = unit[4:] if unit.startswith("var:") else unit
        async with get_session() as session:
            sender = await self._get_player_country(session, interaction.user.id)
            if not sender:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            target = await session.scalar(
                select(Country).where(Country.tag == target_tag.upper())
            )
            if not target:
                return await interaction.response.send_message(
                    f"❌ Nem található `{target_tag.upper()}` kódú ország.", ephemeral=True
                )
            if target.id == sender.id:
                return await interaction.response.send_message("❌ Saját magadnak nem adhatsz át eszközt!", ephemeral=True)

            resolved = await self._resolve_target_unit(session, sender.id, unit)
            if not resolved:
                return await interaction.response.send_message("❌ Érvénytelen egység.", ephemeral=True)
            is_var, s_rec, spec, tuning_cfg = resolved
            base_code = s_rec.base_unit_code if is_var else clean_code
            display_name = f"⭐ {s_rec.custom_name}" if is_var else spec["name"]

            total_avail = (s_rec.reserve_count or 0) + (s_rec.active_count or 0)
            if total_avail < count:
                return await interaction.response.send_message(
                    f"❌ Nincs elég átadható egységed (elérhető: `{total_avail}`).", ephemeral=True
                )

            sender_profile = await get_or_create_profile(session, sender.id)
            tier_cfg = EQUIPMENT_TIERS.get(
                sender_profile.equipment_tier or "standard", EQUIPMENT_TIERS["standard"]
            )
            from simulation.nepszovetseg import kereskedelem_tiltva
            if await kereskedelem_tiltva(session, sender.id, target.id):
                return await interaction.response.send_message(FEGYVER_EMBARGO, ephemeral=True)

            shipping_fee = _szallitasi_dij(count, spec, tier_cfg, tuning_cfg)
            sym = sender.currency_symbol or "$"
            if (sender.treasury or 0.0) < shipping_fee:
                return await interaction.response.send_message(
                    f"❌ Nincs fedezet a 10%-os szállítási díjra (`{format_currency(shipping_fee, sym)}`)!", ephemeral=True
                )

            sender.treasury -= shipping_fee
            await _egyseg_atad(session, s_rec, base_code, target.id, count)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            session.add(
                RoundLog(
                    round_number=rnd,
                    country_id=sender.id,
                    event_type="ARMS_TRANSFER",
                    description=f"{sender.tag} → {target.tag}: {count}x {display_name}",
                )
            )
            await session.commit()

            await interaction.response.send_message(
                f"🚢 **{sender.name}** fegyverszállítmányt küldött (**{count}x {display_name}**) **{target.name}** raktárába "
                f"(szállítási díj: `{format_currency(shipping_fee, sym)}`)."
            )

    @app_commands.command(name="sell", description="Fegyver, löveg, harcjármű, repülő vagy hajótest eladása másik országnak a raktárból")
    @app_commands.autocomplete(target_tag=_military_country_ac)
    @app_commands.choices(fegyver=[
        app_commands.Choice(name="🔫 Gyalogsági fegyver (puska, géppuska)", value="gyalogsagi"),
        app_commands.Choice(name="💣 Löveg", value="tuzerseg"),
        app_commands.Choice(name="🛡️ Harcjármű", value="pancelos"),
        app_commands.Choice(name="✈️ Repülőgép", value="repulo"),
        app_commands.Choice(name="⚓ Hajótest (tonna)", value="hajo")])
    @app_commands.describe(target_tag="A vevő ország", fegyver="Mit adsz el a hadianyag-raktáradból", count="Hány darabot (hajótestnél tonnát)",
                           ar="A teljes vételár, pl. 55 millió (0 = ajándék)")
    async def sell(self, interaction: discord.Interaction, target_tag: str, fegyver: app_commands.Choice[str], count: int, ar: str):
        from simulation import hadiipar as hi
        from simulation.nepszovetseg import kereskedelem_tiltva
        from utils.dashboard_actions import osszeg

        async def nem(szoveg: str):
            await interaction.response.send_message(szoveg, ephemeral=True)

        kod = fegyver.value
        vetelar = osszeg(ar)
        if not 0 < count <= 100_000_000:
            return await nem("❌ Pozitív darabszámot adj meg!")
        if vetelar is None or not 0 <= vetelar <= 1e13:
            return await nem("❌ Nem értem az árat. Így írd: `55 millió` vagy `55000000`.")
        vetelar = int(vetelar)

        async with get_session() as session:
            elado = await self._get_player_country(session, interaction.user.id)
            if not elado:
                return await nem("❌ Nincs hozzád rendelt ország.")
            vevo = await session.scalar(select(Country).where(Country.tag == target_tag.upper().strip()))
            if not vevo or vevo.id == elado.id or vevo.status == "dissolved":
                return await nem("❌ Érvénytelen vevő ország.")
            if await kereskedelem_tiltva(session, elado.id, vevo.id):
                return await nem(FEGYVER_EMBARGO)
            van = int(hi.keszlet(await hi.allapot(session, elado))[kod])
            if van < count:
                return await nem(f"❌ A raktáradban csak {hi.igeny_szoveg({kod: van})} van. Gyártani a Hadiipar gombbal lehet.")
            sym = elado.currency_symbol or "$"
            ertek = hi.hadianyag_ertek({kod: count})
            dij = round(ertek * SZALLITASI_DIJ, 2)
            if (elado.treasury or 0.0) + vetelar < dij:
                return await nem(f"❌ A vételárral együtt sincs fedezeted a szállítási díjra (`{format_currency(dij, sym)}`).")
            cimzett = f"<@{vevo.discord_user_id}>" if vevo.discord_user_id else f"**{vevo.name}** (nincs játékosa, egy másik GM dönthet)"
            embed = discord.Embed(
                title="🚢 Fegyvereladási ajánlat", color=discord.Color.blue(),
                description=(f"**{elado.name}** eladna **{vevo.name}** részére:\n\n"
                             f"• **Szállítmány:** {hi.igeny_szoveg({kod: count})}\n"
                             + (f"• **Vételár:** `{format_currency(vetelar, sym)}` (az előállítási ár {vetelar / ertek * 100:.0f}%-a)\n"
                                if vetelar else "• **Vételár:** ajándék\n")
                             + f"• **Előállítási ára:** `{format_currency(ertek, sym)}`\n"
                             f"• **Szállítás:** `{format_currency(dij, sym)}`, az eladó fizeti"))
            embed.set_footer(text=f"{FEGYVER_AJANLAT_ORA} óráig érvényes. Az eladó a Visszautasítás gombbal visszavonhatja.")
            view = discord.ui.View(timeout=None)
            for valasz in ("i", "n"):
                view.add_item(FegyverAjanlatGomb(elado.id, vevo.id, count, vetelar, kod, valasz))
            await session.commit()
        await interaction.response.send_message(content=f"{cimzett}, fegyvereladási ajánlatot kaptál.", embed=embed, view=view,
                                                allowed_mentions=discord.AllowedMentions(users=True))

    @app_commands.command(
        name="warplan",
        description="Titkos haditerv kidolgozása egy célország ellen (+5% azonnal, +5%/kör, max +20% támadó bónusz)",
    )
    @app_commands.autocomplete(target_tag=_military_country_ac)
    @app_commands.describe(
        target_tag="A célország kódja (pl. ROM, CZE)",
        codename="A hadművelet fedőneve (pl. Fall Weiss) — írd be: 'torles' a meglévő terv törléséhez",
    )
    async def warplan(self, interaction: discord.Interaction, target_tag: str, codename: str):
        code_clean = codename.strip()[:50]
        if len(code_clean) < 3:
            return await interaction.response.send_message(
                "❌ Adj meg legalább 3 karakter hosszú fedőnevet!", ephemeral=True
            )

        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            target = await session.scalar(
                select(Country).where(Country.tag == target_tag.upper().strip())
            )
            if not target or target.id == country.id:
                return await interaction.response.send_message("❌ Érvénytelen célország.", ephemeral=True)

            existing = await session.scalar(
                select(WarPlan).where(
                    WarPlan.planner_id == country.id,
                    WarPlan.target_id == target.id,
                )
            )

            if code_clean.lower() in ("torles", "törlés", "cancel"):
                if not existing:
                    return await interaction.response.send_message(
                        f"ℹ️ Nincs aktív haditerved **{target.name} ({target.tag})** ellen.", ephemeral=True
                    )
                old_name = existing.codename
                await session.delete(existing)
                await session.commit()
                return await interaction.response.send_message(
                    f"🗑️ A **{old_name}** ({target.tag} elleni) haditerv törölve lett.", ephemeral=True
                )

            if existing:
                existing.codename = code_clean
                await session.commit()
                return await interaction.response.send_message(
                    f"🗺️ **{country.name}** vezérkara frissítette a **{target.name} ({target.tag})** elleni haditervet:\n"
                    f"• **Fedőnév:** `{existing.codename}` | **Felkészültség:** `+{existing.preparation * 100:.0f}% / +20%`",
                    ephemeral=True,
                )

            all_plans = (
                await session.scalars(select(WarPlan).where(WarPlan.planner_id == country.id))
            ).all()
            if len(all_plans) >= 5:
                return await interaction.response.send_message(
                    "❌ Egyszerre legfeljebb 5 aktív haditervet tarthatsz fenn! Törölj egy régit (`codename: torles`).",
                    ephemeral=True,
                )

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            new_plan = WarPlan(
                planner_id=country.id,
                target_id=target.id,
                codename=code_clean,
                preparation=0.05,
                created_round=rnd,
            )
            session.add(new_plan)
            await session.commit()

            await interaction.response.send_message(
                f"🗺️ **Titkos haditerv rögzítve** ({country.name} → {target.name})\n"
                f"• **Fedőnév:** `{code_clean}`\n"
                f"• **Kezdő felkészültség:** `+5%` támadó bónusz (minden körzáráskor `+5%`-kal nő, legfeljebb `+20%`-ig).",
                ephemeral=True,
            )

    # -----------------------------------------------------------------
    # 7. /military fortify & /military rearm
    # -----------------------------------------------------------------
    @app_commands.command(name="fortify", description="Határvédelmi erődrendszer kiépítése (max. 10. szint)")
    async def fortify(self, interaction: discord.Interaction):
        await interaction.response.defer()
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.followup.send("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            profile = await get_or_create_profile(session, country.id)
            if profile.fortification_level >= 10:
                return await interaction.followup.send(
                    "🏰 Az erődrendszer már elérte a maximális 10. szintet!", ephemeral=True
                )

            base_fort_cost = max(50_000_000.0, (country.gdp or 0.0) * 0.015)
            cost = round(base_fort_cost * (profile.fortification_level + 1), 2)
            upkeep_step = round(_fort_upkeep_per_level(country), 2)
            sym = country.currency_symbol or "$"

            if (country.treasury or 0.0) < cost:
                return await interaction.followup.send(
                    f"❌ A következő erődszint ({profile.fortification_level + 1}/10) költsége `{format_currency(cost, sym)}`.",
                    ephemeral=True,
                )

            country.treasury -= cost
            profile.fortification_level += 1
            await session.commit()

            await interaction.followup.send(
                f"🏰 **{country.name}** kiépítette a határvédelmi erődrendszer **{profile.fortification_level}. szintjét** "
                f"(költség: `{format_currency(cost, sym)}`, fenntartás: `+{format_currency(upkeep_step, sym)}/kör`)."
            )

    @app_commands.command(name="rearm", description="Békeszerződéses fegyverkorlátozás nyílt felmondása (újrafegyverkezés)")
    async def rearm(self, interaction: discord.Interaction):
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            profile = await get_or_create_profile(session, country.id)
            if not profile.treaty_restricted:
                return await interaction.response.send_message(
                    "ℹ️ Országodra jelenleg nem vonatkozik békeszerződéses fegyverkorlátozás.", ephemeral=True
                )

            profile.treaty_restricted = False
            if (profile.conscription_rate or 0.0) < 0.025:
                profile.conscription_rate = 0.025
            country.stability = clamp((nz(country.stability, 0.5)) + 0.05, 0.0, 1.0)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            session.add(
                Modifier(
                    country_id=country.id,
                    name="Újrafegyverkezési konjunktúra",
                    modifier_type="GROWTH",
                    value=0.015,
                    description="A hadiipar felfuttatása miatti ipari élénkülés",
                    applied_round=rnd,
                    expires_round=rnd + 3,
                    is_active=True,
                )
            )
            session.add(
                RoundLog(
                    round_number=rnd,
                    country_id=country.id,
                    event_type="REARMAMENT",
                    description=f"{country.name} ({country.tag}) felmondta a békeszerződés katonai korlátozásait!",
                )
            )
            await session.commit()

            await interaction.response.send_message(
                f"📯 Nemzetközi válság: **{country.name} ({country.tag})** egyoldalúan felmondta a békeszerződés "
                f"katonai korlátozásait, és meghirdette az **általános újrafegyverkezést**!"
            )

    # -----------------------------------------------------------------
    # 8. /military leaderboard
    # -----------------------------------------------------------------
    @app_commands.command(name="leaderboard", description="A nagyhatalmak katonai és haditengerészeti erősorrendje")
    async def leaderboard(self, interaction: discord.Interaction):
        await interaction.response.defer()
        async with get_session() as session:
            countries = (await session.scalars(select(Country))).all()
            land_rank = []
            naval_rank = []

            for c in countries:
                summary = await calculate_military_summary(session, c)
                if summary["effective_power"] > 0:
                    est = summary["effective_power"] * random.uniform(0.90, 1.10)
                    land_rank.append((est, c))
                if summary["naval_power"] > 0:
                    est_nav = summary["naval_power"] * random.uniform(0.90, 1.10)
                    naval_rank.append((est_nav, c))

            land_rank.sort(key=lambda x: x[0], reverse=True)
            naval_rank.sort(key=lambda x: x[0], reverse=True)

            embed = discord.Embed(
                title="🌍 Globális katonai erőviszonyok (1921–1949)",
                description="*Katonai attasék összesített becslése (±10% eltéréssel)*",
                color=discord.Color.dark_gold(),
            )

            top_lines = [
                f"`#{i}` **{c.name} ({c.tag})** — `{pwr:,.0f}` összharcérték"
                for i, (pwr, c) in enumerate(land_rank[:10], start=1)
            ]
            embed.add_field(
                name="🏆 Top 10 nagyhatalom (összhaderő)",
                value="\n".join(top_lines) if top_lines else "*Még egyik ország sem állított fel haderőt.*",
                inline=False,
            )

            nav_lines = [
                f"⚓ `#{i}` **{c.name} ({c.tag})** — `{pwr:,.0f}` flottapont"
                for i, (pwr, c) in enumerate(naval_rank[:5], start=1)
            ]
            embed.add_field(
                name="🚢 Vezető haditengerészetek",
                value="\n".join(nav_lines) if nav_lines else "*Nincs jelentős hadiflotta.*",
                inline=False,
            )

            await interaction.followup.send(embed=embed)

    # -----------------------------------------------------------------
    # 9. GM PARANCSOK
    # -----------------------------------------------------------------
    @app_commands.command(
        name="reload_catalog",
        description="[GM] A data/unit_catalog.json eszközkatalógus újratöltése újraindítás nélkül",
    )
    async def reload_catalog(self, interaction: discord.Interaction):
        if not _is_gm(interaction):
            return await interaction.response.send_message(
                "❌ Ehhez GM vagy admin jogosultság szükséges.", ephemeral=True
            )

        updated = load_unit_catalog()
        UNIT_CATALOG.clear()
        UNIT_CATALOG.update(updated)
        await interaction.response.send_message(
            f"✅ Eszközkatalógus újratöltve (`{len(UNIT_CATALOG)}` egység aktív a `{CATALOG_JSON_PATH}` fájlból).",
            ephemeral=True,
        )

    @app_commands.command(
        name="set_treaty_limit",
        description="[GM] Békeszerződéses fegyverkorlátozás be- vagy kikapcsolása",
    )
    @app_commands.autocomplete(country_tag=_military_country_ac)
    async def set_treaty_limit(self, interaction: discord.Interaction, country_tag: str, restricted: bool):
        if not _is_gm(interaction):
            return await interaction.response.send_message(
                "❌ Ehhez GM vagy admin jogosultság szükséges.", ephemeral=True
            )

        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.tag == country_tag.upper()))
            if not country:
                return await interaction.response.send_message("❌ Nincs ilyen ország.", ephemeral=True)

            profile = await get_or_create_profile(session, country.id)
            profile.treaty_restricted = restricted
            if restricted and profile.conscription_rate > 0.015:
                profile.conscription_rate = 0.015
            elif not restricted and profile.conscription_rate <= 0.015:
                profile.conscription_rate = 0.025
            await session.commit()

            state_txt = (f"bevezetve (max 1.5% / {treaty_cap(country):,} fő, nehézfegyverzet tiltva)"
                         if restricted else "feloldva")
            await interaction.response.send_message(
                f"📜 **{country.name}** békeszerződéses fegyverkorlátozása **{state_txt}**."
            )

    @app_commands.command(
        name="battle_sim",
        description="[GM] Részletes csatakalkulátor (terep, AT/páncél, AA/légierő, doktrína, erődök)",
    )
    @app_commands.autocomplete(attacker_tag=_military_country_ac, defender_tag=_military_country_ac)
    @app_commands.choices(
        terrain=[
            app_commands.Choice(name="Síkság (1.0x védő)", value="plains"),
            app_commands.Choice(name="Erdő / dombvidék (1.2x védő)", value="hills"),
            app_commands.Choice(name="Városi harc (1.35x védő)", value="urban"),
            app_commands.Choice(name="Hegység / folyóátkelés (1.5x védő)", value="mountain"),
            app_commands.Choice(name="Partraszállás (1.4x védő)", value="amphibious"),
        ]
    )
    async def battle_sim(
        self,
        interaction: discord.Interaction,
        attacker_tag: str,
        defender_tag: str,
        terrain: Optional[app_commands.Choice[str]] = None,
    ):
        if not _is_gm(interaction):
            return await interaction.response.send_message(
                "❌ Ehhez GM vagy admin jogosultság szükséges.", ephemeral=True
            )

        t_key = terrain.value if terrain else "plains"
        terrain_mult = {"plains": 1.0, "hills": 1.2, "urban": 1.35, "mountain": 1.5, "amphibious": 1.4}.get(t_key, 1.0)

        async with get_session() as session:
            att = await session.scalar(select(Country).where(Country.tag == attacker_tag.upper()))
            defn = await session.scalar(select(Country).where(Country.tag == defender_tag.upper()))
            if not att or not defn:
                return await interaction.response.send_message("❌ Hibás támadó vagy védő országkód.", ephemeral=True)

            att_sum = await calculate_military_summary(session, att)
            def_sum = await calculate_military_summary(session, defn)
            att_prof: MilitaryProfile = att_sum["profile"]
            def_prof: MilitaryProfile = def_sum["profile"]

            def _terrain_unit_bonus(summary_dict: Dict[str, Any]) -> float:
                total_units = max(1, summary_dict["active_total"] + summary_dict["training_total"])
                weighted_bonus = 0.0
                for u in summary_dict["units"]:
                    spec = UNIT_CATALOG.get(u.unit_code)
                    if spec:
                        cnt = (u.active_count or 0) + (u.training_count or 0) * 0.45
                        weighted_bonus += cnt * spec.get("terrain_bonus", {}).get(t_key, 0.0)
                for v in summary_dict["variants"]:
                    spec = UNIT_CATALOG.get(v.base_unit_code)
                    if spec:
                        cnt = (v.active_count or 0) + (v.training_count or 0) * 0.45
                        weighted_bonus += cnt * spec.get("terrain_bonus", {}).get(t_key, 0.0)
                return clamp(1.0 + (weighted_bonus / total_units), 0.70, 1.40)

            att_terrain_fit = _terrain_unit_bonus(att_sum)
            def_terrain_fit = _terrain_unit_bonus(def_sum)

            aa_suppression = clamp(1.0 - (def_sum["anti_air"] / max(1.0, att_sum["air_power"] * 2.5)), 0.75, 1.0)
            att_air_eff = att_sum["air_power"] * aa_suppression
            recon_edge = 1.05 if att_sum["recon"] > def_sum["recon"] * 1.25 else 1.0

            att_doc_mult = 1.12 if att_prof.doctrine == "mobile_warfare" else 1.0
            def_doc_mult = 1.12 if def_prof.doctrine == "trench_defense" else 1.0
            fort_mult = 1.0 + ((def_prof.fortification_level or 0) * 0.05)
            if def_prof.support_focus == "fortress_guard":
                fort_mult += 0.10

            att_base = att_sum["land_power"] + att_air_eff + att_sum["naval_power"] * 0.5
            def_base = def_sum["land_power"] + def_sum["air_power"] + def_sum["naval_power"] * 0.5

            att_pwr = max(1.0, att_base * att_doc_mult * att_terrain_fit * recon_edge)
            def_pwr = max(1.0, def_base * terrain_mult * def_doc_mult * fort_mult * def_terrain_fit)
            ratio = att_pwr / def_pwr

            if ratio >= 1.35:
                verdict = f"🏆 Döntő **{att.name}** áttörés"
                att_loss = round(random.uniform(5, 11), 1)
                def_loss = round(random.uniform(22, 38), 1)
            elif ratio >= 1.05:
                verdict = f"⚔️ Szoros **{att.name}** térnyerés"
                att_loss = round(random.uniform(13, 21), 1)
                def_loss = round(random.uniform(16, 26), 1)
            elif ratio >= 0.80:
                verdict = "⚖️ Állóháború / elakadt offenzíva"
                att_loss = round(random.uniform(16, 25), 1)
                def_loss = round(random.uniform(13, 21), 1)
            else:
                verdict = f"🛡️ **{defn.name}** visszaverte a támadást"
                att_loss = round(random.uniform(26, 44), 1)
                def_loss = round(random.uniform(5, 12), 1)

            embed = discord.Embed(
                title=f"🎲 GM részletes csatakalkulátor: {att.tag} vs {defn.tag}",
                description=verdict,
                color=discord.Color.purple(),
            )
            embed.add_field(
                name=f"⚔️ Támadó: {att.name}",
                value=(
                    f"• Harcérték: `{att_pwr:,.1f}` (Terep-illeszkedés: `{att_terrain_fit:.2f}x`)\n"
                    f"• Felszereltség / Fókusz: `{att_prof.equipment_tier}` / `{att_prof.support_focus}`\n"
                    f"• Légi hatékonyság (védő AA után): `{aa_suppression * 100:.0f}%`\n"
                    f"• Javasolt veszteség: `-{att_loss}%`"
                ),
                inline=True,
            )
            embed.add_field(
                name=f"🛡️ Védő: {defn.name}",
                value=(
                    f"• Harcérték: `{def_pwr:,.1f}` (Terep: `{terrain_mult}x`, Illeszkedés: `{def_terrain_fit:.2f}x`)\n"
                    f"• Erődszint: `{def_prof.fortification_level}/10` | Doktrína: `{def_prof.doctrine}`\n"
                    f"• Légvédelmi mutató (AA): `{def_sum['anti_air']:,.0f}`\n"
                    f"• Javasolt veszteség: `-{def_loss}%`"
                ),
                inline=True,
            )

            await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="apply_casualties", description="[GM] Háborús felszerelés- és emberveszteség levonása")
    @app_commands.autocomplete(country_tag=_military_country_ac)
    async def apply_casualties(
        self,
        interaction: discord.Interaction,
        country_tag: str,
        equipment_loss_percent: float,
        civilian_casualties: int = 0,
    ):
        if not _is_gm(interaction):
            return await interaction.response.send_message(
                "❌ Ehhez GM vagy admin jogosultság szükséges.", ephemeral=True
            )

        if not (0.0 <= equipment_loss_percent <= 100.0) or civilian_casualties < 0:
            return await interaction.response.send_message("❌ Érvénytelen veszteségértékek.", ephemeral=True)

        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.tag == country_tag.upper()))
            if not country:
                return await interaction.response.send_message("❌ Nincs ilyen ország.", ephemeral=True)

            units = (
                await session.scalars(select(MilitaryUnit).where(MilitaryUnit.country_id == country.id))
            ).all()
            variants = (
                await session.scalars(select(MilitaryVariant).where(MilitaryVariant.country_id == country.id))
            ).all()

            loss_factor = equipment_loss_percent / 100.0
            lost_units_total = 0
            for rec in list(units) + list(variants):
                if (rec.active_count or 0) > 0:
                    lost = math.ceil(rec.active_count * loss_factor)
                    rec.active_count = max(0, rec.active_count - lost)
                    lost_units_total += lost

            if civilian_casualties > 0:
                country.total_population = max(0, (country.total_population or 0) - civilian_casualties)
                country.stability = clamp((nz(country.stability, 0.5)) - 0.03, 0.0, 1.0)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            session.add(
                RoundLog(
                    round_number=rnd,
                    country_id=country.id,
                    event_type="WAR_CASUALTIES",
                    description=f"Háborús veszteség: {lost_units_total} alakulat megsemmisült, {civilian_casualties:,} polgári áldozat.",
                )
            )
            await session.commit()

            await interaction.response.send_message(
                f"💥 **{country.name}** háborús veszteségei rögzítve: `{lost_units_total}` aktív alakulat megsemmisült, "
                f"`{civilian_casualties:,}` polgári áldozat."
            )

    @app_commands.command(
        name="init_armies",
        description="[GM] Induló hadseregek automatikus kiosztása az országoknak (lakosság/GDP/nyersanyag alapján)",
    )
    @app_commands.describe(
        preview="Ha igaz, csak előnézetet mutat és nem ír az adatbázisba",
        overwrite="Ha igaz, nullázza és újragenerálja a már meglévő seregeket is",
    )
    async def init_armies(
        self,
        interaction: discord.Interaction,
        preview: bool = True,
        overwrite: bool = False,
    ):
        if not _is_gm(interaction):
            return await interaction.response.send_message(
                "❌ Ehhez GM vagy admin jogosultság szükséges.", ephemeral=True
            )

        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            lines = await generate_starting_armies(
                session, overwrite=overwrite, dry_run=preview
            )
            if not preview:
                await session.commit()

        mode_title = "🔍 Induló haderő előnézet (nem mentve)" if preview else "⚔️ Induló hadseregek kiosztva"
        text_body = "\n".join(lines) if lines else "*Nincs ország az adatbázisban.*"
        if len(text_body) > 3900:
            text_body = text_body[:3900] + "\n..."

        embed = discord.Embed(
            title=mode_title,
            description=text_body,
            color=discord.Color.gold() if preview else discord.Color.green(),
        )
        if preview:
            embed.set_footer(text="Élesítéshez futtasd: /military init_armies preview:False")
        await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(MilitaryCog(bot))

"""Hadiipar és hadianyag.

A hadosztályok felszerelését (hadianyagot) a hadiipar gyártja, a hadosztály felállításához
ebből a készletből kell venni, emberállománnyal és kiképzési költséggel együtt.

Szabályok:
- A hadiipar körönkénti gyártási kerete = a hadiipar szektor termelése × hatékonysága × KERET_SZORZO,
  osztva a kutatási gyártási szorzóval (a szerszámgép- és futószalag-technológiák növelik a keretet).
- A keretet a játékos százalékosan osztja el öt gyártósor között. A sorok körzáráskor gyártanak.
- Minden hadianyag-típus egy fő nyersanyagot kér. A körönkénti nyersanyag plafon, nem fogy el
  véglegesen, de egy körön belül nem lehet túllépni: ha a sorok többet kérnének, arányosan
  kevesebbet gyártanak.
- A gyártás pénzbe kerül (a hadianyag ára), körzáráskor a kincstárból. Ha nincs elég pénz,
  arányosan kevesebb készül; a kincstár nem megy mínuszba miatta.
- A kész hadianyag a raktárba kerül, és körről körre megmarad.
"""
from __future__ import annotations

import json
import math
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Country, HadiiparAllapot

KERET_SZORZO = 0.10          # a hadiipar termelésének ennyi része a körönkénti gyártási keret
HADIANYAG_ARANY = 0.70       # a régi egységár ennyi része hadianyag, a többi kiképzési költség
NYERSANYAG_PER_M = 0.5       # 1 millió értékű hadianyaghoz ennyi egység fő nyersanyag kell
LESZERELES_VISSZA = 0.5      # leszereléskor a hadianyag ennyi része visszakerül a raktárba

# kod -> (név, ikon, ár egy darabra/tonnára, fő nyersanyag, mértékegység a szövegekben)
TIPUSOK: Dict[str, tuple] = {
    "gyalogsagi": ("Gyalogsági fegyver", "🔫", 300.0, "steel", "puska és géppuska"),
    "tuzerseg": ("Löveg", "💣", 100_000.0, "steel", "löveg"),
    "pancelos": ("Harcjármű", "🛡️", 120_000.0, "steel", "harcjármű"),
    "repulo": ("Repülőgép", "✈️", 1_000_000.0, "aluminium", "repülőgép"),
    "hajo": ("Hajótest", "⚓", 6_500.0, "steel", "tonna hajótest"),
}
SORREND = list(TIPUSOK)
NYERSANYAG_NEV = {"steel": "acél", "aluminium": "alumínium"}
# a nyersanyagigényt ennyi darabra írjuk ki (a puskánál ezer darabra, a hajónál ezer tonnára)
KIIRAS_EGYSEG = {"gyalogsagi": 1000, "tuzerseg": 1, "pancelos": 1, "repulo": 1, "hajo": 1000}

# Egy alakulat felszerelése korabeli (1920-as évekbeli) létszámtáblák alapján.
# Ami az alakulat árából ezen felül marad, az a felállítási költség (kiképzés, lovak, ellátás).
FELSZERELES: Dict[str, Dict[str, int]] = {
    "militia": {"gyalogsagi": 8_000, "tuzerseg": 4},
    "infantry": {"gyalogsagi": 11_000, "tuzerseg": 24},
    "mountaineers": {"gyalogsagi": 7_500, "tuzerseg": 24},
    "marines": {"gyalogsagi": 7_500, "tuzerseg": 12},
    "cavalry": {"gyalogsagi": 5_500, "tuzerseg": 12},
    "motorized": {"gyalogsagi": 7_500, "tuzerseg": 24, "pancelos": 100},
    "armored_car": {"gyalogsagi": 800, "pancelos": 80},
    "light_armor": {"gyalogsagi": 1_500, "pancelos": 150},
    "medium_armor": {"gyalogsagi": 1_800, "pancelos": 140},
    "heavy_armor": {"gyalogsagi": 2_000, "pancelos": 110},
    "field_artillery": {"gyalogsagi": 1_000, "tuzerseg": 48},
    "heavy_artillery": {"gyalogsagi": 1_200, "tuzerseg": 36},
    "anti_tank": {"gyalogsagi": 800, "tuzerseg": 48},
    "anti_air": {"gyalogsagi": 800, "tuzerseg": 36},
    "engineers": {"gyalogsagi": 2_500, "tuzerseg": 6, "pancelos": 30},
    "recon_air": {"repulo": 18},
    "fighter": {"repulo": 36},
    "cas": {"repulo": 36},
    "bomber": {"repulo": 30},
    "coastal_patrol": {"hajo": 600},
    "destroyer": {"hajo": 1_500},
    "submarine": {"hajo": 1_000},
    "cruiser": {"hajo": 10_000},
    "battleship": {"hajo": 32_000},
    "carrier": {"hajo": 25_000},
}
MIN_FELALLITAS = 0.10   # a felállítási költség legalább az alakulat árának ennyi része

# a régi (absztrakt) egységekből az újakba: régi darabár / új darabár
_ATVALTAS = {"gyalogsagi": 500_000.0 / 300.0, "tuzerseg": 1_500_000.0 / 100_000.0,
             "pancelos": 3_000_000.0 / 120_000.0, "repulo": 4_000_000.0 / 1_000_000.0,
             "hajo": 5_000_000.0 / 6_500.0}
VERZIO = 2

# induló készlet aránya (a keret egyszeresének értékében)
INDULO_ARANY = {"gyalogsagi": 0.45, "tuzerseg": 0.20, "pancelos": 0.15, "repulo": 0.15, "hajo": 0.05}


def nev(tipus: str) -> str:
    return f"{TIPUSOK[tipus][1]} {TIPUSOK[tipus][0]}"


def nyersanyag_per_db(tipus: str) -> float:
    return TIPUSOK[tipus][2] / 1_000_000.0 * NYERSANYAG_PER_M


def szam(n: float) -> str:
    """Egész szám ezres tagolással (10 500)."""
    return f"{int(round(n)):,}".replace(",", " ")


def nyersanyag_kiiras(tipus: str) -> str:
    """Pl. „1000 db-hoz 0,25 acél” vagy „1 db: 0,2 acél”."""
    e = KIIRAS_EGYSEG[tipus]
    mennyi = f"{nyersanyag_per_db(tipus) * e:.3g}".replace(".", ",")
    ny = NYERSANYAG_NEV[TIPUSOK[tipus][3]]
    if tipus == "hajo":
        return f"{mennyi} {ny} 1000 tonnánként"
    return f"{mennyi} {ny} {'1000 darabonként' if e > 1 else 'darabonként'}"


# ---------------------------------------------------------------------------
# Egységek hadianyag-igénye
# ---------------------------------------------------------------------------

def _kerekit(n: float) -> int:
    if n >= 1000:
        return int(round(n / 100.0)) * 100
    return max(0, int(math.floor(n + 0.5)))


def _becsles(kod: str, spec: Dict[str, Any]) -> Dict[str, int]:
    """Táblázatban nem szereplő (pl. admin által felvett) egység: az árából becsült felszerelés."""
    ertek = float(spec.get("prod_cost", 0.0)) * HADIANYAG_ARANY
    kat = spec.get("category", "")
    if kat == "Haditengerészet":
        return {"hajo": _kerekit(ertek / TIPUSOK["hajo"][2])}
    if kat == "Légierő":
        return {"repulo": max(1, _kerekit(ertek / TIPUSOK["repulo"][2]))}
    fo = float(spec.get("manpower", 0) or 0)
    puska = _kerekit(min(fo * 0.9, ertek * 0.5 / TIPUSOK["gyalogsagi"][2]))
    masik = "pancelos" if kat == "Páncélosok" else "tuzerseg"
    out = {"gyalogsagi": puska, masik: _kerekit((ertek - puska * TIPUSOK["gyalogsagi"][2]) / TIPUSOK[masik][2])}
    return {k: v for k, v in out.items() if v > 0} or {"gyalogsagi": 1}


def egyseg_igeny(kod: str, spec: Dict[str, Any], szorzo: float = 1.0) -> Dict[str, int]:
    """Egy alakulathoz szükséges hadianyag darabban/tonnában (szorzo: felszereltség × sablon)."""
    alap = FELSZERELES.get(kod) or _becsles(kod, spec)
    out = {t: _kerekit(db * szorzo) for t, db in alap.items()}
    return {t: db for t, db in out.items() if db > 0} or {next(iter(alap)): 1}


def hadianyag_ertek(igeny: Dict[str, float]) -> float:
    return sum(db * TIPUSOK[t][2] for t, db in igeny.items())


def kikepzesi_koltseg(spec: Dict[str, Any], szorzo: float = 1.0, kod: Optional[str] = None) -> float:
    """Egy alakulat felállítási költsége pénzben: az ára mínusz a hadianyag értéke (legalább 10%)."""
    ar = float(spec.get("prod_cost", 0.0)) * szorzo
    if kod is None:
        return ar * (1.0 - HADIANYAG_ARANY)
    return max(ar * MIN_FELALLITAS, ar - hadianyag_ertek(egyseg_igeny(kod, spec, szorzo)))


def igeny_szoveg(igeny: Dict[str, float]) -> str:
    return ", ".join(f"{szam(db)} {TIPUSOK[t][4]}" for t, db in igeny.items())


# ---------------------------------------------------------------------------
# Állapot
# ---------------------------------------------------------------------------

def _b(s: Optional[str]) -> Dict[str, Any]:
    try:
        v = json.loads(s or "{}")
        return v if isinstance(v, dict) else {}
    except (TypeError, ValueError):
        return {}


def sorok(a: HadiiparAllapot) -> Dict[str, float]:
    d = _b(a.sorok)
    return {t: float(d.get(t, 0.0) or 0.0) for t in SORREND}


def keszlet(a: HadiiparAllapot) -> Dict[str, float]:
    d = _b(a.keszlet)
    szorzo = (lambda t: 1.0) if d.get("_v") == VERZIO else (lambda t: _ATVALTAS[t])
    return {t: float(d.get(t, 0.0) or 0.0) * szorzo(t) for t in SORREND}


def utolso(a: HadiiparAllapot) -> Dict[str, Any]:
    return _b(a.utolso)


def set_sorok(a: HadiiparAllapot, uj: Dict[str, float]) -> None:
    a.sorok = json.dumps({t: round(float(uj.get(t, 0.0)), 1) for t in SORREND})


def set_keszlet(a: HadiiparAllapot, uj: Dict[str, float]) -> None:
    d: Dict[str, Any] = {t: round(max(0.0, float(uj.get(t, 0.0))), 3) for t in SORREND}
    d["_v"] = VERZIO
    a.keszlet = json.dumps(d)


async def _part_menti(session: AsyncSession, country_id: int) -> bool:
    try:
        from cogs.military import get_country_resources as mil_res
        return (await mil_res(session, country_id)).get("coastal_provinces", 0) > 0
    except Exception:
        return True


async def keret(session: AsyncSession, country: Country) -> float:
    """A körönkénti gyártási keret (pénzben)."""
    from database.models import Sector
    s = await session.scalar(select(Sector).where(Sector.country_id == country.id,
                                                  Sector.name == "military_industry"))
    if s is None:
        return 0.0
    hat = max(0.1, min(1.0, float(s.efficiency or 0.5)))
    szorzo = 1.0
    try:
        from cogs.research import get_research_bonuses
        szorzo = float((await get_research_bonuses(session, country.id)).get("prod_cost_mult", 1.0)) or 1.0
    except Exception:
        pass
    return float(s.output or 0.0) * hat * KERET_SZORZO / max(0.6, szorzo)


async def allapot(session: AsyncSession, country: Country) -> HadiiparAllapot:
    """Az ország hadiipari állapota. Első alkalommal létrehozza, induló készlettel (egy környi keret)."""
    a = await session.get(HadiiparAllapot, country.id)
    if a is not None:
        if _b(a.keszlet).get("_v") != VERZIO:   # régi, absztrakt egységek → valós darabszám
            set_keszlet(a, keszlet(a))
            ut = utolso(a)
            if ut.get("darab"):
                ut["darab"] = {k: v * _ATVALTAS.get(k, 1.0) for k, v in ut["darab"].items()}
                a.utolso = json.dumps(ut, ensure_ascii=False)
        return a
    k = await keret(session, country)
    arany = dict(INDULO_ARANY)
    if not await _part_menti(session, country.id):
        arany["gyalogsagi"] += arany.pop("hajo")
        arany["hajo"] = 0.0
    a = HadiiparAllapot(country_id=country.id)
    set_sorok(a, {})
    set_keszlet(a, {t: k * arany.get(t, 0.0) / TIPUSOK[t][2] for t in SORREND})
    a.utolso = "{}"
    session.add(a)
    await session.flush()
    return a


async def nyersanyagok(session: AsyncSession, country_id: int) -> Dict[str, float]:
    try:
        from cogs.military import get_country_resources as mil_res
        r = await mil_res(session, country_id)
    except Exception:
        from simulation.economy import get_country_resources as eco_res
        r = await eco_res(session, country_id)
    return {"steel": float(r.get("steel", 0.0) or 0.0), "aluminium": float(r.get("aluminium", 0.0) or 0.0),
            "coastal": float(r.get("coastal_provinces", 1) or 0)}


async def terv(session: AsyncSession, country: Country, a: Optional[HadiiparAllapot] = None,
               penz: Optional[float] = None) -> Dict[str, Any]:
    """Mit gyártanának a sorok a következő körzáráskor.
    penz: ha meg van adva, a gyártás legfeljebb ennyibe kerülhet (különben nincs pénzkorlát)."""
    if a is None:
        a = await allapot(session, country)
    k = await keret(session, country)
    sv = sorok(a)
    ny = await nyersanyagok(session, country.id)
    kert = {t: (k * sv[t] / 100.0) / TIPUSOK[t][2] for t in SORREND}
    if ny["coastal"] <= 0:
        kert["hajo"] = 0.0
    # nyersanyag-plafon: nyersanyagonként arányos csökkentés
    korlat: Dict[str, str] = {}
    szukseg: Dict[str, float] = {}
    for t, db in kert.items():
        szukseg[TIPUSOK[t][3]] = szukseg.get(TIPUSOK[t][3], 0.0) + db * nyersanyag_per_db(t)
    for r, kell in szukseg.items():
        van = ny.get(r, 0.0)
        if kell > van + 1e-9:
            arany = van / kell if kell > 0 else 0.0
            for t in SORREND:
                if TIPUSOK[t][3] == r and kert[t] > 0:
                    kert[t] *= arany
                    korlat[t] = f"kevés a(z) {NYERSANYAG_NEV.get(r, r)} ({van:.0f} van, {kell:.0f} kellene)"
    koltseg = sum(kert[t] * TIPUSOK[t][2] for t in SORREND)
    if penz is not None and koltseg > max(0.0, penz):
        arany = max(0.0, penz) / koltseg if koltseg > 0 else 0.0
        for t in SORREND:
            if kert[t] > 0:
                kert[t] *= arany
                korlat.setdefault(t, "nem volt rá elég pénz a kincstárban")
        koltseg = sum(kert[t] * TIPUSOK[t][2] for t in SORREND)
    hasznalt = {r: sum(kert[t] * nyersanyag_per_db(t) for t in SORREND if TIPUSOK[t][3] == r)
                for r in ("steel", "aluminium")}
    return {"keret": k, "sorok": sv, "darab": kert, "koltseg": koltseg, "korlat": korlat,
            "nyersanyag": {r: ny.get(r, 0.0) for r in ("steel", "aluminium")}, "hasznalt": hasznalt,
            "kihasznalt": sum(sv.values())}


# ---------------------------------------------------------------------------
# Készletmozgás
# ---------------------------------------------------------------------------

def hiany(a: HadiiparAllapot, igeny: Dict[str, int], darab: int) -> Dict[str, tuple]:
    """tipus -> (kell, van), ahol nincs elég."""
    k = keszlet(a)
    out = {}
    for t, db in igeny.items():
        kell = db * darab
        if k.get(t, 0.0) + 1e-6 < kell:
            out[t] = (kell, k.get(t, 0.0))
    return out


def levon(a: HadiiparAllapot, igeny: Dict[str, int], darab: int) -> None:
    k = keszlet(a)
    for t, db in igeny.items():
        k[t] = k.get(t, 0.0) - db * darab
    set_keszlet(a, k)


def hozzaad(a: HadiiparAllapot, igeny: Dict[str, float], darab: float) -> None:
    k = keszlet(a)
    for t, db in igeny.items():
        k[t] = k.get(t, 0.0) + db * darab
    set_keszlet(a, k)


# ---------------------------------------------------------------------------
# Körzárás
# ---------------------------------------------------------------------------

async def process_hadiipar_round(session: AsyncSession, current_round: int, **_: Any) -> None:
    """Körzáráskor a gyártósorok legyártják a hadianyagot (keret, nyersanyag és pénz erejéig)."""
    for country in (await session.scalars(select(Country))).all():
        a = await session.get(HadiiparAllapot, country.id)
        if a is None:
            continue
        a = await allapot(session, country)
        if sum(sorok(a).values()) <= 0:
            continue
        t = await terv(session, country, a, penz=float(country.treasury or 0.0))
        if t["koltseg"] <= 0:
            a.utolso = json.dumps({"kor": current_round, "darab": {}, "koltseg": 0.0, "korlat": t["korlat"]},
                                  ensure_ascii=False)
            a.utolso_kor = current_round
            continue
        country.treasury = float(country.treasury or 0.0) - t["koltseg"]
        hozzaad(a, t["darab"], 1.0)
        a.utolso = json.dumps({"kor": current_round, "darab": {k: round(v, 2) for k, v in t["darab"].items()},
                               "koltseg": round(t["koltseg"], 2), "korlat": t["korlat"]}, ensure_ascii=False)
        a.utolso_kor = current_round
    await session.flush()

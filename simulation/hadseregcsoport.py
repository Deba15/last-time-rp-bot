"""Hadseregcsoportok: az ország haderejét részekre osztjuk, és a részeket háborúk frontjaira küldjük.

Szabályok:
- Amíg egy országnak nincs hadseregcsoportja, minden a régi módon megy: a teljes haderő
  harcol minden háborúban (gépi országok, régi mentések).
- Ha van legalább egy csoportja, egy háborúban csak az oda kiküldött csoportok támadnak.
- A saját régió védelmében a frontra küldött csoportok mellett az otthon maradt erő
  (csoportba nem osztott alakulatok, otthon álló csoportok, tartalék, kiképzés alatt állók)
  is harcol, de csak fél erővel, mert minden front védelmét egyszerre adja.
- Egy csoport körönként egyszer csoportosítható át (kiküldés vagy hazahívás).
"""
import math
import random
from typing import Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Country, Hadseregcsoport, HadseregcsoportEgyseg

HELYORSEG_SZORZO = 0.5   # az otthoni erő ennyivel számít bele a védekezésbe
MAX_CSOPORT = 12


async def _keszlet(session: AsyncSession, country_id: int) -> Dict[str, dict]:
    """kulcs -> {aktiv, tartalek, kikepzes, kod, nev, rec}"""
    from cogs.military import MilitaryUnit, MilitaryVariant, UNIT_CATALOG
    ki: Dict[str, dict] = {}
    for u in (await session.scalars(select(MilitaryUnit).where(MilitaryUnit.country_id == country_id))).all():
        spec = UNIT_CATALOG.get(u.unit_code) or {}
        ki[f"u:{u.unit_code}"] = dict(aktiv=u.active_count or 0, tartalek=u.reserve_count or 0,
                                     kikepzes=u.training_count or 0, kod=u.unit_code,
                                     nev=spec.get("name", u.unit_code), kat=spec.get("category", ""), rec=u)
    for v in (await session.scalars(select(MilitaryVariant).where(MilitaryVariant.country_id == country_id))).all():
        spec = UNIT_CATALOG.get(v.base_unit_code) or {}
        ki[f"v:{v.variant_code}"] = dict(aktiv=v.active_count or 0, tartalek=v.reserve_count or 0,
                                        kikepzes=v.training_count or 0, kod=v.base_unit_code,
                                        nev=f"⭐ {v.custom_name}", kat=spec.get("category", ""), rec=v)
    return ki


async def csoportok(session: AsyncSession, country_id: int) -> List[Hadseregcsoport]:
    return list((await session.scalars(
        select(Hadseregcsoport).where(Hadseregcsoport.country_id == country_id).order_by(Hadseregcsoport.id)
    )).all())


async def egysegek(session: AsyncSession, csoport_ids: List[int]) -> Dict[int, List[HadseregcsoportEgyseg]]:
    ki: Dict[int, List[HadseregcsoportEgyseg]] = {i: [] for i in csoport_ids}
    if csoport_ids:
        for e in (await session.scalars(
            select(HadseregcsoportEgyseg).where(HadseregcsoportEgyseg.csoport_id.in_(csoport_ids))
        )).all():
            ki.setdefault(e.csoport_id, []).append(e)
    return ki


async def _aktiv_haboruk(session: AsyncSession) -> set:
    from cogs.war import War
    return set((await session.scalars(select(War.id).where(War.status == "active"))).all())


async def igazit(session: AsyncSession, country_id: int) -> Tuple[List[Hadseregcsoport], Dict[int, List[HadseregcsoportEgyseg]], Dict[str, dict]]:
    """Rendbe teszi az ország csoportjait: a véget ért háborúból hazahozza őket, és ha
    veszteség, leszerelés vagy tartalékba helyezés miatt kevesebb az aktív alakulat, mint
    amennyi be van osztva, a csoportokból vonja le a különbséget (a legnagyobbtól kezdve)."""
    cs = await csoportok(session, country_id)
    if not cs:
        return cs, {}, {}
    aktiv_h = await _aktiv_haboruk(session)
    for c in cs:
        if c.war_id is not None and c.war_id not in aktiv_h:
            c.war_id = None
    eg = await egysegek(session, [c.id for c in cs])
    kesz = await _keszlet(session, country_id)
    soronkent: Dict[str, List[HadseregcsoportEgyseg]] = {}
    for sorok in eg.values():
        for e in sorok:
            soronkent.setdefault(e.kulcs, []).append(e)
    for kulcs, sorok in soronkent.items():
        van = kesz.get(kulcs, {}).get("aktiv", 0)
        tobblet = sum(e.darab or 0 for e in sorok) - van
        for e in sorted(sorok, key=lambda x: -(x.darab or 0)):
            if tobblet <= 0:
                break
            le = min(e.darab or 0, tobblet)
            e.darab = (e.darab or 0) - le
            tobblet -= le
    for c in cs:
        for e in list(eg.get(c.id, [])):
            if (e.darab or 0) <= 0:
                await session.delete(e)
                eg[c.id].remove(e)
    return cs, eg, kesz


def beosztva(eg: Dict[int, List[HadseregcsoportEgyseg]]) -> Dict[str, int]:
    ki: Dict[str, int] = {}
    for sorok in eg.values():
        for e in sorok:
            ki[e.kulcs] = ki.get(e.kulcs, 0) + (e.darab or 0)
    return ki


async def front(session: AsyncSession, country: Country, war_id: int, vedekezik: bool) -> Optional[dict]:
    """Egy ország ereje egy adott háborúban.
    None: az országnak nincs hadseregcsoportja (régi működés, teljes haderő).
    Különben: {kivalasztas: {kulcs: darab}, csoportok: [név], helyorseg: bool}"""
    cs, eg, kesz = await igazit(session, country.id)
    if not cs:
        return None
    kiv: Dict[str, float] = {}
    nevek = []
    for c in cs:
        if c.war_id == war_id:
            nevek.append(c.nev)
            for e in eg.get(c.id, []):
                kiv[e.kulcs] = kiv.get(e.kulcs, 0) + (e.darab or 0)
    if vedekezik:
        kikuldve = beosztva({c.id: eg.get(c.id, []) for c in cs if c.war_id is not None})
        for kulcs, k in kesz.items():
            otthon = max(0, k["aktiv"] - kikuldve.get(kulcs, 0)) + k["tartalek"] * 0.15 + k["kikepzes"] * 0.45
            if otthon > 0:
                kiv[kulcs] = kiv.get(kulcs, 0) + otthon * HELYORSEG_SZORZO
    return {"kivalasztas": kiv, "csoportok": nevek, "helyorseg": vedekezik}


async def front_veszteseg(session: AsyncSession, country: Country, war_id: int, arany: float,
                          include_naval: bool, vedekezik: bool) -> Optional[Tuple[int, int]]:
    """A csataveszteség a frontra küldött csoportokat éri (és védekezéskor fele arányban az
    otthoni erőt). None, ha az országnak nincs csoportja. Visszaad: (elvesztett alakulat, emberveszteség)."""
    from cogs.military import UNIT_CATALOG
    cs, eg, kesz = await igazit(session, country.id)
    if not cs:
        return None
    elveszett = 0
    ember = 0

    def _vesz(db: int, ratio: float) -> int:
        if db <= 0 or ratio <= 0:
            return 0
        return min(db, int(math.floor(db * ratio * random.uniform(0.75, 1.25) + random.random())))

    kikuldve = beosztva({c.id: eg.get(c.id, []) for c in cs if c.war_id is not None})
    for c in cs:
        if c.war_id != war_id:
            continue
        for e in eg.get(c.id, []):
            k = kesz.get(e.kulcs)
            if not k or (not include_naval and k["kat"] == "Haditengerészet"):
                continue
            le = _vesz(min(e.darab or 0, k["aktiv"]), arany)
            if le:
                e.darab -= le
                k["rec"].active_count = max(0, (k["rec"].active_count or 0) - le)
                k["aktiv"] -= le
                elveszett += le
                ember += le * int((UNIT_CATALOG.get(k["kod"]) or {}).get("manpower", 0) * 0.35)
    if vedekezik:
        for kulcs, k in kesz.items():
            if not include_naval and k["kat"] == "Haditengerészet":
                continue
            otthon = max(0, k["aktiv"] - kikuldve.get(kulcs, 0))
            le = _vesz(otthon, arany * HELYORSEG_SZORZO)
            if le:
                k["rec"].active_count = max(0, (k["rec"].active_count or 0) - le)
                elveszett += le
                ember += le * int((UNIT_CATALOG.get(k["kod"]) or {}).get("manpower", 0) * 0.35)
    if ember:
        country.total_population = max(0, int(country.total_population or 0) - ember)
    return elveszett, ember

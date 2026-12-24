"""Nyersanyag-szükséglet: mennyi kell az iparnak és a hadseregnek, és mi történik, ha nincs meg.

- Az ipar szükséglete az ipari és hadiipari termeléssel arányos, a hadseregé a felszereléséből jön.
- A nyersanyag nem fogy el: körönkénti ellátottságot számolunk (elérhető / szükséges).
- Az első hiányos körzárás csak figyelmeztetés. A másodiknál a büntetés fele, utána a teljes él.
  Ha a hiány megszűnik, a büntetés azonnal eltűnik, de az emléke csak lassan kopik.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Country, NyersanyagHiany, RoundLog, Sector, State
from utils.cimkek import NYERSANYAG

# egység körönként 1 milliárd ipari termeléshez
IPAR = {"steel": 3.5, "oil": 0.5, "aluminium": 1.0, "rubber": 1.0, "tungsten": 0.4, "chromium": 0.4}
# az alakulatok katalógusban szereplő nyersanyagigényének ennyi része kell körönként a fenntartáshoz
HADSEREG = {"steel": 0.25, "oil": 0.4, "aluminium": 0.5, "rubber": 0.5, "tungsten": 1.0, "chromium": 0.3}
# teljes hiánynál ennyivel lassul az éves GDP-növekedés
NOVEKEDES = {"steel": 0.0025, "oil": 0.0025, "rubber": 0.0012, "aluminium": 0.0008,
             "tungsten": 0.0005, "chromium": 0.0005}
# teljes hiánynál ennyivel gyengébb minden olyan alakulat, amelynek a felszerelésében ez a nyersanyag benne van
# (az olaj hatása a cogs/military.py-ban van, az acélé és az alumíniumé a fegyvergyártásban)
HARCERTEK = {"rubber": 0.10, "tungsten": 0.10, "chromium": 0.10}
TURES = 0.95        # e fölötti ellátottság nem számít hiánynak
MAX_KOROK = 3.0


def fokozat(korok: float) -> float:
    """A büntetés mekkora része él: 0 az első hiányos körben, fele a másodikban, utána a teljes."""
    return min(1.0, max(0.0, korok) * 0.5)


async def _hadsereg(session: AsyncSession, country_id: int) -> Dict[str, float]:
    from cogs.military import MilitaryUnit, MilitaryVariant, UNIT_CATALOG
    ki = dict.fromkeys(IPAR, 0.0)
    egysegek = [(u.unit_code, u) for u in await session.scalars(
        select(MilitaryUnit).where(MilitaryUnit.country_id == country_id))]
    egysegek += [(v.base_unit_code, v) for v in await session.scalars(
        select(MilitaryVariant).where(MilitaryVariant.country_id == country_id))]
    for kod, u in egysegek:
        db = (u.active_count or 0) + (u.training_count or 0) * 0.60 + (u.reserve_count or 0) * 0.20
        for r, menny in UNIT_CATALOG.get(kod, {}).get("resources", {}).items():
            if r in ki:
                ki[r] += db * float(menny) * HADSEREG[r]
    return ki


async def igeny(session: AsyncSession, country: Country) -> Dict[str, Dict[str, int]]:
    """nyersanyag -> {"ipar", "hadsereg", "kell"} egység körönként; "alakulat": használja-e bármelyik alakulat."""
    termeles = float(await session.scalar(select(func.coalesce(func.sum(Sector.output), 0.0)).where(
        Sector.country_id == country.id, Sector.name.in_(["industry", "military_industry"]))) or 0.0)
    had = await _hadsereg(session, country.id)
    ki = {}
    for r in IPAR:
        ipar = termeles / 1e9 * IPAR[r]
        kell = int(round(ipar + had[r]))
        i = min(kell, int(round(ipar)))
        ki[r] = {"ipar": i, "hadsereg": kell - i, "kell": kell, "alakulat": had[r] > 0}
    return ki


async def helyzet(session: AsyncSession, country: Country,
                  bontas: Optional[Dict[str, Dict[str, float]]] = None) -> Dict[str, Dict[str, Any]]:
    """nyersanyag -> szükséglet, ellátottság, hiány, eladható fölösleg és a büntetés állása."""
    if bontas is None:
        from cogs.trade import get_full_resource_breakdown
        bontas = await get_full_resource_breakdown(session, country.id)
    korok = dict((await session.execute(select(NyersanyagHiany.resource, NyersanyagHiany.korok).where(
        NyersanyagHiany.country_id == country.id))).all())
    ki = {}
    for r, ig in (await igeny(session, country)).items():
        van, kell = float(bontas[r]["total"]), ig["kell"]
        fedezet = min(1.0, van / kell) if kell else 1.0
        hianyos = fedezet < TURES
        k = float(korok.get(r, 0.0))
        ki[r] = {**ig, "van": van, "fedezet": fedezet, "hianyos": hianyos, "korok": k,
                 "hiany": max(0, int(-(-(kell - van) // 1))) if hianyos else 0,
                 "felesleg": max(0, int(min(bontas[r]["exportable"], van - kell))),
                 "novekedes": -NOVEKEDES[r] * (1.0 - fedezet) * fokozat(k) if hianyos else 0.0,
                 "novekedes_max": -NOVEKEDES[r] * (1.0 - fedezet) if hianyos else 0.0}
    return ki


def harcertek_szorzo(h: Dict[str, Dict[str, Any]], spec: Dict[str, Any], teljes: bool = False) -> float:
    """Az alakulat harcértékének szorzója a felszereléséhez hiányzó nyersanyagok miatt (teljes: fokozatosság nélkül)."""
    ki = 1.0
    for r, max_levonas in HARCERTEK.items():
        x = h[r]
        if x["hianyos"] and spec.get("resources", {}).get(r):
            ki *= 1.0 - max_levonas * (1.0 - x["fedezet"]) * (1.0 if teljes else fokozat(x["korok"]))
    return ki


async def novekedes_hatas(session: AsyncSession, country: Country) -> float:
    """A nyersanyaghiány miatti éves növekedés-levonás (0 vagy negatív)."""
    return sum(x["novekedes"] for x in (await helyzet(session, country)).values())


def osszegzes(h: Dict[str, Dict[str, Any]]) -> str:
    """Egy-két mondat arról, mi hiányzik és mibe kerül."""
    hianyok = [(r, x) for r, x in h.items() if x["hianyos"]]
    if not hianyok:
        return "Mindenből megvan, ami az iparnak és a hadseregnek kell."
    lista = ", ".join(f"{NYERSANYAG[r]} (még {x['hiany']})" for r, x in hianyok)
    most, teljes = sum(x["novekedes"] for _, x in hianyok), sum(x["novekedes_max"] for _, x in hianyok)

    def pont(v: float) -> str:
        return f"{abs(v) * 100:.2f}".replace(".", ",")
    if most == 0:
        kov = f"Egyelőre nem büntet. Ha két körzáráson át is hiányzik, a GDP-növekedés legfeljebb {pont(teljes)} ponttal lassul."
    elif abs(most - teljes) < 1e-9:
        kov = f"Emiatt a GDP-növekedés {pont(most)} ponttal lassabb."
    else:
        kov = f"Emiatt a GDP-növekedés {pont(most)} ponttal lassabb, és ha marad a hiány, {pont(teljes)} pontig romlik."
    gyengit = [NYERSANYAG[r] for r, x in hianyok if x["alakulat"] and (r in HARCERTEK or r == "oil")]
    if gyengit:
        kov += f" A hadseregben azok az alakulatok is gyengülnek tőle, amelyeknek kell ({', '.join(gyengit)})."
    return f"Hiányzik: {lista}. {kov}"


async def process_szukseglet_round(session: AsyncSession, current_round: int, **_: Any) -> None:
    """Körzáráskor (a szerződések elszámolása után) feljegyzi, kinek mióta hiányzik nyersanyaga."""
    letezo = set(await session.scalars(select(State.country_id).distinct()))
    sorok = {(x.country_id, x.resource): x for x in await session.scalars(select(NyersanyagHiany))}
    for c in (await session.scalars(select(Country))).all():
        if c.id not in letezo or (c.status or "active") != "active":
            continue
        h = await helyzet(session, c)
        ujak: List[str] = []
        for r, x in h.items():
            s = sorok.get((c.id, r))
            if x["hianyos"]:
                if s is None:
                    s = NyersanyagHiany(country_id=c.id, resource=r, korok=0.0)
                    session.add(s)
                s.korok = min(MAX_KOROK, float(s.korok or 0.0) + 1.0)
                ujak.append(f"{NYERSANYAG[r]} {x['van']:.0f}/{x['kell']}")
            elif s is not None:
                s.korok = max(0.0, float(s.korok or 0.0) - 0.5)
        if ujak and c.discord_user_id:
            session.add(RoundLog(round_number=current_round, country_id=c.id, event_type="RESOURCE_SHORTAGE",
                                 description="Nyersanyaghiány (megvan/kellene): " + ", ".join(ujak)))
    await session.flush()

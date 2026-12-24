"""Nyersanyagpiac: nyilvános hirdetések, amelyekből elfogadáskor szállítási szerződés lesz.

Játékos bármit hirdethet (elad / keres). A gépi országok körönként maguktól hirdetik a fölöslegüket
és a hiányukat a becsült áron, miután egymás között elintézték a kisebb üzleteiket.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Country, PiacAjanlat, RoundLog, State
from utils.cimkek import NYERSANYAG

GEPI_FUTAMIDO = 3
GEPI_EGYMAS_KOZT = 0.5      # a gépi eladó fölöslegének legfeljebb ennyi része megy más gépi országnak
GEPI_KOLTSEG = 0.10         # a gépi vevő körönként a kincstára ennyi részét költi nyersanyagra
HIRDETES_KOROK = 2          # a játékos hirdetése a feladás körében és a következőben él
MAX_HIRDETES = 10
VAM = 1.06
zar = asyncio.Lock()        # két egyszerre érkező elfogadás ne vihesse el ugyanazt az árut


async def ellenfelek(session: AsyncSession) -> Set[Tuple[int, int]]:
    """Az aktív háborúkban egymással szemben álló országpárok (mindkét irányban)."""
    from cogs.war import War, WarParticipant
    haboruk: Dict[int, List[Tuple[int, Any]]] = {}
    for w, c, oldal in (await session.execute(
            select(WarParticipant.war_id, WarParticipant.country_id, WarParticipant.side)
            .join(War, War.id == WarParticipant.war_id).where(War.status == "active"))).all():
        haboruk.setdefault(w, []).append((c, oldal))
    return {(a, b) for resz in haboruk.values() for a, x in resz for b, y in resz if x != y}


async def tiltas(session: AsyncSession, a: int, b: int) -> Optional[str]:
    from simulation.nepszovetseg import kereskedelem_tiltva
    if (a, b) in await ellenfelek(session):
        return "❌ Háborúban álltok egymással, így nem kereskedhettek."
    if await kereskedelem_tiltva(session, a, b):
        return "❌ Népszövetségi szankció tiltja a kereskedelmet a két ország között."
    return None


async def nyitottak(session: AsyncSession, kor: int) -> List[PiacAjanlat]:
    return list((await session.scalars(select(PiacAjanlat).where(
        PiacAjanlat.statusz == "nyitott", PiacAjanlat.lejar_kor >= kor, PiacAjanlat.mennyiseg > 0)
        .order_by(PiacAjanlat.id))).all())


async def lejarat(session: AsyncSession, kor: int) -> None:
    for a in await session.scalars(select(PiacAjanlat).where(
            PiacAjanlat.statusz == "nyitott", PiacAjanlat.lejar_kor < kor)):
        a.statusz = "lejart"
    await session.flush()


async def gepi_ajanlatok(session: AsyncSession, kor: int) -> bool:
    """A gépi országok hirdetései az adott körre. Körönként egyszer készül el; igazat ad, ha most készült."""
    if await session.scalar(select(PiacAjanlat.id).where(
            PiacAjanlat.gepi.is_(True), PiacAjanlat.kor == kor).limit(1)):
        return False
    await lejarat(session, kor)
    from cogs.trade import RESOURCE_META, TradeContract, becsult_arak
    from simulation.nepszovetseg import elo_szerzodesek
    from simulation.szukseglet import helyzet
    letezo = set(await session.scalars(select(State.country_id).distinct()))
    orszagok = [c for c in await session.scalars(select(Country).order_by(Country.id))
                if c.id in letezo and not c.discord_user_id and (c.status or "active") == "active"]
    arak, _ = await becsult_arak(session)
    h = {c.id: await helyzet(session, c) for c in orszagok}
    keret = {c.id: max(0.0, float(c.treasury or 0.0)) * GEPI_KOLTSEG for c in orszagok}
    for r in RESOURCE_META:
        felesleg = {i: x[r]["felesleg"] for i, x in h.items() if x[r]["felesleg"] > 0}
        hiany = {i: x[r]["hiany"] for i, x in h.items() if x[r]["hiany"] > 0}
        belso = {i: int(db * GEPI_EGYMAS_KOZT) for i, db in felesleg.items()}
        for vevo in sorted(hiany, key=lambda i: -hiany[i]):
            hiany[vevo] = min(hiany[vevo], int(keret[vevo] / (arak[r] * VAM)))
            for elado in sorted(belso, key=lambda i: -belso[i]):
                db = min(hiany[vevo], belso[elado])
                if db <= 0:
                    break
                sz = TradeContract(seller_id=elado, buyer_id=vevo, resource=r, quantity_per_round=float(db),
                                   price_per_round=round(db * arak[r], 2), created_round=kor,
                                   expires_round=kor + 1, is_active=True)
                if not await elo_szerzodesek(session, [sz]):
                    continue
                session.add(sz)
                keret[vevo] -= db * arak[r] * VAM
                hiany[vevo] -= db
                belso[elado] -= db
                felesleg[elado] -= db
        for irany, lista in (("elad", felesleg), ("keres", hiany)):
            for cid, db in lista.items():
                if db > 0:
                    session.add(PiacAjanlat(country_id=cid, irany=irany, resource=r, mennyiseg=db, egysegar=arak[r],
                                            futamido=GEPI_FUTAMIDO, kor=kor, lejar_kor=kor, gepi=True))
                    if irany == "keres":
                        keret[cid] -= db * arak[r] * VAM
    await session.flush()
    return True


async def elfogad(session: AsyncSession, ajanlat_id: int, en: Country, db: int, kor: int) -> Tuple[bool, str, Any]:
    """Elfogadja a hirdetést (vagy egy részét). (siker, hibaüzenet, szerződés) A mentés a hívóé."""
    from cogs.trade import TradeContract, get_full_resource_breakdown
    a = await session.get(PiacAjanlat, ajanlat_id, populate_existing=True)
    if not a or a.statusz != "nyitott" or a.lejar_kor < kor or a.mennyiseg <= 0:
        return False, "❌ Ez a hirdetés már nem él.", None
    if a.country_id == en.id:
        return False, "❌ Ez a te hirdetésed.", None
    if not 1 <= db <= a.mennyiseg:
        return False, f"❌ 1 és {a.mennyiseg} közötti mennyiséget adj meg.", None
    masik = await session.get(Country, a.country_id)
    if not masik:
        return False, "❌ A hirdető ország már nem létezik.", None
    elado, vevo = (masik, en) if a.irany == "elad" else (en, masik)
    if t := await tiltas(session, elado.id, vevo.id):
        return False, t, None
    szabad = int((await get_full_resource_breakdown(session, elado.id))[a.resource]["exportable"])
    if szabad < db:
        ki = "Neked" if elado is en else f"{elado.name} országának"
        return False, f"❌ {ki} csak {szabad} egység eladható készlete van ebből: {NYERSANYAG[a.resource]}.", None
    ar = round(db * a.egysegar, 2)
    if float(vevo.treasury or 0.0) < ar * VAM:
        return False, ("❌ Nincs elég pénzed az első szállítmányra." if vevo is en
                       else "❌ A vevőnek most nincs pénze az első szállítmányra."), None
    sz = TradeContract(seller_id=elado.id, buyer_id=vevo.id, resource=a.resource, quantity_per_round=float(db),
                       price_per_round=ar, created_round=kor, expires_round=kor + a.futamido, is_active=True)
    session.add(sz)
    a.mennyiseg -= db
    if a.mennyiseg <= 0:
        a.statusz = "kesz"
    for c in (elado, vevo):
        session.add(RoundLog(round_number=kor, country_id=c.id, event_type="TRADE_CONTRACT",
                             description=f"Nyersanyagpiac: {elado.tag} → {vevo.tag}, {db} {NYERSANYAG[a.resource]}/kör"))
    await session.flush()
    return True, "", sz


async def process_piac_round(session: AsyncSession, kor: int, **_: Any) -> None:
    """Az új kör elején: lejárt hirdetések le, a gépi országok hirdetései fel."""
    await lejarat(session, kor)
    await gepi_ajanlatok(session, kor)

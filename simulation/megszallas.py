"""Békebeli megszállás: egy régió idegen csapatok kezén van, de a tulajdonosáé marad (pl. a Ruhr-vidék).

A GM adja ki (/rp-gm megszallas, /rp-gm kivonulas), háború nem kell hozzá. A terület, a népesség és a GDP
végig a tulajdonosé. Ami változik:
- nyersanyag: a tulajdonos elveszti a régió lelőhelyeinek beállított részét, a megszálló megkapja;
- adó: körzáráskor a régióra jutó adóbevétel beállított része a tulajdonostól a megszállóhoz kerül;
- költség: a megszálló fizeti a csapatokat;
- ellenállás (0–100%): ennyivel kap kevesebbet a megszálló, és ennyivel drágább a megszállás.
  A tulajdonos vesztesége ettől nem csökken: ha a munkások sztrájkolnak, egyik fél sem jut a pénzhez.

A bányafejlesztés és a szintetikus gyártás az ország egészéé, azt a megszállás nem érinti.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import BekesMegszallas, Budget, Country, Province, RoundLog, State
from simulation.utils import clamp
from utils.formatters import format_currency

NYERSANYAGOK = ("steel", "oil", "aluminium", "tungsten", "chromium", "rubber")

# Alapköltség: a régióra jutó GDP ennyi része évente (ellenállás nélkül), ha a GM nem ad meg összeget.
KOLTSEG_GDP_ARANY = 0.02


def regio_suly(st: State) -> float:
    """Mekkora súlya van a régiónak az ország gazdaságában (népesség és fejlettség)."""
    nep = max(10_000, int(st.current_population or st.base_population or 10_000))
    fejl = max(0.5, float(st.development_level or 3.0))
    return nep * (0.6 + fejl * 0.15)


async def regio_resze(session: AsyncSession, st: State) -> float:
    """A régió része a tulajdonosa gazdaságából (0..1)."""
    osszes = (await session.scalars(select(State).where(State.country_id == st.country_id))).all()
    return regio_suly(st) / max(1.0, sum(regio_suly(s) for s in osszes))


def _ervenyes():
    """Élő megszállás: nem zárták le, és a régió még mindig az eredeti tulajdonosé."""
    return (select(BekesMegszallas).join(State, State.id == BekesMegszallas.state_id)
            .where(BekesMegszallas.vege_kor.is_(None), State.country_id == BekesMegszallas.owner_id))


async def ervenyes_megszallasok(session: AsyncSession, country_id: Optional[int] = None) -> List[BekesMegszallas]:
    q = _ervenyes()
    if country_id is not None:
        q = q.where(or_(BekesMegszallas.owner_id == country_id, BekesMegszallas.occupier_id == country_id))
    return list((await session.scalars(q)).all())


async def regio_megszallasa(session: AsyncSession, state_id: int) -> Optional[BekesMegszallas]:
    return (await session.scalars(_ervenyes().where(BekesMegszallas.state_id == state_id))).first()


async def nyersanyag_mozgas(session: AsyncSession, country_id: int) -> Dict[str, float]:
    """Mennyi nyersanyagot nyer (+) vagy veszít (−) az ország a megszállások miatt."""
    ki = {r: 0.0 for r in NYERSANYAGOK}
    for m in await ervenyes_megszallasok(session, country_id):
        sor = (await session.execute(select(*[
            func.coalesce(func.sum(getattr(Province, r)), 0.0) for r in NYERSANYAGOK
        ]).where(Province.state_id == m.state_id))).one()
        arany = float(m.nyersanyag_arany or 0.0)
        szorzo = -arany if m.owner_id == country_id else arany * (1.0 - float(m.ellenallas or 0.0))
        for r, menny in zip(NYERSANYAGOK, sor):
            ki[r] += float(menny or 0.0) * szorzo
    return ki


async def elszamolas(session: AsyncSession, m: BekesMegszallas, evek: float = 1.0,
                     adobevetel: Optional[float] = None) -> Dict[str, float]:
    """Egy kör pénzmozgása. adobevetel: a tulajdonos adóbevétele erre a körre; ha nincs megadva,
    az utolsó lezárt kör költségvetéséből vesszük."""
    st = await session.get(State, m.state_id)
    owner = await session.get(Country, m.owner_id)
    if adobevetel is None:
        adobevetel = await session.scalar(select(Budget.tax_revenue).where(Budget.country_id == m.owner_id)
                                          .order_by(Budget.round_number.desc()).limit(1))
        if adobevetel is None:  # még nem volt körzárás
            adobevetel = (float(owner.gdp or 0.0) * float(owner.tax_rate or 0.0)
                          * (1.0 - float(owner.corruption or 0.0) * 0.5) * evek)
    resz = await regio_resze(session, st)
    ellen = clamp(float(m.ellenallas or 0.0), 0.0, 1.0)
    elvont = max(0.0, float(adobevetel)) * resz * float(m.ado_arany or 0.0)
    alap = float(m.koltseg) if m.koltseg is not None else float(owner.gdp or 0.0) * resz * KOLTSEG_GDP_ARANY
    koltseg = alap * (1.0 + ellen) * evek
    kapott = elvont * (1.0 - ellen)
    return {"resz": resz, "elvont": elvont, "kapott": kapott, "koltseg": koltseg, "netto": kapott - koltseg}


async def varhato_penz(session: AsyncSession, country_id: int, evek: float, sajat_ado: float) -> float:
    """A következő körzárás várható egyenlege a megszállásokból (a „Várható kör” nézethez)."""
    ossz = 0.0
    for m in await ervenyes_megszallasok(session, country_id):
        if m.owner_id == country_id:
            ossz -= (await elszamolas(session, m, evek, sajat_ado))["elvont"]
        else:
            ossz += (await elszamolas(session, m, evek))["netto"]
    return ossz


async def _konyvel(session: AsyncSession, c: Country, osszeg: float) -> None:
    """Pénzmozgás a kincstárban; a mínuszból államadósság lesz, ha nincs automatikus pénznyomtatás."""
    from simulation.crisis import get_or_create_monetary_state
    c.treasury = float(c.treasury or 0.0) + osszeg
    if c.treasury < 0 and not (await get_or_create_monetary_state(session, c.id)).auto_monetize_deficit:
        c.national_debt = float(c.national_debt or 0.0) + abs(c.treasury)
        c.treasury = 0.0


async def process_megszallas_round(session: AsyncSession, current_round: int, game_years: float = 1.0,
                                   **_: Any) -> Dict[str, Any]:
    """Körzárás: az adó és a költség elszámolása, a tárgytalanná vált megszállások lezárása."""
    jelentes: Dict[str, Any] = {}
    nyitott = (await session.scalars(select(BekesMegszallas).where(BekesMegszallas.vege_kor.is_(None)))).all()
    for m in nyitott:
        st = await session.get(State, m.state_id)
        owner = await session.get(Country, m.owner_id)
        occ = await session.get(Country, m.occupier_id)
        if (st is None or owner is None or occ is None or st.country_id != owner.id
                or (occ.status or "active") != "active"):
            m.vege_kor = current_round  # a régió gazdát cserélt, vagy a megszálló megszűnt
            continue
        ado = await session.scalar(select(Budget.tax_revenue).where(
            Budget.country_id == owner.id, Budget.round_number == current_round))
        e = await elszamolas(session, m, game_years, float(ado or 0.0))
        await _konyvel(session, owner, -e["elvont"])
        await _konyvel(session, occ, e["netto"])
        session.add(RoundLog(
            round_number=current_round, country_id=owner.id, event_type="OCCUPATION",
            description=(f"{st.name} {occ.name} megszállása alatt: "
                         f"{format_currency(e['elvont'], owner.currency_symbol or '$')} adó maradt el.")))
        session.add(RoundLog(
            round_number=current_round, country_id=occ.id, event_type="OCCUPATION",
            description=(f"{st.name} ({owner.name}) megszállása: "
                         f"{format_currency(e['kapott'], occ.currency_symbol or '$')} bevétel, "
                         f"{format_currency(e['koltseg'], occ.currency_symbol or '$')} költség.")))
        jelentes[st.name] = {k: round(v, 2) for k, v in e.items()}
    return jelentes

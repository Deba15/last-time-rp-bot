"""Játékos nélküli (AI) országok döntése szövetségi ajánlatról és szervezeti meghívásról.

Nincs benne véletlen: ugyanabban a helyzetben mindig ugyanaz a válasz, így nem érdemes újra próbálkozni.
A döntés pontozás: KELL ponttól elfogadja. Az okokat a játékos is megkapja, hogy tudja, min múlt."""
from __future__ import annotations

from typing import Dict, List, NamedTuple, Optional, Set, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import BekesMegszallas, Country, Province, State, Treaty

KELL = 50
ALAP = {"szovetseg": 25, "military_alliance": 25, "economic_union": 35, "global": 45}
SEMLEGES = {"SWI"}            # katonai szövetségbe nem lép
KONTINENS_TAVOL = -25
SZOVETSEGESENKENT = -10       # az ajánló minden AI-szövetségese és a megkérdezett minden szövetségese után
TAGDIJ_SZAZALEKONKENT = -15


class Dontes(NamedTuple):
    igen: bool
    pont: int
    okok: List[Tuple[str, int]]

    def szoveg(self) -> str:
        """Az okok felsorolása, a legnagyobb súlyúval kezdve."""
        return "\n".join(f"{'➕' if p > 0 else '➖'} {o} ({p:+d})" for o, p in sorted(self.okok, key=lambda x: -abs(x[1])) if p)


def ai_orszag(c: Country) -> bool:
    return not c.discord_user_id


async def _ellensegek(session: AsyncSession, cid: int) -> Set[int]:
    from cogs.war import War, WarParticipant
    reszek = (await session.execute(
        select(WarParticipant.war_id, WarParticipant.country_id, WarParticipant.side)
        .join(War, War.id == WarParticipant.war_id).where(War.status == "active"))).all()
    oldal = {w: s for w, c, s in reszek if c == cid}
    return {c for w, c, s in reszek if w in oldal and s != oldal[w]}


async def _szovetsegei(session: AsyncSession, cid: int, kor: int) -> Set[int]:
    sorok = (await session.scalars(select(Treaty).where(
        Treaty.treaty_type == "alliance", Treaty.is_active.is_(True),
        (Treaty.country_a_id == cid) | (Treaty.country_b_id == cid)))).all()
    return {t.country_b_id if t.country_a_id == cid else t.country_a_id for t in sorok
            if t.expires_round is None or t.expires_round > kor}


async def _regiok(session: AsyncSession, idk: Set[int]) -> Set[int]:
    return set((await session.scalars(select(State.hoi4_state_id).where(State.country_id.in_(idk)))).all())


async def _kontinens(session: AsyncSession, cid: int) -> Optional[int]:
    """Ahol a lakosság nagy része él."""
    foldresz = (select(Province.state_id, func.max(Province.continent).label("k")).group_by(Province.state_id).subquery())
    sorok = (await session.execute(
        select(foldresz.c.k, func.sum(State.current_population)).join(State, State.id == foldresz.c.state_id)
        .where(State.country_id == cid).group_by(foldresz.c.k))).all()
    return max(sorok, key=lambda x: x[1] or 0)[0] if sorok else None


async def _ero(session: AsyncSession, c: Country) -> float:
    from cogs.military import calculate_military_summary
    return float((await calculate_military_summary(session, c))["effective_power"])


def _rendszer(a: Country, b: Country) -> Tuple[str, int]:
    x, y = a.government_type or "", b.government_type or ""
    if x == y:
        return "hasonló államrend", {"democracy": 20, "communism": 30}.get(x, 10)
    if "communism" in (x, y):
        return "a kommunista és a nem kommunista állam nem bízik egymásban", -35
    return "eltérő államrend", -10


async def ai_dontes(session: AsyncSession, ajanlo: Country, cel: Country, kor: int, org=None) -> Dontes:
    """org nélkül kétoldalú katonai szövetség, org-gal szervezeti meghívás."""
    from cogs.organizations import Organization, OrganizationMember
    from cogs.war import letezo_orszag_idk, szomszedok
    from simulation.nepszovetseg import szankciok, tagsagok

    fajta = org.org_type if org is not None else "szovetseg"
    katonai = fajta in ("szovetseg", "military_alliance")

    def nem(ok: str) -> Dontes:
        return Dontes(False, 0, [(ok, -100)])

    if cel.id not in await letezo_orszag_idk(session):
        return nem("ez az ország most nem létezik")
    if cel.overlord_id:
        return nem("alattvaló, a külügyeit az ura intézi")
    if ajanlo.overlord_id:
        return nem("alattvalóval nem köt szövetséget")
    ellenseg_a, ellenseg_c = await _ellensegek(session, ajanlo.id), await _ellensegek(session, cel.id)
    if cel.id in ellenseg_a:
        return nem("háborúban álltok egymással")
    szov_c = await _szovetsegei(session, cel.id, kor)
    if szov_c & ellenseg_a:
        return nem("a szövetségese ellen harcolsz")
    if await session.scalar(select(BekesMegszallas.id).where(
            BekesMegszallas.owner_id == cel.id, BekesMegszallas.occupier_id == ajanlo.id,
            BekesMegszallas.vege_kor.is_(None)).limit(1)):
        return nem("megszállva tartod a területét")
    if katonai and cel.tag in SEMLEGES:
        return nem("örök semlegességet fogadott, katonai szövetségbe nem lép")

    okok: List[Tuple[str, int]] = []
    ok, p = _rendszer(ajanlo, cel)
    okok.append((ok, p if katonai else p // 2))

    sz = szomszedok()
    ajanlo_fold = await _regiok(session, {ajanlo.id, *(await session.scalars(
        select(Country.id).where(Country.overlord_id == ajanlo.id))).all()})
    cel_hatar = {n for h in await _regiok(session, {cel.id}) for n in sz.get(h, ())}
    if cel_hatar & ajanlo_fold:
        okok.append(("szomszédok vagytok", 15))
    elif fajta != "global" and await _kontinens(session, ajanlo.id) != await _kontinens(session, cel.id):
        okok.append(("túl messze vagy, más földrészen", KONTINENS_TAVOL))

    if katonai:
        ero_a, ero_c = await _ero(session, ajanlo), await _ero(session, cel)
        if ero_a >= 2 * ero_c:
            okok.append(("erős hadsereged van, meg tudod védeni", 15))
        elif ero_a >= ero_c:
            okok.append(("a hadsereged legalább akkora, mint az övé", 5))
        elif ero_a < ero_c / 2:
            okok.append(("a hadsereged gyenge hozzá képest", -15))
        if ellenseg_a & ellenseg_c:
            okok.append(("közös ellenség ellen harcoltok", 40))
        elif ellenseg_a:
            okok.append(("háborúban állsz, nem akar belekeveredni", -25))
        szomszed_idk = set((await session.scalars(select(State.country_id).where(State.hoi4_state_id.in_(cel_hatar)))).all())
        for c in (await session.scalars(select(Country).where(
                Country.id.in_(szomszed_idk - {cel.id, ajanlo.id} - szov_c), Country.overlord_id.is_(None)))).all():
            if await _ero(session, c) > 2 * max(ero_c, 1.0):
                okok.append((f"tart az erős szomszédjától ({c.name})", 10))
                break

    # aki mindenkivel szövetkezik, annak a szava keveset ér
    ai_idk = set((await session.scalars(select(Country.id).where(Country.discord_user_id.is_(None)))).all())
    ai_szov = {i for i in await _szovetsegei(session, ajanlo.id, kor) if i in ai_idk} if katonai else set()
    if katonai or fajta == "economic_union":
        tagok = set((await session.scalars(
            select(OrganizationMember.country_id).join(Organization, Organization.id == OrganizationMember.org_id)
            .where(Organization.leader_country_id == ajanlo.id, Organization.is_active.is_(True),
                   Organization.org_type == ("military_alliance" if katonai else "economic_union")))).all())
        ai_szov |= tagok & ai_idk
    ai_szov.discard(cel.id)
    if ai_szov:
        okok.append((f"már {len(ai_szov)} AI-országot kötöttél magadhoz", SZOVETSEGESENKENT * len(ai_szov)))
    if katonai and szov_c - {ajanlo.id}:
        okok.append(("már vannak szövetségesei", SZOVETSEGESENKENT * len(szov_c - {ajanlo.id})))

    if org is not None and org.dues_rate:
        okok.append((f"tagdíjat kell fizetnie ({org.dues_rate * 100:.1f}% GDP)", round(TAGDIJ_SZAZALEKONKENT * org.dues_rate * 100)))
    nsz = await tagsagok(session)
    if ajanlo.id in await szankciok(session):
        okok.append(("népszövetségi szankció alatt állsz", -25))
    elif ajanlo.id in nsz and cel.id in nsz:
        okok.append(("mindketten a Népszövetség tagjai vagytok", 5))
    if float(ajanlo.stability or 0.5) < 0.35:
        okok.append(("az országod ingatag", -10))

    pont = ALAP.get(fajta, 25) + sum(p for _, p in okok)
    return Dontes(pont >= KELL, pont, okok)

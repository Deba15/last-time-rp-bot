"""
A könyvelő szabályai: milyen helyzetről kell szólni egy játékosnak, és mi a szövege.
A szövegek a data/konyvelo_szovegek.txt fájlban vannak, itt csak a küszöbök.
"""
import datetime
import os
import random
import re
from dataclasses import dataclass
from typing import Dict, List, Optional

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import (Budget, Country, Election, GameState, InternalAffair, KonyveloAllapot, State, TechProject,
                             Treaty)
from simulation.crisis import GlobalEconomyState, MonetaryState, WarReparation, get_inflation_tier
from utils.formatters import format_currency

SZOVEG_FAJL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "data", "konyvelo_szovegek.txt")

RP_NAP = 3             # ennyi nap belügy nélkül: RP-emlékeztető
BELUGY_KOROK = 3       # ennyi lezárt kört néz vissza
BELUGY_MINIMUM = 2     # ennyi belügyet vár el ezalatt
ISMETLES_KOR = 3       # tartósan súlyos (2-es, 3-as) gondra ennyi körönként figyelmeztet újra

# Csak ezekről szól (csőd); az inaktivitás (rp_emlekezteto, keves_belugy) külön, az rp_jelzes-ben megy.
# A többi helyzet szövege megmarad a fájlban: ha később kell, elég ide felvenni a kulcsát.
KULDHETO = {"kincstar_ures"}

KEZDET = "_kezdet"     # mióta figyeljük a játékost (nem üzenet)
RP, BELUGY = "rp", "belugy"
VALASZTAS = "valasztas:"  # + a kihirdetett választás azonosítója


@dataclass
class Jelzes:
    csoport: str       # egy csoportból mindig csak a legsúlyosabb él
    kulcs: str         # a szövegfájl [kulcsa]
    suly: int          # 1 figyelmeztetés, 2 komoly, 3 kritikus
    ertek: str = ""
    nev: str = ""


def szovegek() -> Dict[str, List[str]]:
    """Szövegfájl beolvasása: kulcs -> változatok (üres lista, ha nincs szövege)."""
    ki: Dict[str, List[str]] = {}
    kulcs = None
    with open(SZOVEG_FAJL, encoding="utf-8-sig") as f:
        for sor in f.read().splitlines():
            if sor.startswith("#"):
                continue
            fej = re.fullmatch(r"\[([a-z_]+)\]\s*", sor)
            if fej:
                kulcs = fej.group(1)
                ki[kulcs] = [""]
            elif kulcs and re.fullmatch(r"={3,}\s*", sor):
                ki[kulcs].append("")
            elif kulcs:
                ki[kulcs][-1] += sor + "\n"
    return {k: [v.strip() for v in lista if v.strip()] for k, lista in ki.items()}


def szoveg(osszes: Dict[str, List[str]], j: Jelzes, orszag: str) -> Optional[tuple]:
    """(cím, megjegyzés), vagy None, ha ehhez a helyzethez nincs szöveg."""
    valtozatok = osszes.get(j.kulcs)
    if not valtozatok:
        return None
    cim, _, tobbi = random.choice(valtozatok).partition("\n")
    adat = {"{orszag}": orszag, "{ertek}": j.ertek, "{nev}": j.nev}

    def be(s: str) -> str:
        return re.sub(r"\{(?:orszag|ertek|nev)\}", lambda m: adat[m.group(0)], s).strip()

    return be(cim)[:200], be(tobbi)[:500]


def _szazalek(v: float, tizedes: int = 0) -> str:
    return f"{v * 100:.{tizedes}f}%".replace(".", ",")


def _fokozat(ki: List[Jelzes], csoport: str, ertek: str, fokok, nev: str = "") -> None:
    """A fokok (feltétel, kulcs, súly) közül az első teljesülőt veszi fel; a súlyosabb áll elöl."""
    for feltetel, kulcs, suly in fokok:
        if feltetel:
            ki.append(Jelzes(csoport, kulcs, suly, ertek, nev))
            return


async def helyzet(session: AsyncSession, c: Country, kor: int) -> List[Jelzes]:
    """Az ország összes jelenlegi gondja. Semmit sem ír az adatbázisba."""
    from cogs.internal_affairs import PoliticalProfile  # körkörös import elkerülése
    from cogs.military import MilitaryProfile
    from cogs.war import StateOccupation, War, WarParticipant

    ki: List[Jelzes] = []
    statusz = c.status or "active"
    if statusz == "dissolved":
        return ki
    gdp, kincstar = float(c.gdp or 0.0), float(c.treasury or 0.0)

    if statusz == "active" and gdp > 0:
        mon = await session.scalar(select(MonetaryState).where(MonetaryState.country_id == c.id))
        if mon:
            szint = get_inflation_tier(mon.inflation_rate)[0]
            _fokozat(ki, "inflacio", _szazalek(mon.inflation_rate, 1), [
                (szint == "hyperinflation", "hiperinflacio", 3),
                (szint == "galloping", "inflacio_kritikus", 2),
                (szint == "elevated", "inflacio_emelkedik", 1),
                (szint == "deflation", "deflacio", 1)])
            _fokozat(ki, "fedezet", _szazalek(mon.gold_reserve_ratio),
                     [(mon.gold_reserve_ratio < 0.15, "valutafedezet_alacsony", 1)])

        egyenleg = float(await session.scalar(
            select(Budget.balance).where(Budget.country_id == c.id)
            .order_by(Budget.round_number.desc()).limit(1)) or 0.0)
        _fokozat(ki, "kincstar", format_currency(kincstar, c.currency_symbol), [
            (kincstar <= 0, "kincstar_ures", 2),
            (egyenleg < 0 and kincstar <= 2 * -egyenleg, "kincstar_fogy", 1)])

        arany = float(c.national_debt or 0.0) / gdp
        _fokozat(ki, "adossag", _szazalek(arany),
                 [(arany > 1.0, "adossag_kritikus", 2), (arany > 0.6, "adossag_magas", 1)])
        nov = float(c.gdp_growth_rate or 0.0)
        _fokozat(ki, "gdp", _szazalek(nov, 1),
                 [(nov <= -0.05, "gazdasag_osszeomlik", 2), (nov < 0, "gazdasag_zsugorodik", 1)])
        stab = float(c.stability if c.stability is not None else 0.5)
        _fokozat(ki, "stabilitas", _szazalek(stab), [
            (stab < 0.15, "forradalom", 3), (stab < 0.25, "stabilitas_kritikus", 2),
            (stab < 0.35, "stabilitas_alacsony", 1)])
        korr = float(c.corruption if c.corruption is not None else 0.3)
        _fokozat(ki, "korrupcio", _szazalek(korr),
                 [(korr > 0.7, "korrupcio_kritikus", 2), (korr > 0.5, "korrupcio_magas", 1)])

        ell = await session.scalar(
            select(PoliticalProfile.opposition_strength).where(PoliticalProfile.country_id == c.id))
        if ell is not None:
            _fokozat(ki, "ellenzek", _szazalek(ell),
                     [(ell > 0.75, "ellenzek_kritikus", 2), (ell > 0.5, "ellenzek_erosodik", 1)])
        loj = await session.scalar(select(MilitaryProfile.loyalty).where(MilitaryProfile.country_id == c.id))
        if loj is not None:
            _fokozat(ki, "lojalitas", _szazalek(loj),
                     [(loj < 0.3, "puccsveszely", 3), (loj < 0.5, "hadsereg_elegedetlen", 1)])

        for rep in (await session.scalars(select(WarReparation).where(
                WarReparation.payer_id == c.id, WarReparation.is_active.is_(True)))).all():
            reszlet = min(float(rep.per_round_amount), float(rep.remaining_amount))
            if kincstar >= reszlet:
                continue
            kinek = await session.get(Country, rep.receiver_id)
            elmaradt = int(rep.missed_payments or 0)
            _fokozat(ki, f"jovatetel:{rep.id}",
                     str(elmaradt) if elmaradt else format_currency(reszlet, c.currency_symbol),
                     [(elmaradt > 0, "jovatetel_elmaradt", 2), (True, "jovatetel_veszelyben", 1)],
                     kinek.name if kinek else "?")

        fazis = await session.scalar(select(GlobalEconomyState.phase).limit(1))
        _fokozat(ki, "vilag", "", [(fazis == "depression", "vilagvalsag", 1),
                                   (fazis == "overheated", "vilaggazdasag_tulfutott", 1)])
        if not await session.scalar(select(func.count(TechProject.id)).where(TechProject.country_id == c.id)):
            ki.append(Jelzes("kutatas", "kutatas_all", 1))

    # háború: a főhadviselők és a csatlakozott szövetségesek is kapnak jelzést
    for w in (await session.scalars(select(War).where(War.status == "active"))).all():
        oldal = {w.attacker_id: "attacker", w.defender_id: "defender"}.get(c.id)
        if not oldal:
            oldal = await session.scalar(select(WarParticipant.side).where(
                WarParticipant.war_id == w.id, WarParticipant.country_id == c.id).limit(1))
        if not oldal:
            continue
        ki.append(Jelzes(f"haboru:{w.id}", "haboru", 1, nev=w.name))
        far = float((w.attacker_exhaustion if oldal == "attacker" else w.defender_exhaustion) or 0.0)
        _fokozat(ki, f"faradtsag:{w.id}", _szazalek(far),
                 [(far > 0.8, "haborus_kimerules", 2), (far > 0.5, "haborus_faradtsag", 1)], w.name)

    elfoglalt = set()
    for occ, w, st in (await session.execute(
            select(StateOccupation, War, State).join(War, War.id == StateOccupation.war_id)
            .join(State, State.id == StateOccupation.state_id).where(War.status == "active"))).all():
        if occ.is_key_battle:
            jegyzet = (occ.attacker_rp_notes if occ.key_battle_attacker_id == c.id
                       else occ.defender_rp_notes if st.country_id == c.id else "x")
            if not (jegyzet or "").strip():
                ki.append(Jelzes(f"kulcscsata:{occ.id}", "kulcscsata_rp", 3, nev=f"{st.name} ({w.name})"))
        if occ.is_captured and occ.original_owner_id == c.id and occ.occupier_id != c.id:
            elfoglalt.add(st.name)
    if elfoglalt:
        ki.append(Jelzes("terulet", "terulet_elveszett", 2, str(len(elfoglalt)), ", ".join(sorted(elfoglalt))))

    for t in (await session.scalars(select(Treaty).where(
            Treaty.is_active.is_(True), or_(Treaty.country_a_id == c.id, Treaty.country_b_id == c.id),
            Treaty.expires_round.isnot(None), Treaty.expires_round <= kor + 1))).all():
        masik = await session.get(Country, t.country_b_id if t.country_a_id == c.id else t.country_a_id)
        ki.append(Jelzes(f"szerzodes:{t.id}", "szerzodes_lejar", 1, nev=masik.name if masik else "?"))

    for a in (await session.scalars(select(Country).where(
            Country.overlord_id == c.id, Country.status != "dissolved"))).all():
        aut = float(a.autonomy or 0.0)
        _fokozat(ki, f"gyarmat:{a.id}", f"{aut:.0f}",
                 [(aut >= 100, "gyarmat_kivalhat", 2), (aut >= 75, "gyarmat_autonomia", 1)], a.name)
    return [j for j in ki if j.kulcs in KULDHETO]


async def rp_jelzes(session: AsyncSession, c: Country, kor: int, most: datetime.datetime,
                    sorok: Dict[str, KonyveloAllapot]) -> Optional[Jelzes]:
    """Emlékeztető, ha a játékos rég vagy keveset írt. Egyszerre legfeljebb egy."""
    kezdet = sorok[KEZDET]
    elozo = sorok.get(BELUGY)
    if kor - kezdet.kor >= BELUGY_KOROK and (not elozo or kor - elozo.kor >= BELUGY_KOROK):
        db = int(await session.scalar(select(func.count(InternalAffair.id)).where(
            InternalAffair.country_id == c.id, InternalAffair.round_number >= kor - BELUGY_KOROK,
            InternalAffair.round_number < kor)) or 0)
        if db < BELUGY_MINIMUM:
            return Jelzes(BELUGY, "keves_belugy", 1, str(db))

    utolso = await session.scalar(
        select(func.max(InternalAffair.submitted_at)).where(InternalAffair.country_id == c.id))
    irt = max(kezdet.mikor, utolso) if utolso else kezdet.mikor
    szolt = max([irt] + [sorok[k].mikor for k in (RP, BELUGY) if k in sorok])
    if most - szolt >= datetime.timedelta(days=RP_NAP):
        return Jelzes(RP, "rp_emlekezteto", 1, str((most - irt).days))
    return None


async def valasztas_jelzes(session: AsyncSession, c: Country, kor: int,
                           sorok: Dict[str, KonyveloAllapot]) -> Optional[Jelzes]:
    """Az amerikai játékosnak egyszer: ki nyerte a frissen kihirdetett elnökválasztást."""
    if c.tag != "USA":
        return None
    from simulation.elections import ANNOUNCED, get_parties
    from simulation.usa_valasztas import elektor_sor, jelolt_nev, reszletek
    el = await session.scalar(select(Election).where(
        Election.country_id == c.id, Election.status == ANNOUNCED, Election.kind == "elnökválasztás",
        Election.round_number >= kor - 2).order_by(Election.id.desc()).limit(1))
    if not el or f"{VALASZTAS}{el.id}" in sorok:
        return None
    e = ((await reszletek(session, el)) or {}).get("elnok")
    if not e:
        return None
    nevek = {p.short: p.name for p in await get_parties(session, c.id)}
    marad = e["gyoztes"] == e.get("hivatalban")
    return Jelzes(f"{VALASZTAS}{el.id}", "valasztas_gyozelem" if marad else "valasztas_vereseg", 1 if marad else 2,
                  elektor_sor(e, nevek) + (" (a képviselőház döntött)" if e.get("haz") else ""),
                  jelolt_nev(e, e["gyoztes"], nevek))


async def teendok(session: AsyncSession, c: Country, most: Optional[datetime.datetime] = None) -> List[Jelzes]:
    """
    Amiről most üzenni kell a játékosnak, súlyosság szerint. A küldés tényét a hívó rögzíti (elkuldve).
    Új vagy romló gondról azonnal szól, javulásról nem; a tartós komoly gondot ISMETLES_KOR körönként ismétli.
    """
    most = most or datetime.datetime.utcnow()
    kor = int(await session.scalar(select(GameState.current_round).limit(1)) or 0)
    sorok = {s.csoport: s for s in (await session.scalars(
        select(KonyveloAllapot).where(KonyveloAllapot.country_id == c.id))).all()}

    if KEZDET not in sorok or sorok[KEZDET].user_id != c.discord_user_id:  # új játékos: tiszta lap
        for s in sorok.values():
            await session.delete(s)
        await session.flush()
        kezdet = KonyveloAllapot(country_id=c.id, user_id=c.discord_user_id, csoport=KEZDET,
                                 kulcs="", suly=0, kor=kor, mikor=most)
        session.add(kezdet)
        sorok = {KEZDET: kezdet}

    jelenlegi = await helyzet(session, c, kor)
    ki = []
    for j in jelenlegi:
        s = sorok.get(j.csoport)
        if s is None or j.suly > s.suly or (j.suly == s.suly and j.kulcs != s.kulcs):
            ki.append(j)
        elif j.suly < s.suly:
            s.kulcs, s.suly, s.kor = j.kulcs, j.suly, kor
        elif j.suly >= 2 and kor - s.kor >= ISMETLES_KOR:
            ki.append(j)
    elo = {j.csoport for j in jelenlegi} | {KEZDET, RP, BELUGY}
    for csoport, s in sorok.items():
        if csoport not in elo and not csoport.startswith(VALASZTAS):
            await session.delete(s)

    rp = await rp_jelzes(session, c, kor, most, sorok)
    if rp:
        ki.append(rp)
    valasztas = await valasztas_jelzes(session, c, kor, sorok)
    if valasztas:
        ki.append(valasztas)
    return sorted(ki, key=lambda j: -j.suly)


async def elkuldve(session: AsyncSession, country_id: int, user_id: int, jelzesek: List[Jelzes],
                   most: Optional[datetime.datetime] = None) -> None:
    most = most or datetime.datetime.utcnow()
    kor = int(await session.scalar(select(GameState.current_round).limit(1)) or 0)
    for j in jelzesek:
        s = await session.scalar(select(KonyveloAllapot).where(
            KonyveloAllapot.country_id == country_id, KonyveloAllapot.csoport == j.csoport))
        if not s:
            s = KonyveloAllapot(country_id=country_id, csoport=j.csoport)
            session.add(s)
        s.user_id, s.kulcs, s.suly, s.kor, s.mikor = user_id, j.kulcs, j.suly, kor, most

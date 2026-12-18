"""Az Egyesült Államok külön választási rendszere.

- Elnökválasztás 4 évente (1924, 1928, …): tagállamonként a győztes viszi az elektorokat (531, 266 kell).
- Képviselőház kétévente: 435 hely, tagállamonként egyéni kerületekben.
- Szenátus kétévente a helyek harmada (96 hely, tagállamonként 2, három osztály).

A tagállamok politikai beállítottsága az 1920-as elnökválasztás republikánus aránya a két nagy párt
szavazatain belül; a játékbeli támogatottság ehhez képest tolja el az egész országot (országos kilengés).
Az eredmény ugyanúgy jóváhagyásra vár, mint a többi választás; a részletek a usa_valasztas táblába kerülnek.
"""
import json
import math
import random
from typing import Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Country, Election, ElectoralSystem, PoliticalParty, UsaSzenator, UsaValasztas

# rövidítés: (magyar név, elektor 1912–1930, képviselő, csempe-sor, csempe-oszlop, 1920-as republikánus arány %)
ALLAMOK = {
    "ME": ("Maine", 6, 4, 0, 11, 69.8), "WA": ("Washington", 7, 5, 1, 0, 72.6), "ID": ("Idaho", 4, 2, 1, 1, 66.7),
    "MT": ("Montana", 4, 2, 1, 2, 65.6), "ND": ("Észak-Dakota", 5, 3, 1, 3, 81.0), "MN": ("Minnesota", 12, 10, 1, 4, 78.4),
    "WI": ("Wisconsin", 13, 11, 1, 6, 81.4), "MI": ("Michigan", 15, 13, 1, 7, 76.6), "VT": ("Vermont", 4, 2, 1, 9, 76.6),
    "NH": ("New Hampshire", 4, 2, 1, 10, 60.3), "OR": ("Oregon", 5, 3, 2, 0, 64.3), "NV": ("Nevada", 3, 1, 2, 1, 61.1),
    "WY": ("Wyoming", 3, 1, 2, 2, 67.4), "SD": ("Dél-Dakota", 5, 3, 2, 3, 75.6), "IA": ("Iowa", 13, 11, 2, 4, 73.5),
    "IL": ("Illinois", 29, 27, 2, 5, 72.7), "IN": ("Indiana", 15, 13, 2, 6, 57.6), "OH": ("Ohio", 24, 22, 2, 7, 60.2),
    "PA": ("Pennsylvania", 38, 36, 2, 8, 70.7), "NY": ("New York", 45, 43, 2, 9, 70.5), "MA": ("Massachusetts", 18, 16, 2, 10, 71.2),
    "CA": ("Kalifornia", 13, 11, 3, 0, 73.0), "UT": ("Utah", 4, 2, 3, 1, 59.0), "CO": ("Colorado", 6, 4, 3, 2, 62.3),
    "NE": ("Nebraska", 8, 6, 3, 3, 67.4), "MO": ("Missouri", 18, 16, 3, 4, 55.9), "KY": ("Kentucky", 13, 11, 3, 5, 49.8),
    "WV": ("Nyugat-Virginia", 8, 6, 3, 6, 56.1), "VA": ("Virginia", 12, 10, 3, 7, 38.2), "MD": ("Maryland", 8, 6, 3, 8, 56.6),
    "NJ": ("New Jersey", 14, 12, 3, 9, 70.4), "CT": ("Connecticut", 7, 5, 3, 10, 65.5), "RI": ("Rhode Island", 5, 3, 3, 11, 66.1),
    "AZ": ("Arizona", 3, 1, 4, 1, 55.5), "NM": ("Új-Mexikó", 3, 1, 4, 2, 55.3), "KS": ("Kansas", 10, 8, 4, 3, 66.6),
    "AR": ("Arkansas", 9, 7, 4, 4, 39.8), "TN": ("Tennessee", 12, 10, 4, 5, 51.5), "NC": ("Észak-Karolina", 12, 10, 4, 6, 43.3),
    "SC": ("Dél-Karolina", 9, 7, 4, 7, 3.9), "DE": ("Delaware", 3, 1, 4, 8, 57.0), "OK": ("Oklahoma", 10, 8, 5, 3, 53.0),
    "LA": ("Louisiana", 10, 8, 5, 4, 30.7), "MS": ("Mississippi", 10, 8, 5, 5, 14.3), "AL": ("Alabama", 12, 10, 5, 6, 31.7),
    "GA": ("Georgia", 14, 12, 5, 7, 28.7), "TX": ("Texas", 20, 18, 6, 3, 28.4), "FL": ("Florida", 6, 4, 6, 8, 33.0),
}
ORSZAGOS_1920 = 63.9  # a republikánusok aránya a két nagy párt országos szavazatán belül, 1920
OSSZES_ELEKTOR = sum(a[1] for a in ALLAMOK.values())
GYOZELEMHEZ = OSSZES_ELEKTOR // 2 + 1
HAZ = sum(a[2] for a in ALLAMOK.values())
SZENATUS = 2 * len(ALLAMOK)
SZINEK = {"REP": "#b23a32", "DEM": "#2f5c9a"}
HARMADIK_SZIN = "#6a8a3a"

assert OSSZES_ELEKTOR == 531 and HAZ == 435


def part_szin(short: str, alap: str = HARMADIK_SZIN) -> str:
    return SZINEK.get(short, alap)


def elnokvalasztasi_ev(ev: int) -> bool:
    return ev % 4 == 0


def szenatusi_osztaly(ev: int) -> int:
    """1922: 1. osztály, 1924: 2., 1926: 3., 1928: ismét 1."""
    return ((ev - 1922) // 2) % 3 + 1


def _ket_part(parties: List[PoliticalParty]):
    rep = next((p for p in parties if p.short == "REP"), None)
    dem = next((p for p in parties if p.short == "DEM"), None)
    return rep, dem


async def szenatus_alapallapot(session: AsyncSession) -> List[UsaSzenator]:
    """Ha még nincs, létrehozza az 1921-es szenátust (59 republikánus, 37 demokrata)."""
    sorok = list((await session.scalars(select(UsaSzenator))).all())
    if sorok:
        return sorok
    sorrend = sorted(ALLAMOK, key=lambda k: ALLAMOK[k][5])  # a legdemokratább elöl
    dem_hely = 37
    for i, allam in enumerate(sorrend):
        o1, o2 = i % 3 + 1, (i + 1) % 3 + 1
        for osztaly in (o1, o2):
            part = "DEM" if dem_hely > 0 else "REP"
            dem_hely -= 1 if part == "DEM" else 0
            s = UsaSzenator(allam=allam, osztaly=osztaly, part=part)
            session.add(s)
            sorok.append(s)
    await session.flush()
    return sorok


def _haz_helyek(r_arany: float, helyek: int) -> int:
    """Egyéni kerületek: a kerületek szóródása miatt a többség felnagyítódik."""
    if helyek <= 0:
        return 0
    tort = 1.0 / (1.0 + math.exp(-(r_arany - 50.0) / 6.5))
    return int(round(helyek * tort))


async def lebonyolit(session: AsyncSession, country: Country, system: ElectoralSystem, ev: int,
                     kor: int) -> Election:
    from simulation.elections import PENDING
    from simulation.utils import clamp
    parties = list((await session.scalars(select(PoliticalParty).where(
        PoliticalParty.country_id == country.id, PoliticalParty.is_banned == False)  # noqa: E712
        .order_by(PoliticalParty.support.desc()))).all())
    rep, dem = _ket_part(parties)
    rep_t = rep.support if rep else 50.0
    dem_t = dem.support if dem else 50.0
    harmadik = [p for p in parties if p not in (rep, dem)]

    # országos szavazat
    szav = {p.id: max(0.1, (p.support or 0) + random.gauss(0, 0.6 + (p.support or 0) * 0.04)) for p in parties}
    ossz = sum(szav.values()) or 1.0
    szav = {k: v * 100.0 / ossz for k, v in szav.items()}
    r_orszagos = (szav[rep.id] / (szav[rep.id] + szav[dem.id]) * 100.0) if rep and dem else 50.0
    kilenges = r_orszagos - ORSZAGOS_1920

    elnoki = elnokvalasztasi_ev(ev)
    allamok = {}
    for kod, (nev, ev_db, haz_db, _, _, alap) in ALLAMOK.items():
        r = clamp(alap + kilenges + random.gauss(0, 3.0), 1.0, 99.0)
        allamok[kod] = {"r": round(r, 1), "haz_rep": _haz_helyek(r + random.gauss(0, 1.5), haz_db)}

    # harmadik pártok: néhány kerület a legerősebb bázisukon
    harmadik_hely = {p.id: int(round(HAZ * max(0.0, szav[p.id] - 2.0) / 100.0 * 0.4)) for p in harmadik}
    haz_rep = sum(a["haz_rep"] for a in allamok.values())
    haz_harmadik = sum(harmadik_hely.values())
    haz_dem = HAZ - haz_rep - haz_harmadik
    if haz_dem < 0:
        haz_rep += haz_dem
        haz_dem = 0

    eredmeny = {"ev": ev, "elnoki": elnoki, "allamok": allamok, "kilenges": round(kilenges, 1)}

    if elnoki and rep and dem:
        elektor = {"REP": 0, "DEM": 0}
        for kod, a in allamok.items():
            nyer = "REP" if a["r"] + random.gauss(0, 1.0) >= 50.0 else "DEM"
            a["elnok"] = nyer
            elektor[nyer] += ALLAMOK[kod][1]
        gyoztes = "REP" if elektor["REP"] >= elektor["DEM"] else "DEM"
        eredmeny["elnok"] = {"elektor": elektor, "gyoztes": gyoztes,
                             "nepszavazat": {p.short: round(szav[p.id], 1) for p in parties}}
    elnok_part = (eredmeny.get("elnok") or {}).get("gyoztes")
    if not elnok_part:
        regi = next((p for p in parties if p.in_government), None)
        elnok_part = regi.short if regi else "REP"

    # szenátus: az esedékes osztály
    szenatorok = await szenatus_alapallapot(session)
    osztaly = szenatusi_osztaly(ev)
    valtozas = []
    for s in szenatorok:
        if s.osztaly != osztaly:
            continue
        r = allamok[s.allam]["r"] + random.gauss(0, 4.0)
        uj = "REP" if r >= 50.0 else "DEM"
        valtozas.append({"allam": s.allam, "regi": s.part, "uj": uj})
    eredmeny["szenatus_valasztas"] = {"osztaly": osztaly, "helyek": valtozas}

    sor_szerint = {rep.id if rep else -1: haz_rep, dem.id if dem else -2: haz_dem, **harmadik_hely}
    rows = [dict(party_id=p.id, short=p.short, name=p.name, ideology=p.ideology,
                 share=round(szav[p.id], 1), true=round(szav[p.id], 2), seats=sor_szerint.get(p.id, 0)) for p in parties]
    rows.sort(key=lambda r: (r["seats"], r["share"]), reverse=True)
    kormany = [p.id for p in parties if p.short == elnok_part]
    turnout = clamp(0.44 + random.uniform(-0.03, 0.03) + (0.05 if elnoki else -0.08), 0.25, 0.9)
    el = Election(country_id=country.id, round_number=kor, year=ev,
                  kind="elnökválasztás" if elnoki else "félidős választás", status=PENDING, turnout=round(turnout, 3),
                  results_json=json.dumps(rows, ensure_ascii=False), government_json=json.dumps(kormany))
    session.add(el)
    await session.flush()
    session.add(UsaValasztas(election_id=el.id, adat_json=json.dumps(eredmeny, ensure_ascii=False)))
    system.next_election_year = None
    return el


async def kihirdet(session: AsyncSession, el: Election) -> Optional[dict]:
    """A kihirdetéskor a szenátus új összetétele életbe lép. A részleteket adja vissza."""
    sor = await session.get(UsaValasztas, el.id)
    if not sor:
        return None
    adat = json.loads(sor.adat_json or "{}")
    szv = adat.get("szenatus_valasztas") or {}
    szenatorok = {(s.allam, s.osztaly): s for s in await szenatus_alapallapot(session)}
    for h in szv.get("helyek", []):
        s = szenatorok.get((h["allam"], szv.get("osztaly")))
        if s:
            s.part = h["uj"]
    return adat


async def reszletek(session: AsyncSession, el: Optional[Election]) -> Optional[dict]:
    if not el:
        return None
    sor = await session.get(UsaValasztas, el.id)
    return json.loads(sor.adat_json) if sor else None


async def szenatus_osszetetel(session: AsyncSession) -> Dict[str, int]:
    ki: Dict[str, int] = {}
    for s in await szenatus_alapallapot(session):
        ki[s.part] = ki.get(s.part, 0) + 1
    return ki


async def utolso_elnokvalasztas(session: AsyncSession, country_id: int) -> Optional[dict]:
    from simulation.elections import ANNOUNCED
    for el in (await session.scalars(select(Election).where(
            Election.country_id == country_id, Election.status == ANNOUNCED, Election.kind == "elnökválasztás")
            .order_by(Election.id.desc()))).all():
        adat = await reszletek(session, el)
        if adat and adat.get("elnok"):
            return adat
    return None


def osszefoglalo(adat: dict, nevek: Dict[str, str]) -> List[str]:
    """Rövid szöveges összefoglaló Discordra."""
    sorok = []
    e = adat.get("elnok")
    if e:
        gy = e["gyoztes"]
        sorok.append(f"Elnökválasztás: **{nevek.get(gy, gy)}** nyert, {e['elektor'][gy]} elektori szavazattal "
                     f"({GYOZELEMHEZ} kellett, összesen {OSSZES_ELEKTOR}).")
    szv = adat.get("szenatus_valasztas") or {}
    atbillent = [h for h in szv.get("helyek", []) if h["regi"] != h["uj"]]
    if szv.get("helyek"):
        sorok.append(f"Szenátus ({szv['osztaly']}. osztály, {len(szv['helyek'])} hely): "
                     + (", ".join(f"{ALLAMOK[h['allam']][0]} → {nevek.get(h['uj'], h['uj'])}" for h in atbillent)
                        if atbillent else "egyik hely sem cserélt gazdát") + ".")
    return sorok


async def haz_alapallapot(session: AsyncSession, country_id: int) -> None:
    """Ha még egy párt sem kapott képviselőházi helyet, az 1921-es összetétel (67. kongresszus)."""
    parties = list((await session.scalars(select(PoliticalParty).where(PoliticalParty.country_id == country_id))).all())
    if not parties or any((p.seats or 0) > 0 for p in parties):
        return
    alap = {"REP": 302, "DEM": 132, "SOC": 1}
    for p in parties:
        p.seats = alap.get(p.short, 0)

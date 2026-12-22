"""Az Egyesült Államok külön választási rendszere.

- Elnökválasztás 4 évente (1924, 1928, …): tagállamonként a győztes viszi az elektorokat (540, 271 kell).
- Képviselőház kétévente: 438 hely, tagállamonként egyéni kerületekben.
- Szenátus kétévente a helyek harmada (102 hely, tagállamonként 2, három osztály).
- 51 tagállam: a 48 mellett Alaszka, Hawaii és Puerto Rico is (a játékban lettek tagállamok, UJ_ALLAMOK).

A tagállamok politikai beállítottsága az 1920-as elnökválasztás republikánus aránya a két nagy párt
szavazatain belül. Ezt tolja el (modell):
- a pártok játékbeli támogatottsága (országos kilengés),
- az ország teljesítménye és a belügyek osztályzata, a kormányzó párt javára vagy kárára (teljesitmeny),
- a játékvezető által felvett tényezők, országosan, országrészben vagy egy államban (UsaTenyezo),
- a harmadik jelölt, ha a játékos indít (UsaJelolt).
A Szilárd Dél a demokraták bázisa: amíg erős, az országos hangulat alig mozdítja (GameState.config: usa_del_ero).
Az eredmény ugyanúgy jóváhagyásra vár, mint a többi választás; a részletek a usa_valasztas táblába kerülnek.
"""
import json
import math
import random
import re
from dataclasses import dataclass
from typing import Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import (Country, Election, ElectoralSystem, GameState, InternalAffair, PoliticalParty, RoundLog,
                             UsaJelolt, UsaSzenator, UsaTenyezo, UsaValasztas)
from simulation.utils import clamp, nz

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
    # 1920-ban még nem szavaztak: a hajlásuk becslés
    "AK": ("Alaszka", 3, 1, 0, 0, 57.0), "HI": ("Hawaii", 3, 1, 6, 0, 62.0), "PR": ("Puerto Rico", 3, 1, 6, 10, 47.0),
}
# a játék közben felvett államok első szenátorai: (párt, a két hely osztálya); osztályonként így 34 hely jut
UJ_ALLAMOK = {"AK": ("REP", (1, 2)), "HI": ("REP", (2, 3)), "PR": ("DEM", (3, 1))}
# az 1920-as választás államonként: Harding (REP), Cox (DEM), Debs (SOC) százaléka; a maradék az egyéb jelölteké
SZAVAZAT_1920 = {
    "AL": (31.4, 67.3, 1.0), "AZ": (55.6, 44.4, 0.3), "AR": (38.7, 58.5, 2.8), "CA": (66.2, 24.3, 6.8),
    "CO": (59.3, 35.9, 2.8), "CT": (62.7, 33.0, 2.8), "DE": (55.7, 42.1, 1.0), "FL": (30.8, 62.1, 3.6),
    "GA": (27.7, 72.3, 0.3), "ID": (65.6, 34.3, 0.0), "IL": (67.8, 25.5, 3.6), "IN": (55.1, 40.5, 2.0),
    "IA": (70.9, 25.5, 1.9), "KS": (64.8, 32.5, 2.7), "KY": (49.2, 49.7, 0.7), "LA": (30.5, 69.2, 0.0),
    "ME": (68.9, 29.8, 1.1), "MD": (55.1, 42.2, 2.1), "MA": (68.5, 27.8, 3.2), "MI": (72.8, 22.3, 2.8),
    "MN": (70.6, 19.4, 7.6), "MS": (14.0, 84.0, 2.0), "MO": (54.6, 43.1, 1.5), "MT": (61.1, 32.0, 0.0),
    "NE": (64.7, 31.2, 2.5), "NV": (56.9, 36.2, 6.8), "NH": (59.8, 39.4, 0.8), "NJ": (67.7, 28.4, 3.0),
    "NM": (54.7, 44.3, 0.0), "NY": (64.6, 26.9, 7.0), "NC": (43.2, 56.7, 0.1), "ND": (77.8, 18.2, 4.0),
    "OH": (58.5, 38.6, 2.8), "OK": (50.1, 44.6, 5.3), "OR": (60.2, 33.5, 4.1), "PA": (65.8, 27.2, 3.8),
    "RI": (64.0, 32.8, 2.6), "SC": (3.9, 96.0, 0.0), "SD": (60.7, 19.7, 0.0), "TN": (51.3, 48.2, 0.5),
    "TX": (23.5, 59.3, 1.7), "UT": (55.9, 38.8, 2.2), "VT": (75.8, 23.2, 0.0), "VA": (37.9, 61.3, 0.3),
    "WA": (56.0, 21.1, 2.2), "WV": (55.3, 43.3, 1.1), "WI": (71.1, 16.2, 11.5), "WY": (64.2, 31.9, 0.0),
}
ORSZAGOS_1920 = 63.9  # a republikánusok aránya a két nagy párt országos szavazatán belül, 1920
OSSZES_ELEKTOR = sum(a[1] for a in ALLAMOK.values())
GYOZELEMHEZ = OSSZES_ELEKTOR // 2 + 1
HAZ = sum(a[2] for a in ALLAMOK.values())
SZENATUS = 2 * len(ALLAMOK)
SZINEK = {"REP": "#b23a32", "DEM": "#2f5c9a"}
HARMADIK_SZIN = "#6a8a3a"

REGIOK = {
    "eszakkelet": ("Északkelet", "ME VT NH MA RI CT NY NJ PA DE MD".split()),
    "kozepnyugat": ("Középnyugat", "OH IN IL MI WI MN IA MO ND SD NE KS".split()),
    "del": ("Dél", "VA WV NC SC GA FL KY TN AL MS AR LA OK TX PR".split()),
    "nyugat": ("Nyugat", "MT ID WY CO NM AZ UT NV WA OR CA AK HI".split()),
}
SZILARD_DEL = set("VA NC SC GA FL AL MS AR LA TX".split())
HARMADIK_BONUSZ = 5.0   # ennyi pontot ér az országos jelölt a párt támogatottságán felül
BILLEGO = 5.0           # ennél kisebb előnynél billegő egy állam

assert OSSZES_ELEKTOR == 540 and HAZ == 438 and SZENATUS == 102
assert sorted(k for _, a in REGIOK.values() for k in a) == sorted(ALLAMOK)


@dataclass
class Tenyezo:
    nev: str
    part: str                  # ennek a pártnak kedvez (negatív érték: árt neki)
    ertek: float               # százalékpont
    terulet: str = "orszagos"
    id: Optional[int] = None   # ha játékvezető vette fel


def terulet_nev(terulet: str) -> str:
    if terulet in REGIOK:
        return REGIOK[terulet][0]
    return ALLAMOK[terulet][0] if terulet in ALLAMOK else "országos"


def ev_es(ev: int) -> str:
    """1924 -> "1924-es", 1928 -> "1928-as", 1936 -> "1936-os"."""
    tiz = {10: "es", 20: "as", 30: "as", 40: "es", 50: "es", 60: "as", 70: "es", 80: "as", 90: "es"}
    return f"{ev}-" + ({3: "as", 6: "os", 8: "as"}.get(ev % 10, "es") if ev % 10 else tiz.get(ev % 100, "as"))


def kov_elnokvalasztas(ev: int) -> int:
    return ev + (-ev) % 4


async def del_ero(session: AsyncSession) -> float:
    """A demokraták déli bázisának ereje, 0–1."""
    config = await session.scalar(select(GameState.config).limit(1))
    return clamp(float((config or {}).get("usa_del_ero", 100)) / 100.0, 0.0, 1.0)


async def jeloltek(session: AsyncSession, ev: int) -> Dict[str, UsaJelolt]:
    return {j.part: j for j in (await session.scalars(select(UsaJelolt).where(UsaJelolt.ev == ev))).all()}


async def jelolt_beallit(session: AsyncSession, ev: int, part: str, nev: str, bazis: Optional[str] = None) -> UsaJelolt:
    """Jelölt megnevezése. A két nagy párton kívüli jelölt leváltja az addigi harmadikat."""
    if part not in SZINEK:
        await harmadik_torol(session, ev, kiveve=part)
    j = (await jeloltek(session, ev)).get(part)
    if not j:
        j = UsaJelolt(ev=ev, part=part)
        session.add(j)
    j.nev, j.bazis = nev.strip()[:60], (bazis if bazis in REGIOK and part not in SZINEK else None)
    await session.flush()
    return j


async def harmadik_torol(session: AsyncSession, ev: int, kiveve: str = "") -> bool:
    regi = [j for p, j in (await jeloltek(session, ev)).items() if p not in SZINEK and p != kiveve]
    for j in regi:
        await session.delete(j)
    await session.flush()
    return bool(regi)


async def teljesitmeny(session: AsyncSession, country: Country, ev: int, part: str) -> List[Tenyezo]:
    """Az ország elnöki ciklusbeli teljesítménye és a belügyek, a kormányzó párt (part) szemszögéből."""
    from simulation.crisis import GlobalEconomyState, MonetaryState
    ki: List[Tenyezo] = []

    def fel(nev: str, ertek: float) -> None:
        if abs(ertek) >= 0.05:
            ki.append(Tenyezo(nev, part, round(ertek, 1)))

    gs = await session.scalar(select(GameState).limit(1))
    ev_kor = float((gs.game_years_per_round if gs else None) or 1.0)
    # a ciklus az előző elnökválasztás utáni évvel kezdődik
    elso_kor = max(0, math.ceil((ev - 3 - ((gs.start_year if gs else None) or 1921)) / ev_kor))

    gdp = [float(d["gdp"]) for d in (await session.scalars(select(RoundLog.data).where(
        RoundLog.country_id == country.id, RoundLog.event_type == "ROUND_SUMMARY", RoundLog.round_number >= elso_kor - 1)
        .order_by(RoundLog.round_number, RoundLog.id))).all() if isinstance(d, dict) and d.get("gdp")]
    if len(gdp) > 1:
        nov = (gdp[-1] / gdp[0]) ** (1.0 / ((len(gdp) - 1) * ev_kor)) - 1.0
    else:
        nov = float(country.gdp_growth_rate or 0.0) if gdp else None
    if nov is not None:
        fel(f"Gazdasági növekedés (évi {nov * 100:.1f}%)".replace(".", ","), clamp((nov - 0.02) * 80, -5.0, 4.0))
    stab = float(nz(country.stability, 0.5))
    fel(f"Stabilitás ({stab * 100:.0f}%)", clamp((stab - 0.5) * 8, -3.0, 3.0))
    infl = await session.scalar(select(MonetaryState.inflation_rate).where(MonetaryState.country_id == country.id))
    if infl is not None and infl > 0.08:
        fel(f"Infláció ({infl * 100:.0f}%)", -clamp((infl - 0.08) * 25, 0.5, 5.0))
    if await session.scalar(select(GlobalEconomyState.phase).limit(1)) == "depression":
        fel("Világgazdasági válság", -4.0)

    # a GM osztályzata (+3 … -3) a bírálati megjegyzésben van; amelyik ügyhöz saját tényező készült, az ott számít
    kulon = {i for i in (await session.scalars(select(UsaTenyezo.affair_id))).all() if i}
    jegyek = []
    for a in (await session.scalars(select(InternalAffair).where(
            InternalAffair.country_id == country.id, InternalAffair.round_number >= elso_kor,
            InternalAffair.status.in_(("approved", "partial"))))).all():
        m = re.search(r"Osztályzat: ([+-]?\d)", a.gm_notes or "")
        if m and a.id not in kulon:
            jegyek.append(int(m.group(1)))
    if jegyek:
        fel(f"Belügyek ({len(jegyek)} elbírált)", clamp(sum(jegyek) * 0.7, -6.0, 6.0))
    return ki


async def tenyezok(session: AsyncSession, country: Country, parties: List[PoliticalParty], ev: int) -> List[Tenyezo]:
    """Minden tényező, ami az ev évi elnökválasztásra hat."""
    kormany = next((p.short for p in parties if p.in_government), "REP")
    ki = await teljesitmeny(session, country, ev, kormany)
    for t in (await session.scalars(select(UsaTenyezo).order_by(UsaTenyezo.id))).all():
        if t.ev is None or t.ev == ev:
            ki.append(Tenyezo(t.nev, t.part, float(t.ertek or 0), t.terulet or "orszagos", t.id))
    return ki


def modell(parties: List[PoliticalParty], hatasok: List[Tenyezo], ero: float = 1.0, harmadik: Optional[UsaJelolt] = None,
           szoras: float = 0.0, support: Optional[Dict[int, float]] = None) -> dict:
    """Tagállamonkénti szavazatarányok. szoras=0: közvélemény-kutatás; 1: a választás napja (véletlennel)."""
    def veletlen(s: float) -> float:
        return random.gauss(0, s) * szoras if szoras else 0.0

    sup = support or {p.id: float(p.support or 0) for p in parties if not p.is_banned}
    rep, dem = _ket_part(parties)
    r, d = (sup.get(rep.id, 0) if rep else 0), (sup.get(dem.id, 0) if dem else 0)
    h_part = harmadik.part if harmadik else None

    def hat(part: Optional[str], terulet: Optional[str]) -> float:
        """Egy párt (REP: a két nagy párt egymás közti mérlege) tényezőinek összege az adott területen."""
        ossz = 0.0
        for t in hatasok:
            if (t.terulet if t.terulet != "orszagos" else None) != terulet:
                continue
            if part == "REP":
                ossz += t.ertek if t.part == "REP" else (-t.ertek if t.part == "DEM" else 0.0)
            elif part and t.part == part:
                ossz += t.ertek
        return ossz

    orszagos = clamp((r * 100.0 / (r + d) if r + d > 0 else 50.0) + hat("REP", None), 1.0, 99.0)
    kilenges = orszagos - ORSZAGOS_1920
    h_orsz = 0.0
    if h_part:
        hp = next((p for p in parties if p.short == h_part), None)
        h_orsz = clamp((sup.get(hp.id, 0) if hp else 0) + HARMADIK_BONUSZ + hat(h_part, None) + veletlen(0.8), 0.0, 60.0)

    allamok = {}
    for kod, (_, _, _, _, _, alap) in ALLAMOK.items():
        regio = next(k for k, (_, a) in REGIOK.items() if kod in a)
        atvitel = 1.0
        if kod in SZILARD_DEL:
            atvitel = 1.0 - 0.7 * ero
            alap += (1.0 - ero) * (50.0 - alap) * 0.6
        ketto = clamp(alap + kilenges * atvitel + hat("REP", regio) + hat("REP", kod) + veletlen(2.0), 1.0, 99.0)
        h = 0.0
        if h_part:
            suly = (1.7 if harmadik.bazis == regio else 0.75) if harmadik.bazis else 1.0
            if kod in SZILARD_DEL and harmadik.bazis != "del":
                suly *= 1.0 - 0.5 * ero
            h = clamp(h_orsz * suly + hat(h_part, regio) + hat(h_part, kod) + veletlen(1.5), 0.0, 90.0)
        szaz = {"REP": (100.0 - h) * ketto / 100.0, "DEM": (100.0 - h) * (100.0 - ketto) / 100.0}
        if h_part:
            szaz[h_part] = h
        allamok[kod] = {"r": round(ketto, 1), "szaz": {k: round(v, 1) for k, v in szaz.items()},
                        "elnok": max(szaz, key=szaz.get)}

    # országos arány: az államok átlaga a képviselői helyek súlyával, az 1920-as országos eredményhez igazítva
    def atlag(f) -> float:
        return sum(f(k) * ALLAMOK[k][2] for k in ALLAMOK) / HAZ

    orszagos = clamp(ORSZAGOS_1920 + atlag(lambda k: allamok[k]["r"] - ALLAMOK[k][5]), 1.0, 99.0)
    nep = {p.short: sup[p.id] for p in parties if p.id in sup and p.short not in SZINEK and p.short != h_part}
    if h_part:
        nep[h_part] = atlag(lambda k: allamok[k]["szaz"][h_part])
    marad = max(0.0, 100.0 - sum(nep.values()))
    nep.update(REP=marad * orszagos / 100.0, DEM=marad * (100.0 - orszagos) / 100.0)
    return {"allamok": allamok, "kilenges": round(kilenges, 1),
            "nepszavazat": {k: round(v, 1) for k, v in nep.items()},
            "elektor": elektorok(allamok, h_part)}


def elektorok(allamok: Dict[str, dict], harmadik: Optional[str] = None) -> Dict[str, int]:
    ki = {"REP": 0, "DEM": 0}
    if harmadik:
        ki[harmadik] = 0
    for kod, a in allamok.items():
        ki[a["elnok"]] = ki.get(a["elnok"], 0) + ALLAMOK[kod][1]
    return ki


def tobbseg(elektor: Dict[str, int]) -> int:
    """Ennyi elektor kell a győzelemhez; a régi, 48 államos választásoknál 266."""
    return sum(elektor.values()) // 2 + 1


def gyoztes(adat: dict) -> None:
    """Kitölti az elnök részt az államok alapján. Ha senkinek sincs meg a többsége, a képviselőház dönt:
    minden tagállam küldöttsége egy szavazat (XII. alkotmánykiegészítés)."""
    e = adat["elnok"]
    e["elektor"] = elektorok(adat["allamok"], e.get("harmadik"))
    elso = max(e["elektor"], key=e["elektor"].get)
    e.pop("haz", None)
    if e["elektor"][elso] < tobbseg(e["elektor"]):
        haz = {"REP": 0, "DEM": 0}
        for kod, a in adat["allamok"].items():
            haz["REP" if a.get("haz_rep", 0) * 2 > ALLAMOK[kod][2] else "DEM"] += 1
        e["haz"] = haz
        elso = "REP" if (haz["REP"], e["elektor"]["REP"]) >= (haz["DEM"], e["elektor"]["DEM"]) else "DEM"
    e["gyoztes"] = elso


async def allas(session: AsyncSession, country: Country, parties: List[PoliticalParty], ev: int) -> dict:
    """Mi lenne, ha ma választanának: tényezők, jelöltek, államok, elektorok (véletlen nélkül)."""
    jel = await jeloltek(session, ev)
    harmadik = next((j for p, j in jel.items() if p not in SZINEK), None)
    hatasok = await tenyezok(session, country, parties, ev)
    ero = await del_ero(session)
    adat = modell(parties, hatasok, ero, harmadik)
    return {**adat, "ev": ev, "tenyezok": hatasok, "del_ero": ero, "harmadik": harmadik.part if harmadik else None,
            "jeloltek": {p: j.nev for p, j in jel.items() if j.nev}}


async def allam_atir(session: AsyncSession, el: Election, kod: str, part: str) -> None:
    """Játékvezetői módosítás kihirdetés előtt: egy állam másik jelölthöz kerül, a győztes újraszámolódik."""
    sor = await session.get(UsaValasztas, el.id)
    adat = json.loads(sor.adat_json) if sor else {}
    e = adat.get("elnok")
    if not e or kod not in adat["allamok"] or part not in e["elektor"]:
        raise ValueError("Ismeretlen állam vagy jelölt.")
    adat["allamok"][kod].update(elnok=part, atirva=True)
    gyoztes(adat)
    sor.adat_json = json.dumps(adat, ensure_ascii=False)
    p = await session.scalar(select(PoliticalParty.id).where(
        PoliticalParty.country_id == el.country_id, PoliticalParty.short == e["gyoztes"]))
    if p:
        el.government_json = json.dumps([p])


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
    """Ha még nincs, létrehozza az 1921-es szenátust (59 republikánus, 37 demokrata) és az új államok helyeit."""
    sorok = list((await session.scalars(select(UsaSzenator))).all())
    if sorok:
        return sorok
    sorrend = sorted((k for k in ALLAMOK if k not in UJ_ALLAMOK), key=lambda k: ALLAMOK[k][5])  # a legdemokratább elöl
    dem_hely = 37
    for i, allam in enumerate(sorrend):
        o1, o2 = i % 3 + 1, (i + 1) % 3 + 1
        for osztaly in (o1, o2):
            part = "DEM" if dem_hely > 0 else "REP"
            dem_hely -= 1 if part == "DEM" else 0
            s = UsaSzenator(allam=allam, osztaly=osztaly, part=part)
            session.add(s)
            sorok.append(s)
    for allam, (part, osztalyok) in UJ_ALLAMOK.items():
        for osztaly in osztalyok:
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
    parties = list((await session.scalars(select(PoliticalParty).where(
        PoliticalParty.country_id == country.id, PoliticalParty.is_banned == False)  # noqa: E712
        .order_by(PoliticalParty.support.desc()))).all())
    rep, dem = _ket_part(parties)
    harmadik = [p for p in parties if p not in (rep, dem)]
    elnoki = elnokvalasztasi_ev(ev)
    elnok_ev = kov_elnokvalasztas(ev)

    # a pártok támogatottsága a szavazás napján (ez marad meg utána is), erre jönnek a tényezők
    szav = {p.id: max(0.1, (p.support or 0) + random.gauss(0, 0.4 + (p.support or 0) * 0.025)) for p in parties}
    ossz = sum(szav.values()) or 1.0
    szav = {k: v * 100.0 / ossz for k, v in szav.items()}
    jel = await jeloltek(session, elnok_ev) if elnoki else {}
    h_jelolt = next((j for p, j in jel.items() if any(x.short == p for x in harmadik)), None)
    hatasok = await tenyezok(session, country, parties, elnok_ev)
    m = modell(parties, hatasok, await del_ero(session), h_jelolt, szoras=1.0, support=szav)
    allamok = m["allamok"]
    for kod, a in allamok.items():
        a["haz_rep"] = _haz_helyek(a["r"] + random.gauss(0, 1.5), ALLAMOK[kod][2])

    # harmadik pártok: néhány kerület a legerősebb bázisukon
    harmadik_hely = {p.id: int(round(HAZ * max(0.0, szav[p.id] - 2.0) / 100.0 * 0.4)) for p in harmadik}
    haz_rep = sum(a["haz_rep"] for a in allamok.values())
    haz_harmadik = sum(harmadik_hely.values())
    haz_dem = HAZ - haz_rep - haz_harmadik
    if haz_dem < 0:
        haz_rep += haz_dem
        haz_dem = 0

    eredmeny = {"ev": ev, "elnoki": elnoki, "allamok": allamok, "kilenges": m["kilenges"],
                "tenyezok": [dict(nev=t.nev, part=t.part, ertek=t.ertek, terulet=t.terulet) for t in hatasok]}

    if elnoki and rep and dem:
        hivatalban = next((p.short for p in parties if p.in_government), "REP")
        eredmeny["elnok"] = {"harmadik": h_jelolt.part if h_jelolt else None, "nepszavazat": m["nepszavazat"],
                             "jeloltek": {p: j.nev for p, j in jel.items() if j.nev}, "hivatalban": hivatalban}
        gyoztes(eredmeny)
    else:
        for a in allamok.values():
            a.pop("elnok"), a.pop("szaz")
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
                 share=m["nepszavazat"].get(p.short, round(szav[p.id], 1)), true=round(szav[p.id], 2), seats=sor_szerint.get(p.id, 0)) for p in parties]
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


def jelolt_nev(elnok: dict, part: str, nevek: Dict[str, str]) -> str:
    """„Név (Párt)”, vagy csak a párt, ha a jelöltet nem nevezték meg."""
    nev = (elnok.get("jeloltek") or {}).get(part)
    return f"{nev} ({nevek.get(part, part)})" if nev else nevek.get(part, part)


def elektor_sor(elnok: dict, nevek: Dict[str, str]) -> str:
    return ", ".join(f"{jelolt_nev(elnok, p, nevek)} {n}" for p, n in sorted(elnok["elektor"].items(), key=lambda x: -x[1]))


def osszefoglalo(adat: dict, nevek: Dict[str, str]) -> List[str]:
    """Rövid szöveges összefoglaló Discordra."""
    sorok = []
    e = adat.get("elnok")
    if e:
        gy = e["gyoztes"]
        ki = jelolt_nev(e, gy, nevek)
        if e.get("haz"):
            sorok.append(f"Elnökválasztás: egyik jelölt sem érte el a {tobbseg(e['elektor'])} elektort, a képviselőház "
                         f"**{ki}** jelöltet választotta elnökké. Elektorok: {elektor_sor(e, nevek)}.")
        else:
            sorok.append(f"Elnökválasztás: **{ki}** nyert. Elektorok: {elektor_sor(e, nevek)} "
                         f"({tobbseg(e['elektor'])} kellett, összesen {sum(e['elektor'].values())}).")
    szv = adat.get("szenatus_valasztas") or {}
    atbillent = [h for h in szv.get("helyek", []) if h["regi"] != h["uj"]]
    if szv.get("helyek"):
        sorok.append(f"Szenátus ({szv['osztaly']}. osztály, {len(szv['helyek'])} hely): "
                     + (", ".join(f"{ALLAMOK[h['allam']][0]} → {nevek.get(h['uj'], h['uj'])}" for h in atbillent)
                        if atbillent else "egyik hely sem cserélt gazdát") + ".")
    return sorok


async def haz_alapallapot(session: AsyncSession, country_id: int) -> None:
    """Ha még egy párt sem kapott képviselőházi helyet, az 1921-es összetétel (67. kongresszus) és az új államok 3 helye."""
    parties = list((await session.scalars(select(PoliticalParty).where(PoliticalParty.country_id == country_id))).all())
    if not parties or any((p.seats or 0) > 0 for p in parties):
        return
    alap = {"REP": 304, "DEM": 133, "SOC": 1}
    for p in parties:
        p.seats = alap.get(p.short, 0)

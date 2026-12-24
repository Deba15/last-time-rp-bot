"""Népszövetség: Tanács, Közgyűlés, panaszok, szankciók, kölcsönök, mandátumok, népszavazás.

A szervezet egy Organization sor (tag: NSZ), a tagok OrganizationMember sorok; a role mondja meg, ki ül a Tanácsban
('allando', 'valasztott', különben sima tag). Minden ügy egy NszUgy, a parancsok a cogs/nepszovetseg.py-ban vannak.

Szavazás: csak játékos vezette tag szavaz, a vitában érintett felek nem. Kvórum: a szavazásra jogosultak fele.
- Tanács: egyhangú (egyetlen nem is megbuktatja), legalább egy igennel.
- Közgyűlés: többség; felvételnél kétharmad.
Ha mindenki szavazott, az ügy lezárul, különben a következő olyan körzáráskor, amikor már legalább 20 órája nyitva van. Ha nincs jogosult szavazó, a GM dönt.
"""
from __future__ import annotations

import datetime
import json
import logging
import math
import os
import random
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import (BekesMegszallas, Country, Modifier, NszKolcson, NszSzankcio, NszUgy, RoundLog, State)
from simulation.utils import clamp
from utils.formatters import format_currency

logger = logging.getLogger(__name__)

TAG = "NSZ"
RANG_ID = 1583296315700416533     # a tagállamok vezetőinek Discord-rangja
CSATORNA_ID = 1583295174518247465  # a Közgyűlés csatornája: ide kerül minden szavazás
DEKRETUM_ID = 1583296173962174565  # a dekrétumok csatornája: ide az elfogadott határozatok kerülnek
TAGDIJ = 0.0005                   # a GDP ennyi része körönként
VALASZTOTT_HELYEK = 4
ALLANDO = ("ENG", "FRA", "ITA", "JAP")
KEZDO_VALASZTOTT = ("BEL", "BRA", "SPR", "CZE")
# tagállam -> belépés éve (történelmi); a létrehozáskor az addig belépettek kerülnek be
TAGOK = {**dict.fromkeys("ENG FRA ITA JAP BEL BOL BRA CHI CHL COL CUB CZE DEN ELS GRE GUA HAI HOL HON LIB NIC NOR PAN PAR "
                         "PER POL POR PRU ROM SIA SPR SWE SWI URG VEN YUG AST CAN NZL RAJ SAF "
                         "ALB AUS BUL COS FIN LUX".split(), 1920),
         "EST": 1921, "LAT": 1921, "LIT": 1921, "HUN": 1922, "ETH": 1923, "IRE": 1923, "DOM": 1924}
MANDATUMOK = set("SYR LEB IRQ PAL JOR TZN CMR TOG RWA".split())

SZINTEK = {0: "nincs szankció", 1: "elítélés", 2: "kereskedelmi embargó", 3: "teljes blokád"}
# fokozat -> (stabilitásvesztés évente, TRADE módosító, GROWTH módosító)
SZANKCIO = {1: (0.01, 0.0, 0.0), 2: (0.02, -0.02, -0.01), 3: (0.03, -0.03, -0.025)}

KOLCSON_MAX = 0.10        # a GDP ennyi részéig
KOLCSON_KINCSTAR = 0.05   # csak annak jár, akinek a kincstára a GDP ennyi részénél kisebb
KOLCSON_KAMAT = 0.03
KOLCSON_EVEK = 10
KOLCSON_HADUGY = 0.04     # az ellenőr ennyi hadügyi kiadást enged (GDP-arány)
TAG_STABILITAS = 0.005    # a szankció nélküli tagok évente ennyit kapnak, 60%-ig
KILEPES_STABILITAS = 0.03
SZAVAZASI_IDO = 20           # óra: a körzárás csak az ennél régebbi szavazást zárja le

TIPUSOK = {  # típus -> (név, testület)
    "panasz": ("Panasz", "tanacs"), "szankcio": ("Szankció", "tanacs"), "mandatum": ("Mandátum bekebelezése", "tanacs"),
    "nepszavazas": ("Népszavazás elrendelése", "tanacs"), "kolcson": ("Népszövetségi kölcsön", "kozgyules"),
    "felvetel": ("Felvétel", "kozgyules"), "kizaras": ("Kizárás", "tanacs"), "tanacstag": ("Tanácstag választása", "kozgyules"),
    "egyeb": ("Határozat", "kozgyules"),
}
TESTULET = {"tanacs": "Tanács", "kozgyules": "Közgyűlés"}
STATUSZ = {"szavazas": "szavazás alatt", "elfogadva": "elfogadva", "elutasitva": "elutasítva", "gm": "GM-döntésre vár",
           "felszolitva": "felszólítva, határidő fut", "nem_teljesult": "nem teljesítette, szankció él",
           "teljesult": "lezárva, teljesült", "gm_var": "népszavazás kész, a GM hajtja végre"}


# ---------------------------------------------------------------- tagság
async def szervezet(session: AsyncSession):
    from cogs.organizations import Organization
    return await session.scalar(select(Organization).where(Organization.tag == TAG, Organization.is_active.is_(True)))


async def tagsagok(session: AsyncSession) -> Dict[int, Any]:
    """country_id -> OrganizationMember. Üres, ha nincs Népszövetség."""
    from cogs.organizations import OrganizationMember
    org = await szervezet(session)
    if not org:
        return {}
    return {m.country_id: m for m in (await session.scalars(
        select(OrganizationMember).where(OrganizationMember.org_id == org.id))).all()}


async def letrehoz(session: AsyncSession, ev: int, kor: int) -> Tuple[Any, List[str]]:
    """Létrehozza a szervezetet, vagy a játékosok által már alapított Népszövetséget veszi át (a tagjai és a kasszája maradnak)."""
    from cogs.organizations import Organization, OrganizationMember
    from cogs.war import letezo_orszag_idk
    orszagok = {c.tag: c for c in (await session.scalars(select(Country))).all()}
    org = await szervezet(session)
    if not org:
        org = next((o for o in (await session.scalars(select(Organization).where(Organization.is_active.is_(True)))).all()
                    if "népszövets" in (o.name or "").lower()), None)
    if not org:
        org = Organization(tag=TAG, name="Népszövetség", org_type="global", leader_country_id=orszagok["ENG"].id,
                           dues_rate=TAGDIJ, treasury=0.0, is_active=True)
        session.add(org)
    org.tag, org.discord_role_id = TAG, RANG_ID
    org.description = "Genf. A Tanács a vitákról és szankciókról, a Közgyűlés a tagságról és kölcsönökről dönt."
    await session.flush()
    van = await tagsagok(session)
    elnek = await letezo_orszag_idk(session)
    ujak = []
    for tag, belepes in TAGOK.items():
        c = orszagok.get(tag)
        if c and c.id in elnek and belepes <= ev and c.id not in van:
            van[c.id] = OrganizationMember(org_id=org.id, country_id=c.id, role="member", joined_round=kor)
            session.add(van[c.id])
            ujak.append(c.name)
    if not any(m.role in ("allando", "valasztott") for m in van.values()):
        for tagok, szerep in ((ALLANDO, "allando"), (KEZDO_VALASZTOTT, "valasztott")):
            for tag in tagok:
                if tag in orszagok and orszagok[tag].id in van:
                    van[orszagok[tag].id].role = szerep
    await session.flush()
    return org, ujak


# ---------------------------------------------------------------- szavazás
async def jogosultak(session: AsyncSession, ugy: NszUgy) -> List[Country]:
    tagok = await tagsagok(session)
    idk = [i for i, m in tagok.items() if i not in (ugy.kizartak or [])
           and (ugy.testulet != "tanacs" or m.role in ("allando", "valasztott"))]
    if not idk:
        return []
    return list((await session.scalars(select(Country).where(
        Country.id.in_(idk), Country.discord_user_id.isnot(None), Country.status != "dissolved").order_by(Country.name))).all())


def szamol(ugy: NszUgy, jogosult: Set[int]) -> Tuple[int, int, int]:
    sz = [v for k, v in (ugy.szavazatok or {}).items() if int(k) in jogosult]
    return sz.count("i"), sz.count("n"), sz.count("t")


def eredmeny(ugy: NszUgy, jogosult: Set[int]) -> Tuple[bool, str]:
    igen, nem, tart = szamol(ugy, jogosult)
    kvorum = max(1, math.ceil(len(jogosult) / 2))
    allas = f"{igen} igen, {nem} nem, {tart} tartózkodás"
    if igen + nem + tart < kvorum:
        return False, f"{allas}; nem volt meg a kvórum ({kvorum})"
    if ugy.testulet == "tanacs":
        return igen > 0 and nem == 0, allas + ("; a Tanácsban egyhangúság kell" if nem else "")
    if ugy.tipus == "felvetel":
        return igen > 0 and igen >= 2 * nem, allas + "; kétharmad kell"
    return igen > nem, allas


async def ugy_nyit(session: AsyncSession, tipus: str, kor: int, cim: str, eloterjeszto: Optional[Country],
                   cel: Optional[Country] = None, kizartak: Optional[List[int]] = None, **mezok) -> NszUgy:
    ugy = NszUgy(tipus=tipus, testulet=TIPUSOK[tipus][1], eloterjeszto_id=eloterjeszto.id if eloterjeszto else None,
                 cel_id=cel.id if cel else None, cim=cim[:200], kor=kor, statusz="szavazas", szavazatok={},
                 kizartak=[i for i in (kizartak or []) if i], **mezok)
    session.add(ugy)
    await session.flush()
    if not await jogosultak(session, ugy):
        ugy.statusz = "gm"
    return ugy


async def nyitott_ugyek(session: AsyncSession) -> List[NszUgy]:
    return list((await session.scalars(select(NszUgy).where(NszUgy.statusz.in_(
        ("szavazas", "gm", "felszolitva", "nem_teljesult", "gm_var"))).order_by(NszUgy.id))).all())


async def lezar(session: AsyncSession, ugy: NszUgy, elfogadva: bool, allas: str, kor: int, evek: float = 1.0) -> str:
    """A szavazás lezárása és a határozat végrehajtása. A kihirdetendő szöveget adja vissza."""
    nev, _ = TIPUSOK[ugy.tipus]
    if not elfogadva:
        ugy.statusz = "elutasitva"
        szoveg = f"❌ **Elutasítva:** {ugy.cim} ({allas})."
    else:
        ugy.statusz = "elfogadva"
        szoveg = f"✅ **Elfogadva:** {ugy.cim} ({allas}).\n{await _vegrehajt(session, ugy, kor)}"
    kie = ugy.cel_id or ugy.eloterjeszto_id
    if kie:
        session.add(RoundLog(round_number=kor, country_id=kie, event_type="LEAGUE",
                             description=f"Népszövetség, {nev}: {szoveg.replace('**', '')}"[:900]))
    return szoveg


async def _vegrehajt(session: AsyncSession, ugy: NszUgy, kor: int) -> str:
    from cogs.organizations import OrganizationMember
    cel = await session.get(Country, ugy.cel_id) if ugy.cel_id else None
    tagok = await tagsagok(session)
    if ugy.tipus == "panasz":
        ugy.statusz, ugy.hatarido_kor = "felszolitva", kor + 1
        return (f"A Tanács felszólítja: **{cel.name}**. Ha a {kor + 1}. kör zárásáig nem teljesíti, "
                f"automatikus szankció jön ({SZINTEK[2 if ugy.war_id else 1]}).")
    if ugy.tipus == "szankcio":
        await szankcio_beallit(session, cel, int(ugy.ertek or 0), kor)
        return f"**{cel.name}**: {SZINTEK[int(ugy.ertek or 0)]}."
    if ugy.tipus == "kolcson":
        osszeg = float(ugy.ertek or 0.0)
        cel.treasury = float(cel.treasury or 0.0) + osszeg
        session.add(NszKolcson(country_id=cel.id, osszeg=osszeg, hatralek=osszeg, kezdet_kor=kor))
        await _ellenor(session, cel)
        return (f"**{cel.name}** megkapta a {format_currency(osszeg, cel.currency_symbol)} kölcsönt, {KOLCSON_EVEK} évre, évi "
                f"{KOLCSON_KAMAT * 100:.0f}% kamattal. A futamidő alatt az ellenőr legfeljebb a GDP {KOLCSON_HADUGY * 100:.0f}%-át "
                "engedi hadügyre, és az ország nem üzenhet hadat.")
    if ugy.tipus == "felvetel":
        if cel.id not in tagok:
            org = await szervezet(session)
            session.add(OrganizationMember(org_id=org.id, country_id=cel.id, role="member", joined_round=kor))
        return f"**{cel.name}** a Népszövetség tagja lett."
    if ugy.tipus == "kizaras":
        if cel.id in tagok:
            await session.delete(tagok[cel.id])
        return f"**{cel.name}** többé nem tag."
    if ugy.tipus == "tanacstag":
        regi = tagok.get(int(ugy.ertek)) if ugy.ertek else None
        if regi and regi.role == "valasztott":
            regi.role = "member"
        foglalt = sum(m.role == "valasztott" for m in tagok.values())
        if cel.id not in tagok or foglalt >= VALASZTOTT_HELYEK:
            return "A hely közben betelt, vagy az ország már nem tag, ezért nem lépett be a Tanácsba."
        if tagok[cel.id].role != "allando":
            tagok[cel.id].role = "valasztott"
        return f"**{cel.name}** a Tanács választott tagja lett."
    if ugy.tipus == "mandatum":
        return f"A mandátum ura bekebelezheti: **{cel.name}** (`/alattvalo annektal`)."
    if ugy.tipus == "nepszavazas":
        st = await session.get(State, ugy.state_id)
        igenylo = await session.get(Country, ugy.eloterjeszto_id)
        ugy.ertek = await nepszavazas_becsles(session, st, igenylo)
        ugy.statusz = "gm_var"
        return (f"**{st.name}** népe szavazott: {ugy.ertek:.1f}% {igenylo.name} mellett. "
                f"A GM hajtja végre: `/nepszovetseg gm_nepszavazas ugy:{ugy.id}`.")
    return "A határozat életbe lépett."


# ---------------------------------------------------------------- szankciók
async def szankciok(session: AsyncSession) -> Dict[int, NszSzankcio]:
    return {s.country_id: s for s in (await session.scalars(
        select(NszSzankcio).where(NszSzankcio.vege_kor.is_(None)))).all()}


async def szankcio_beallit(session: AsyncSession, c: Country, szint: int, kor: int, ugy_id: Optional[int] = None) -> None:
    regi = (await szankciok(session)).get(c.id)
    jel = f"[NSZ_SZANKCIO:{c.id}]"
    for m in (await session.scalars(select(Modifier).where(
            Modifier.country_id == c.id, Modifier.is_active.is_(True), Modifier.description.contains(jel)))).all():
        m.is_active = False
    if szint <= 0:
        if regi:
            regi.vege_kor = kor
        await session.flush()
        return
    if regi:
        regi.szint = szint
        regi.ugy_id = regi.ugy_id or ugy_id
    else:
        session.add(NszSzankcio(country_id=c.id, szint=szint, kezdet_kor=kor, ugy_id=ugy_id))
    _, trade, growth = SZANKCIO[szint]
    for tipus, ertek in (("TRADE", trade), ("GROWTH", growth)):
        if ertek:
            session.add(Modifier(country_id=c.id, name=f"Népszövetség: {SZINTEK[szint]}", modifier_type=tipus, value=ertek,
                                 description=f"{jel} {SZINTEK[szint]}", applied_round=kor, expires_round=None, is_active=True))
    await session.flush()


async def elo_szerzodesek(session: AsyncSession, szerzodesek: list) -> list:
    """Kiszűri a szankció vagy háború miatt szünetelő nyersanyag-szerződéseket (seller_id, buyer_id mezők)."""
    if not szerzodesek:
        return szerzodesek
    from simulation.piac import ellenfelek
    ellen = await ellenfelek(session)
    szerzodesek = [c for c in szerzodesek if (c.seller_id, c.buyer_id) not in ellen]
    sz = {i: s.szint for i, s in (await szankciok(session)).items() if s.szint >= 2}
    if not sz:
        return szerzodesek
    tagok = await tagsagok(session)
    return [c for c in szerzodesek if not _tiltott(sz, tagok, c.seller_id, c.buyer_id)]


def _tiltott(sz: Dict[int, int], tagok, a: int, b: int) -> bool:
    """Embargónál a tagállamokkal, teljes blokádnál senkivel sem kereskedhet."""
    return any(sz.get(x, 0) >= 3 or (sz.get(x, 0) == 2 and y in tagok) for x, y in ((a, b), (b, a)))


async def kereskedelem_tiltva(session: AsyncSession, a: int, b: int) -> bool:
    sz = {i: s.szint for i, s in (await szankciok(session)).items() if s.szint >= 2}
    return bool(sz) and _tiltott(sz, await tagsagok(session), a, b)


# ---------------------------------------------------------------- kölcsön
async def kolcson(session: AsyncSession, country_id: int) -> Optional[NszKolcson]:
    return await session.scalar(select(NszKolcson).where(NszKolcson.country_id == country_id, NszKolcson.hatralek > 0).limit(1))


def torleszto(k: NszKolcson, evek: float) -> Tuple[float, float]:
    """(tőke, kamat) erre a körre."""
    return min(float(k.hatralek), float(k.osszeg) / KOLCSON_EVEK * evek), float(k.hatralek) * KOLCSON_KAMAT * evek


async def _ellenor(session: AsyncSession, c: Country) -> None:
    from simulation.economy import get_or_create_economic_policy
    pol = await get_or_create_economic_policy(session, c.id)
    if float(pol.military_ratio or 0.0) > KOLCSON_HADUGY:
        pol.military_ratio = c.military_budget_ratio = KOLCSON_HADUGY


# ---------------------------------------------------------------- mandátum
async def mandatum_tiltja(session: AsyncSession, sub: Country, lord: Country) -> bool:
    """Tag a mandátumterületét csak a Tanács hozzájárulásával kebelezheti be."""
    if sub.tag not in MANDATUMOK or lord.id not in await tagsagok(session):
        return False
    return not await session.scalar(select(NszUgy.id).where(
        NszUgy.tipus == "mandatum", NszUgy.cel_id == sub.id, NszUgy.eloterjeszto_id == lord.id,
        NszUgy.statusz == "elfogadva").limit(1))


# ---------------------------------------------------------------- népszavazás
_ETNO: Optional[dict] = None


def _etnikumok(hid: int) -> Dict[str, float]:
    global _ETNO
    if _ETNO is None:
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "map", "ethno.json"),
                  encoding="utf-8") as f:
            _ETNO = json.load(f)
    h = str(hid)
    if h in _ETNO["m"]:
        return {k: float(v) for k, v in _ETNO["m"][h][0]}
    return {_ETNO["s"][h][0]: 100.0} if h in _ETNO["s"] else {}


async def _fo_etnikum(session: AsyncSession, c: Country) -> str:
    ossz: Dict[str, float] = {}
    for st in (await session.scalars(select(State).where(State.country_id == c.id))).all():
        for k, v in _etnikumok(st.hoi4_state_id).items():
            ossz[k] = ossz.get(k, 0.0) + v * float(st.current_population or st.base_population or 1)
    return max(ossz, key=ossz.get) if ossz else c.tag


async def nepszavazas_becsles(session: AsyncSession, st: State, igenylo: Country) -> float:
    """Az igénylőre szavazók aránya: a nemzetiségek, a két ország stabilitása és egy kis véletlen."""
    birtokos = await session.get(Country, st.country_id)
    etn = _etnikumok(st.hoi4_state_id)
    e1, e2 = await _fo_etnikum(session, igenylo), await _fo_etnikum(session, birtokos)
    if e1 == e2:
        alap = 50.0
    else:
        mellette, ellene = etn.get(e1, 0.0), etn.get(e2, 0.0)
        alap = mellette * 0.9 + ellene * 0.05 + max(0.0, 100.0 - mellette - ellene) * 0.35
    alap += (float(igenylo.stability or 0.5) - float(birtokos.stability or 0.5)) * 15
    return round(clamp(alap + random.gauss(0, 3.0), 1.0, 99.0), 1)


# ---------------------------------------------------------------- háború
async def haborus_ugy(session: AsyncSession, war, tamado: Country, vedo: Country, kor: int) -> Optional[NszUgy]:
    """Ha egy tag előzetes, elfogadott panasz nélkül üzen hadat, az ügy magától a Tanács elé kerül."""
    if tamado.id not in await tagsagok(session):
        return None
    jogos = await session.scalar(select(NszUgy.id).where(
        NszUgy.tipus == "panasz", NszUgy.eloterjeszto_id == tamado.id, NszUgy.cel_id == vedo.id,
        NszUgy.statusz.in_(("felszolitva", "nem_teljesult"))).limit(1))
    if jogos:
        return None
    return await ugy_nyit(session, "panasz", kor, f"{tamado.name} hadat üzent {vedo.name} országnak: fejezze be a háborút",
                          vedo, tamado, [tamado.id, vedo.id], war_id=war.id,
                          indoklas="A Népszövetség tagja előzetes panasz nélkül indított háborút.")


async def _teljesult(session: AsyncSession, ugy: NszUgy) -> bool:
    """Megszállásnál és háborúnál magától kiderül; más ügyben az előterjesztő vagy a GM jelzi (/nepszovetseg teljesult)."""
    if ugy.war_id:
        from cogs.war import War
        w = await session.get(War, ugy.war_id)
        return w is None or w.status != "active"
    if ugy.megszallas_id:
        m = await session.get(BekesMegszallas, ugy.megszallas_id)
        return m is None or m.vege_kor is not None
    return False


async def ugy_teljesult(session: AsyncSession, ugy: NszUgy, kor: int) -> str:
    """Az ügy lezárása; ha emiatt volt szankció, megszűnik."""
    cel = await session.get(Country, ugy.cel_id)
    ugy.statusz = "teljesult"
    sz = (await szankciok(session)).get(ugy.cel_id)
    vege = ""
    if sz and sz.ugy_id == ugy.id:
        await szankcio_beallit(session, cel, 0, kor)
        vege = " A szankciók megszűntek."
    session.add(RoundLog(round_number=kor, country_id=cel.id, event_type="LEAGUE",
                         description=f"Népszövetség: {cel.name} teljesítette a felszólítást ({ugy.cim}).{vege}"[:900]))
    return f"🕊️ **{cel.name}** teljesítette a felszólítást: {ugy.cim}.{vege}"


# ---------------------------------------------------------------- körzárás
async def process_nepszovetseg_round(session: AsyncSession, current_round: int, game_years: float = 1.0, **_: Any) -> None:
    """Hiba esetén a saját változásait visszavonja, a körzárás megy tovább."""
    try:
        async with session.begin_nested():
            await _kor(session, current_round, game_years)
    except Exception:
        logger.exception("Népszövetség: a körzárási rész kimaradt")


async def _kor(session: AsyncSession, kor: int, evek: float) -> None:
    # kölcsönök akkor is járnak, ha a szervezet közben megszűnt
    for k in (await session.scalars(select(NszKolcson).where(NszKolcson.hatralek > 0))).all():
        c = await session.get(Country, k.country_id)
        if not c or (c.status or "active") == "dissolved":
            k.hatralek = 0.0
            continue
        if k.kezdet_kor >= kor:
            continue
        await _ellenor(session, c)
        toke, kamat = torleszto(k, evek)
        fizet = min(max(0.0, float(c.treasury or 0.0)), toke + kamat)
        c.treasury = float(c.treasury or 0.0) - fizet
        k.hatralek = max(0.0, float(k.hatralek) + kamat - fizet)
        if k.hatralek < 1.0:
            k.hatralek = 0.0
        jo = fizet >= toke + kamat - 1.0
        session.add(RoundLog(round_number=kor, country_id=c.id, event_type="LEAGUE", description=(
            f"Népszövetségi kölcsön: {format_currency(fizet, c.currency_symbol)} törlesztés, hátra van "
            f"{format_currency(k.hatralek, c.currency_symbol)}." + ("" if jo else " A teljes részletre nem volt pénz."))))

    if not await szervezet(session):
        return
    for ugy in await nyitott_ugyek(session):
        if ugy.statusz == "szavazas":
            if ugy.nyitva and datetime.datetime.utcnow() - ugy.nyitva < datetime.timedelta(hours=SZAVAZASI_IDO):
                continue
            jog = {c.id for c in await jogosultak(session, ugy)}
            if not jog:
                ugy.statusz = "gm"
                continue
            ugy.ertesites = await lezar(session, ugy, *eredmeny(ugy, jog), kor, evek)
        elif ugy.statusz in ("felszolitva", "nem_teljesult"):
            if await _teljesult(session, ugy):
                ugy.ertesites = await ugy_teljesult(session, ugy, kor)
            elif ugy.statusz == "felszolitva" and kor >= (ugy.hatarido_kor or 0):
                cel = await session.get(Country, ugy.cel_id)
                szint = 2 if ugy.war_id else 1
                van = (await szankciok(session)).get(cel.id)
                await szankcio_beallit(session, cel, max(szint, van.szint if van else 0), kor, ugy.id)
                ugy.statusz = "nem_teljesult"
                ugy.ertesites = (f"⚠️ **{cel.name}** nem teljesítette a felszólítást ({ugy.cim}). Szankció: "
                                 f"**{SZINTEK[max(szint, van.szint if van else 0)]}**.")
                session.add(RoundLog(round_number=kor, country_id=cel.id, event_type="LEAGUE",
                                     description=ugy.ertesites.replace("**", "")[:900]))

    sz = await szankciok(session)
    for cid, s in sz.items():
        c = await session.get(Country, cid)
        if not c or (c.status or "active") == "dissolved":
            s.vege_kor = kor
            continue
        c.stability = clamp(float(c.stability or 0.5) - SZANKCIO[s.szint][0] * evek, 0.0, 1.0)
    for cid in await tagsagok(session):
        c = await session.get(Country, cid)
        if c and cid not in sz and float(c.stability or 0.0) < 0.6:
            c.stability = min(0.6, float(c.stability or 0.0) + TAG_STABILITAS * evek)

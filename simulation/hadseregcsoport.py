"""Hadseregcsoportok: az ország haderejét részekre osztjuk, és a részeket háborúk frontjaira küldjük.

Szabályok:
- Amíg egy országnak nincs hadseregcsoportja, minden a régi módon megy: a teljes haderő
  harcol minden háborúban (gépi országok, régi mentések).
- Ha van legalább egy csoportja, egy háborúban csak az oda kiküldött csoportok támadnak.
- A saját régió védelmében a frontra küldött csoportok mellett az otthon maradt erő
  (csoportba nem osztott alakulatok, otthon álló csoportok, tartalék, kiképzés alatt állók)
  is harcol, de csak fél erővel, mert minden front védelmét egyszerre adja.
- Otthonról bármikor kiküldhető, hazahívni is bármikor lehet. Egyik frontról a másikra viszont csak
  MASIK_FRONT_ORA órával az előző kiküldés után mehet, hogy egy sereg ne harcoljon egyszerre mindenhol.
"""
import datetime
import math
import random
from typing import Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Country, Hadseregcsoport, HadseregcsoportEgyseg

HELYORSEG_SZORZO = 0.5   # az otthoni erő ennyivel számít bele a védekezésbe
MAX_CSOPORT = 12
MASIK_FRONT_ORA = 3      # ennyi óra kell két különböző frontra küldés között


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
    """A békekonferencia alatt a seregek a fronton maradnak, mert a háború még folytatódhat."""
    from cogs.war import War
    return set((await session.scalars(select(War.id).where(War.status.in_(("active", "conference"))))).all())


async def masik_front_varakozas(session: AsyncSession, cs: Hadseregcsoport, haboru: int) -> int:
    """Hány perc múlva küldhető a csoport ebbe a háborúba. 0, ha most is: első kiküldés, ugyanaz a front,
    vagy az előző háborúja már véget ért."""
    if not cs.kikuldve_ido or cs.kikuldve_haboru == haboru or cs.kikuldve_haboru not in await _aktiv_haboruk(session):
        return 0
    eltelt = (datetime.datetime.utcnow() - cs.kikuldve_ido).total_seconds() / 60
    return max(0, math.ceil(MASIK_FRONT_ORA * 60 - eltelt))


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
    # a törlés menjen ki most: különben egy ugyanilyen kulcsú új sor beszúrása ütközne vele
    await session.flush()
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


# ---------------------------------------------------------------------------- alapbeosztás
# 1921-es hadsereg- és frontnevek a nagyobb országoknak; a többi „1. hadsereg”, „2. hadsereg”…
ALAP_NEVEK = {
    "FRA": ["Rajnai hadsereg", "Keleti hadsereg", "Levantei hadsereg", "Észak-afrikai hadsereg"],
    "ENG": ["Brit hazai erők", "Rajnai brit hadsereg", "Közel-keleti erők", "Indiai expedíciós erők"],
    "GER": ["1. csoportparancsnokság (Berlin)", "2. csoportparancsnokság (Kassel)"],
    "SOV": ["Nyugati front", "Délnyugati front", "Kaukázusi front", "Turkesztáni front"],
    "POL": ["Északkeleti front", "Délkeleti front", "Nyugati hadsereg"],
    "JAP": ["Kvantung hadsereg", "Koreai hadsereg", "Szibériai expedíciós hadsereg", "Hazai hadsereg"],
    "ITA": ["1. hadsereg", "2. hadsereg", "Líbiai gyarmati erők"],
    "USA": ["1. hadsereg", "2. hadsereg", "Fülöp-szigeteki hadosztály"],
    "TUR": ["Nyugati front", "Keleti front", "Déli front"],
    "GRE": ["Kis-ázsiai hadsereg", "Trákiai hadsereg"],
    "ROM": ["Erdélyi hadsereg", "Besszarábiai hadsereg"],
    "YUG": ["1. hadsereg", "2. hadsereg", "3. hadsereg"],
    "CZE": ["Szlovákiai haderő", "Csehországi haderő"],
    "HUN": ["Nemzeti Hadsereg"],
    "AUS": ["Szövetségi hadsereg"],
    "BUL": ["Bolgár hadsereg"],
    "SPR": ["Marokkói hadsereg", "Félszigeti hadsereg"],
    "CHI": ["Csili 1. hadsereg", "Csili 3. hadosztály (Vu Pej-fu)"],
    "FNG": ["Fengtieni hadsereg", "Mandzsúriai határőrség"],
    "UKR": ["Ukrán Vörös Hadsereg"],
    "FER": ["Néphadsereg"],
    "UNG": ["Ázsiai Lovashadosztály"],
    "TMB": ["Tambovi partizánhadsereg"],
    "MEX": ["Szövetségi hadsereg", "Északi hadosztály"],
    "RAJ": ["Északi parancsnokság", "Déli parancsnokság", "Keleti parancsnokság"],
}
FLOTTA_NEV = {"ENG": "Hazai flotta", "USA": "Atlanti flotta", "JAP": "Egyesített flotta", "FRA": "Földközi-tengeri flotta",
              "ITA": "Királyi flotta", "GER": "Reichsmarine", "SOV": "Balti flotta"}


def _csoportszam(szarazfoldi: int) -> int:
    if szarazfoldi < 8:
        return 1
    if szarazfoldi < 20:
        return 2
    if szarazfoldi < 40:
        return 3
    return 4


async def alap_beosztas(session: AsyncSession, country: Country) -> int:
    """Ha az országnak még nincs hadseregcsoportja, az aktív alakulatait csoportokba osztja:
    a szárazföldi és légi erőt 1–4 hadseregbe (méret szerint), a hadiflottát külön flottába.
    Minden csoport otthon áll. Visszaadja a létrehozott csoportok számát."""
    if await csoportok(session, country.id):
        return 0
    kesz = {k: v for k, v in (await _keszlet(session, country.id)).items() if v["aktiv"] > 0}
    if not kesz:
        return 0
    flotta = {k: v for k, v in kesz.items() if v["kat"] == "Haditengerészet"}
    sereg = {k: v for k, v in kesz.items() if v["kat"] != "Haditengerészet"}
    letrejott = 0
    if sereg:
        n = _csoportszam(sum(v["aktiv"] for v in sereg.values() if v["kat"] != "Légierő"))
        nevek = (ALAP_NEVEK.get(country.tag) or [])[:n]
        nevek += [f"{i}. hadsereg" for i in range(len(nevek) + 1, n + 1)]
        # ha kevesebb a név, mint a szükséges, kevesebb csoport lesz
        cs_lista = []
        for nev in nevek:
            c = Hadseregcsoport(country_id=country.id, nev=nev)
            session.add(c)
            cs_lista.append(c)
        await session.flush()
        for kulcs, v in sereg.items():
            alap, maradek = divmod(v["aktiv"], len(cs_lista))
            for i, c in enumerate(cs_lista):
                db = alap + (1 if i < maradek else 0)
                if db > 0:
                    session.add(HadseregcsoportEgyseg(csoport_id=c.id, kulcs=kulcs, darab=db))
        letrejott += len(cs_lista)
    if flotta:
        c = Hadseregcsoport(country_id=country.id, nev=FLOTTA_NEV.get(country.tag, "Hadiflotta"))
        session.add(c)
        await session.flush()
        for kulcs, v in flotta.items():
            session.add(HadseregcsoportEgyseg(csoport_id=c.id, kulcs=kulcs, darab=v["aktiv"]))
        letrejott += 1
    await session.flush()
    return letrejott


async def alap_beosztas_mind(session: AsyncSession) -> int:
    """Minden olyan ország, amelynek van aktív hadereje, de nincs csoportja, megkapja az alapbeosztást."""
    ossz = 0
    for c in (await session.scalars(select(Country))).all():
        ossz += await alap_beosztas(session, c)
    return ossz


async def egyszeri_potlas(session: AsyncSession) -> int:
    """Egyszer fut le adatbázisonként (jelző a game_states.config-ban): a már meglévő seregek
    alapból hadseregcsoportokba kerülnek. A katonai modul betöltésekor hívjuk."""
    from database.models import GameState
    gs = await session.scalar(select(GameState).limit(1))
    if not gs:
        return 0
    cfg = dict(gs.config or {})
    if cfg.get("alap_hadseregcsoportok"):
        return 0
    db = await alap_beosztas_mind(session)
    cfg["alap_hadseregcsoportok"] = True
    gs.config = cfg
    return db

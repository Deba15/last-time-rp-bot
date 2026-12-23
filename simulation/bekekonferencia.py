"""HOI4-szerű békekonferencia: a győztesek felváltva költik a pontjaikat követelésekre.

1 pont = a vesztes ország értékének (népesség és fejlettség) 1%-a. A pontkeret kapitulációnál 100,
megadásnál a háborús pontszám; a győztesek a harcban szerzett hozzájárulásuk arányában osztoznak rajta.
Amit senki nem követel, az visszakerül az eredeti tulajdonosához."""
from __future__ import annotations

import datetime
import json
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import Column, DateTime, Float, ForeignKey, Integer, String, Text, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Base, Country, GameState, RoundLog, State
from simulation.utils import clamp, nz

LEPESENKENT = 3              # ennyi követelés fér egy lépésbe, ha több győztes van
LEPES_ORA = 24               # ennyi idő után bármelyik győztes átugorhatja a késlekedőt
MIN_RESZ = 0.05              # ennél kisebb hozzájárulással nincs szék az asztalnál
SZORZO_SAJAT, SZORZO_TARS, SZORZO_SZABAD = 1.0, 1.25, 1.5   # én foglaltam el / szövetséges / senki
AR_BAB, AR_KORMANY, AR_LESZERELES, AR_JOVATETEL = 40.0, 15.0, 10.0, 8.0
JOVATETEL_LEPES, JOVATETEL_MAX, JOVATETEL_KOR = 0.10, 5, 8  # egy tétel a GDP 10%-a, 8 kör alatt
FEGYVERSZUNET_KOR = 2        # a béke után ennyi körig a két fél nem üzenhet egymásnak hadat

RENDSZER = {"democracy": "demokrácia", "communism": "kommunizmus", "authoritarian": "autoriter rendszer",
            "fascism": "fasizmus", "monarchy": "monarchia"}


class Bekekonferencia(Base):
    __tablename__ = "bekekonferenciak"

    id = Column(Integer, primary_key=True)
    war_id = Column(Integer, ForeignKey("wars.id"), index=True, nullable=False)
    vesztes_id = Column(Integer, ForeignKey("countries.id"), nullable=False)
    nyertes_oldal = Column(String, nullable=False)          # attacker / defender
    ok = Column(String, default="kapituláció")
    status = Column(String, default="nyitott", index=True)  # nyitott / lezart / megszakitva
    pontok = Column(Text, default="{}")                     # {ország_id: maradék pont}
    sorrend = Column(Text, default="[]")                    # [ország_id], a legtöbb pont elöl
    kesz = Column(Text, default="[]")                       # akik már nem kérnek többet
    tetelek = Column(Text, default="{}")                    # {kulcs: {nev, ar, tart}}
    kovetelesek = Column(Text, default="[]")                # [{k, ki, ar, lepes}]
    soros = Column(Integer, nullable=True)
    lepes = Column(Integer, default=1)
    lepes_kezdet = Column(DateTime, default=datetime.datetime.utcnow)
    keret = Column(Float, default=100.0)

    def olvas(self, mezo: str) -> Any:
        return json.loads(getattr(self, mezo) or "null")

    def ir(self, mezo: str, ertek: Any) -> None:
        setattr(self, mezo, json.dumps(ertek, ensure_ascii=False))


async def _kor(session: AsyncSession) -> int:
    gs = await session.scalar(select(GameState).limit(1))
    return gs.current_round if gs else 1


async def _oldalak(session: AsyncSession, war) -> Dict[int, str]:
    from cogs.war import WarParticipant
    return {p.country_id: p.side for p in (await session.scalars(
        select(WarParticipant).where(WarParticipant.war_id == war.id))).all()}


async def _elfoglalt(session: AsyncSession, war) -> List[Tuple[Any, State]]:
    """A háborúban gazdát cserélt régiók, amelyek most sem az eredeti tulajdonosnál vannak."""
    from cogs.war import StateOccupation
    sorok = (await session.execute(
        select(StateOccupation, State).join(State, State.id == StateOccupation.state_id)
        .where(StateOccupation.war_id == war.id, StateOccupation.is_captured == True))).all()
    oldal = await _oldalak(session, war)
    return [(o, s) for o, s in sorok if s.country_id != o.original_owner_id and s.country_id in oldal]


# ---------------------------------------------------------------------------
# Kapituláció
# ---------------------------------------------------------------------------

async def kapitulacio_allas(session: AsyncSession, war, orszag: Country) -> Tuple[float, float]:
    """(elvesztett rész, határ): az ország akkor adja meg magát, ha az első eléri a másodikat."""
    from simulation.megszallas import regio_suly
    veszett = sum(regio_suly(s) for o, s in await _elfoglalt(session, war) if o.original_owner_id == orszag.id)
    megvan = sum(regio_suly(s) for s in (await session.scalars(select(State).where(State.country_id == orszag.id))).all())
    hatar = 0.50 + 0.30 * clamp(float(nz(orszag.stability, 0.5)), 0.0, 1.0)
    if veszett <= 0:
        return 0.0, hatar
    return veszett / (veszett + megvan), hatar


async def kapitulacio_ellenorzes(session: AsyncSession, war) -> Optional[int]:
    """Csata után hívandó. Ha valamelyik fő hadviselő elérte a határt: konferencia nyílik (azonosítóval tér vissza)."""
    if war.status != "active":
        return None
    for cid, nyertes in ((war.defender_id, "attacker"), (war.attacker_id, "defender")):
        c = await session.get(Country, cid)
        arany, hatar = await kapitulacio_allas(session, war, c)
        if arany >= hatar:
            k = await megnyit(session, war, nyertes, 100.0, "kapituláció")
            return k.id if k else None
    return None


# ---------------------------------------------------------------------------
# Megnyitás
# ---------------------------------------------------------------------------

async def fuggetlensegi(session: AsyncSession, war, nyertes: Country, vesztes: Country) -> str:
    """Úr és alattvaló háborúja: a győztes alattvaló szabad, a vesztesnek nullázódik az autonómiája."""
    from simulation.subjects import release_subject
    if nyertes.overlord_id == vesztes.id:
        release_subject(nyertes)
        return f"\n🏳️ **{nyertes.name}** kivívta a függetlenségét, többé nem **{vesztes.name}** alattvalója."
    if vesztes.overlord_id == nyertes.id:
        vesztes.autonomy = 0.0
        return f"\n⛓️ **{vesztes.name}** függetlenségi kísérlete elbukott, **{nyertes.name}** alattvalója marad."
    return ""


async def megnyit(session: AsyncSession, war, nyertes_oldal: str, keret: float, ok: str) -> Optional[Bekekonferencia]:
    """Konferenciát nyit, a háború szünetel. None, ha az alattvaló veszített: ott nincs miről tárgyalni, a háború lezárul."""
    from cogs.war import WarParticipant
    from simulation.megszallas import regio_suly
    vesztes_id, nyertes_id = ((war.defender_id, war.attacker_id) if nyertes_oldal == "attacker"
                              else (war.attacker_id, war.defender_id))
    vesztes, vezeto = await session.get(Country, vesztes_id), await session.get(Country, nyertes_id)
    kor = await _kor(session)
    if vesztes.overlord_id == vezeto.id:
        await visszaad(session, war, kor)
        await fuggetlensegi(session, war, vezeto, vesztes)
        await lezar(session, war, kor, f"{vesztes.name} függetlenségi háborúja elbukott")
        return None

    resztvevok = (await session.scalars(select(WarParticipant).where(WarParticipant.war_id == war.id))).all()
    oldal = {p.country_id: p.side for p in resztvevok}
    elfoglalt = await _elfoglalt(session, war)

    # hozzájárulás: az alattvalóé az uráé
    suly: Dict[int, float] = {}
    for p in resztvevok:
        if p.side != nyertes_oldal:
            continue
        c = await session.get(Country, p.country_id)
        kie = c.overlord_id if c.overlord_id and oldal.get(c.overlord_id) == nyertes_oldal else c.id
        suly[kie] = suly.get(kie, 0.0) + float(p.hozzajarulas or 0.0)
    if sum(suly.values()) <= 0:        # a számláló bevezetése előtt kezdődött háború
        for o, s in elfoglalt:
            if s.country_id in suly:
                suly[s.country_id] += 15.0
    osszes = sum(suly.values())
    suly = {c: w for c, w in suly.items() if c == nyertes_id or (osszes > 0 and w / osszes >= MIN_RESZ)}
    suly[nyertes_id] = max(suly.get(nyertes_id, 0.0), 0.10 * osszes, 1.0)
    osszes = sum(suly.values())
    sorrend = sorted(suly, key=lambda c: (-suly[c], c != nyertes_id))
    pontok = {str(c): round(keret * suly[c] / osszes, 1) for c in sorrend}

    # követelhető tételek
    sajat = (await session.scalars(select(State).where(State.country_id == vesztes_id))).all()
    volt = [(o, s) for o, s in elfoglalt if oldal.get(o.original_owner_id) != nyertes_oldal
            and oldal.get(s.country_id) == nyertes_oldal]
    teljes = max(1.0, sum(regio_suly(s) for s in sajat)
                 + sum(regio_suly(s) for o, s in volt if o.original_owner_id == vesztes_id))
    tetelek: Dict[str, dict] = {}
    for tart, s, sajatja in sorted([(s.country_id, s, o.original_owner_id == vesztes_id) for o, s in volt]
                                   + [(None, s, True) for s in sajat], key=lambda x: (x[0] is None, -regio_suly(x[1]))):
        if tart is not None:
            t = await session.get(Country, tart)
            tart = t.overlord_id if t.overlord_id in suly else tart
        tetelek[f"r:{s.id}"] = {"nev": s.name, "ar": round(max(0.5, 100.0 * regio_suly(s) / teljes), 1), "tart": tart, "v": sajatja}
    tetelek["annex"] = {"nev": f"Teljes annektálás: {vesztes.name} minden szabad régiója", "ar": 0}
    if not vesztes.overlord_id:
        tetelek["bab"] = {"nev": f"{vesztes.name} bábállam lesz", "ar": AR_BAB}
        rendszer = (vezeto.government_type or "democracy").lower()
        if rendszer != (vesztes.government_type or "").lower():
            tetelek["korm"] = {"nev": f"Kormányváltás: {RENDSZER.get(rendszer, rendszer)}", "ar": AR_KORMANY, "uj": rendszer}
    for n in range(1, JOVATETEL_MAX + 1):
        tetelek[f"jov:{n}"] = {"nev": f"Jóvátétel: a GDP 10%-a, {JOVATETEL_KOR} kör alatt ({n}. rész)", "ar": AR_JOVATETEL}
    tetelek["lesz"] = {"nev": "Leszerelés (fegyverkorlátozás)", "ar": AR_LESZERELES}
    for a in (await session.scalars(select(Country).where(Country.overlord_id == vesztes_id, Country.status == "active"))).all():
        if a.id in suly:
            continue
        ar = clamp(60.0 * float(a.gdp or 0.0) / max(1.0, float(vesztes.gdp or 0.0)), 2.0, 25.0)
        tetelek[f"a:{a.id}"] = {"nev": f"Alattvaló átvétele: {a.name}", "ar": round(ar, 1)}

    war.status = "conference"
    k = Bekekonferencia(war_id=war.id, vesztes_id=vesztes_id, nyertes_oldal=nyertes_oldal, ok=ok, keret=keret,
                        soros=sorrend[0], lepes=1, lepes_kezdet=datetime.datetime.utcnow(), status="nyitott")
    for mezo, ertek in (("pontok", pontok), ("sorrend", sorrend), ("kesz", []), ("tetelek", tetelek), ("kovetelesek", [])):
        k.ir(mezo, ertek)
    session.add(k)
    session.add(RoundLog(round_number=kor, country_id=vesztes_id, event_type="PEACE_TREATY",
                         description=f"Békekonferencia nyílt ({war.name}): {vesztes.name}, {ok}"))
    await session.flush()
    return k


# ---------------------------------------------------------------------------
# Követelések
# ---------------------------------------------------------------------------

def annex_regiok(k: Bekekonferencia) -> List[str]:
    """A vesztes ország régiói, amelyeket külön még senki nem követelt."""
    foglalt = {x["k"] for x in k.olvas("kovetelesek")}
    return [x for x, t in k.olvas("tetelek").items() if t.get("v") and x not in foglalt]


def ar(k: Bekekonferencia, cid: int, kulcs: str) -> float:
    tetelek = k.olvas("tetelek")
    t = tetelek[kulcs]
    if kulcs == "annex":               # egyben felár nélkül: az egész ország legfeljebb 100 pont
        szabadok = annex_regiok(k)
        elvitt = sum(t["ar"] for x, t in tetelek.items() if t.get("v") and x not in szabadok)
        return round(max(0.5, min(100.0 - elvitt, sum(tetelek[x]["ar"] for x in szabadok))), 1)
    if not kulcs.startswith("r:"):
        return t["ar"]
    szorzo = SZORZO_SAJAT if t["tart"] == cid else SZORZO_TARS if t["tart"] else SZORZO_SZABAD
    return round(t["ar"] * szorzo, 1)


def szabad(k: Bekekonferencia) -> List[str]:
    """A még senki által nem követelt tételek; jóvátételből mindig csak a következő rész."""
    foglalt = {x["k"] for x in k.olvas("kovetelesek")}
    orszagnak = lambda x: x in ("bab", "korm", "lesz") or x.startswith("jov:")   # csak megmaradó országtól kérhető
    ki, jov = [], False
    for kulcs, t in k.olvas("tetelek").items():
        if "annex" in foglalt and (orszagnak(kulcs) or t.get("v")):
            continue
        if kulcs == "annex" and (any(map(orszagnak, foglalt)) or not annex_regiok(k)):
            continue
        if kulcs in foglalt or (kulcs.startswith("jov:") and jov):
            continue
        jov = jov or kulcs.startswith("jov:")
        ki.append(kulcs)
    return ki


def lepes_maradek(k: Bekekonferencia) -> int:
    """Hány követelés fér még a mostani lépésbe. Egyedül maradt győztesnek nincs korlát."""
    if len(set(k.olvas("sorrend")) - set(k.olvas("kesz"))) <= 1:
        return 25
    return LEPESENKENT - sum(1 for x in k.olvas("kovetelesek") if x["lepes"] == k.lepes)


def kovetel(k: Bekekonferencia, cid: int, kulcsok: List[str]) -> Optional[str]:
    """Hibaüzenetet ad, vagy None-t, ha minden kért tétel bekerült."""
    if k.status != "nyitott":
        return "Ez a konferencia már lezárult."
    if k.soros != cid:
        return "Most nem te következel."
    if len(kulcsok) > lepes_maradek(k):
        return f"Egy lépésben legfeljebb {LEPESENKENT} követelés fér, ebből {lepes_maradek(k)} maradt."
    pontok, lista, tetelek = k.olvas("pontok"), k.olvas("kovetelesek"), k.olvas("tetelek")
    eredeti = k.kovetelesek
    for kulcs in kulcsok:
        a = ar(k, cid, kulcs) if kulcs in tetelek else 0.0
        hiba = None
        if kulcs not in szabad(k):
            hiba = "Ezt a tételt már valaki megkapta."
        elif a > pontok[str(cid)] + 1e-6:
            hiba = f"Kevés a pontod: **{tetelek[kulcs]['nev']}** {a:g} pont, neked {pontok[str(cid)]:g} maradna rá."
        if hiba:
            k.kovetelesek = eredeti    # mindent vagy semmit
            return hiba
        pontok[str(cid)] = round(pontok[str(cid)] - a, 1)
        lista.append({"k": kulcs, "ki": cid, "ar": a, "lepes": k.lepes})
        k.ir("kovetelesek", lista)
    k.ir("pontok", pontok)
    return None


def visszavon(k: Bekekonferencia, cid: int) -> int:
    """A soron lévő ország visszaveszi a mostani lépésben beadott követeléseit."""
    if k.status != "nyitott" or k.soros != cid:
        return 0
    lista, pontok = k.olvas("kovetelesek"), k.olvas("pontok")
    vissza = [x for x in lista if x["lepes"] == k.lepes and x["ki"] == cid]
    pontok[str(cid)] = round(pontok[str(cid)] + sum(x["ar"] for x in vissza), 1)
    k.ir("kovetelesek", [x for x in lista if x not in vissza])
    k.ir("pontok", pontok)
    return len(vissza)


def lepes_vege(k: Bekekonferencia, vegleg: bool) -> bool:
    """A következő győztes jön. Igazat ad, ha mindenki végzett. Aki nem kért semmit, az végzett."""
    kesz, sorrend, cid = k.olvas("kesz"), k.olvas("sorrend"), k.soros
    kert = any(x["lepes"] == k.lepes and x["ki"] == cid for x in k.olvas("kovetelesek"))
    if vegleg or not kert or len(sorrend) == 1:
        kesz.append(cid)
    pontok = k.olvas("pontok")
    for c in sorrend:                  # akinek semmire nem telik, az is végzett
        if c not in kesz and not any(ar(k, c, x) <= pontok[str(c)] for x in szabad(k)):
            kesz.append(c)
    k.ir("kesz", kesz)
    k.lepes += 1
    k.lepes_kezdet = datetime.datetime.utcnow()
    hely = sorrend.index(cid)
    for c in sorrend[hely + 1:] + sorrend[:hely + 1]:
        if c not in kesz:
            k.soros = c
            return False
    k.soros = None
    return True


async def ai_lepes(session: AsyncSession, k: Bekekonferencia, cid: int) -> None:
    """Az AI előbb az általa elfoglalt, aztán a vele határos régiókat kéri, a maradékból jóvátételt."""
    from cogs.war import szomszedok
    sz = szomszedok()
    hely = {s.id: s.hoi4_state_id for s in (await session.scalars(select(State))).all()}
    fold = set((await session.scalars(select(State.hoi4_state_id).where(State.country_id == cid))).all())
    tetelek = k.olvas("tetelek")
    while lepes_maradek(k) > 0:
        pont = k.olvas("pontok")[str(cid)]
        fold |= {hely[int(x["k"][2:])] for x in k.olvas("kovetelesek") if x["ki"] == cid and x["k"].startswith("r:")}
        jo = [x for x in szabad(k) if x.startswith("r:") and ar(k, cid, x) <= pont]
        valaszt = max((x for x in jo if tetelek[x]["tart"] == cid), key=lambda x: tetelek[x]["ar"], default=None) \
            or max((x for x in jo if not tetelek[x]["tart"] and sz.get(hely[int(x[2:])], set()) & fold),
                   key=lambda x: tetelek[x]["ar"], default=None)
        if not valaszt:
            jov = sum(1 for x in k.olvas("kovetelesek") if x["k"].startswith("jov:"))
            valaszt = next((x for x in szabad(k) if x.startswith("jov:") and jov < 2 and ar(k, cid, x) <= pont), None)
        if not valaszt or kovetel(k, cid, [valaszt]):
            return


async def ai_kor(session: AsyncSession, k: Bekekonferencia) -> bool:
    """Addig lép az AI-országok helyett, amíg játékos nem következik. Igaz, ha mindenki végzett."""
    while k.soros is not None:
        c = await session.get(Country, k.soros)
        if c.discord_user_id:
            return False
        await ai_lepes(session, k, c.id)
        if lepes_vege(k, False):
            return True
    return True


# ---------------------------------------------------------------------------
# Lezárás
# ---------------------------------------------------------------------------

async def visszaad(session: AsyncSession, war, kor: int, kiveve: frozenset = frozenset()) -> int:
    """Az elfoglalt régiók visszakerülnek az eredeti tulajdonosukhoz."""
    from cogs.war import transfer_state_ownership
    n = 0
    for o, s in await _elfoglalt(session, war):
        if s.id in kiveve:
            continue
        await transfer_state_ownership(session, s, await session.get(Country, o.original_owner_id), kor,
                                       f"Békekötés ({war.name})")
        n += 1
    return n


async def lezar(session: AsyncSession, war, kor: int, leiras: str) -> None:
    """A háború vége: ostromok törlése, fegyverszünet, napló."""
    war.status = "ended"
    war.ended_round = kor
    await session.flush()
    await session.execute(text("DELETE FROM state_occupations WHERE war_id = :w AND is_captured = 0"), {"w": war.id})
    session.add(RoundLog(round_number=kor, country_id=war.attacker_id, event_type="PEACE_TREATY",
                         description=f"Békekötés ({war.name}): {leiras}"))


async def _kotelezettsegek(session: AsyncSession, war, kor: int, c: Country, lista: List[Tuple[str, int]],
                            rendszer: Optional[str]) -> List[str]:
    """Az ország vállalásai: [(fajta, a másik fél)], ahol a fajta bab / korm / lesz / jov."""
    from cogs.internal_affairs import sync_ideology_modifiers
    from cogs.military import get_or_create_profile
    from simulation.crisis import impose_war_reparation
    from simulation.subjects import make_subject
    from utils.formatters import format_currency
    sorok: List[str] = []
    jov: Dict[int, int] = {}
    for fajta, ki_id in lista:
        ki = await session.get(Country, ki_id)
        if fajta == "jov":
            jov[ki.id] = jov.get(ki.id, 0) + 1
        elif fajta == "bab":
            for a in (await session.scalars(select(Country).where(Country.overlord_id == c.id))).all():
                make_subject(a, ki, a.subject_type or "colony", float(a.autonomy or 0.0), a.tribute_rate)
            make_subject(c, ki, "puppet", autonomy=0.0)
            sorok.append(f"🔗 **{c.name}** **{ki.name}** bábállama lett.")
        elif fajta == "korm":
            c.government_type = rendszer
            c.ideology = None
            await sync_ideology_modifiers(session, c, kor)
            sorok.append(f"🏛️ **{c.name}** új államrendje: {RENDSZER.get(rendszer, rendszer)}.")
        elif fajta == "lesz":
            prof = await get_or_create_profile(session, c.id)
            prof.treaty_restricted = True
            prof.conscription_rate = min(float(prof.conscription_rate or 0.015), 0.015)
            sorok.append(f"📜 **{c.name}** hadserege békeszerződéses korlátozás alá került.")
    for cid, n in jov.items():
        ki = await session.get(Country, cid)
        rep = await impose_war_reparation(session, c.id, cid, float(c.gdp or 0.0) * JOVATETEL_LEPES * n,
                                          JOVATETEL_KOR, f"{war.name}, jóvátétel", kor)
        sorok.append(f"💸 **{c.name}** jóvátételt fizet **{ki.name}** részére: {format_currency(rep.per_round_amount)} körönként, {JOVATETEL_KOR} körig.")
    return sorok


async def vegrehajt(session: AsyncSession, k: Bekekonferencia) -> Dict[str, Any]:
    """Életbe lépteti a békeszerződést."""
    from cogs.military import MilitaryUnit, MilitaryVariant
    from cogs.war import War, finalize_country_dissolution, transfer_state_ownership
    from simulation.subjects import make_subject, release_subject

    war = await session.get(War, k.war_id)
    kor = await _kor(session)
    vesztes = await session.get(Country, k.vesztes_id)
    vezeto = await session.get(Country, war.attacker_id if k.nyertes_oldal == "attacker" else war.defender_id)
    oldal = await _oldalak(session, war)
    lista, tetelek = k.olvas("kovetelesek"), k.olvas("tetelek")
    regiok = {int(x["k"][2:]): x["ki"] for x in lista if x["k"].startswith("r:")}
    sorok: List[str] = []
    annektalo = next((x["ki"] for x in lista if x["k"] == "annex"), None)
    if annektalo:
        regiok.update({int(x[2:]): annektalo for x in annex_regiok(k)})
        sorok.append(f"🏴 **{(await session.get(Country, annektalo)).name}** annektálta **{vesztes.name}** területét.")

    vissza = await visszaad(session, war, kor, frozenset(regiok))
    for sid, ki in regiok.items():
        s = await session.get(State, sid)
        if s.country_id != ki and s.country_id in oldal:   # közben harmadik félhez került régióhoz nem nyúlunk
            await transfer_state_ownership(session, s, await session.get(Country, ki), kor, f"Békekonferencia ({war.name})")
    await session.flush()
    for ki in k.olvas("sorrend"):
        nevek = [tetelek[x["k"]]["nev"] for x in lista if x["ki"] == ki and x["k"].startswith("r:")]
        if nevek:
            c = await session.get(Country, ki)
            sorok.append(f"🗺️ **{c.name}** megkapja ({len(nevek)}): " + ", ".join(nevek[:12]) + (" és még más régiók" if len(nevek) > 12 else ""))
    if vissza:
        sorok.append(f"↩️ {vissza} nem követelt régió visszakerült az eredeti tulajdonosához.")

    for x in (x for x in lista if x["k"].startswith("a:")):
        a, ur = await session.get(Country, int(x["k"][2:])), await session.get(Country, x["ki"])
        if a and a.overlord_id == vesztes.id:
            make_subject(a, ur, a.subject_type or "colony", float(a.autonomy or 0.0), a.tribute_rate)
            sorok.append(f"🔗 **{a.name}** mostantól **{ur.name}** alattvalója.")
    sorok += [x for x in [(await fuggetlensegi(session, war, vezeto, vesztes)).strip()] if x]

    maradt = (await session.scalars(select(State.id).where(State.country_id == vesztes.id).limit(1))).first() is not None
    megszunt = not maradt
    if maradt:
        sorok += await _kotelezettsegek(session, war, kor, vesztes, [(x["k"].split(":")[0], x["ki"]) for x in lista],
                                        (tetelek.get("korm") or {}).get("uj"))
    else:
        szabadult = (await session.scalars(select(Country).where(Country.overlord_id == vesztes.id))).all()
        for a in szabadult:
            release_subject(a)
        if szabadult:
            sorok.append(f"🏳️ Uruk megszűnt, ezért független lett ({len(szabadult)}): " + ", ".join(a.name for a in szabadult[:12])
                         + (" és még mások" if len(szabadult) > 12 else "") + ".")
        for modell in (MilitaryUnit, MilitaryVariant):
            for u in (await session.scalars(select(modell).where(modell.country_id == vesztes.id))).all():
                u.active_count = u.reserve_count = u.training_count = 0
        legtobb = max(set(regiok.values()), key=list(regiok.values()).count) if regiok else vezeto.id
        vesztes.occupier_country_id = legtobb
        sorok.append(f"🏴 **{vesztes.name}** minden területét elvesztette.")
        if not vesztes.discord_user_id:
            await finalize_country_dissolution(session, vesztes, kor)

    k.status, k.soros = "lezart", None
    await lezar(session, war, kor, f"{vesztes.name} veszített, {len(lista)} követelés teljesült")
    return {"sorok": sorok or ["A győztesek nem kértek semmit."], "war": war.name, "vesztes_id": vesztes.id,
            "megszunt": megszunt, "uid": vesztes.discord_user_id, "uj_ur": vesztes.occupier_country_id if megszunt else None}


# ---------------------------------------------------------------------------
# Közös megegyezéses konferencia: nincs vesztes és nincs pont, a két fél csomagokat küld egymásnak.
# A tétel "ad" mezője mondja meg, ki vállalja; a "kovetelesek" itt a csomagban lévő kulcsok listája.
# ---------------------------------------------------------------------------

async def megnyit_kozos(session: AsyncSession, war, kezdo_id: int) -> Bekekonferencia:
    from simulation.megszallas import regio_suly
    oldal = await _oldalak(session, war)
    a, b = await session.get(Country, war.attacker_id), await session.get(Country, war.defender_id)
    elfoglalt = await _elfoglalt(session, war)
    cserelt = {s.id for _, s in elfoglalt}
    tetelek: Dict[str, dict] = {}
    for x, y, ellen in ((a, b, "defender"), (b, a, "attacker")):      # x vállalja, y kapja
        sajat = [s for s in (await session.scalars(select(State).where(State.country_id == x.id))).all() if s.id not in cserelt]
        volt = [(o, s) for o, s in elfoglalt if oldal.get(o.original_owner_id) not in (ellen, None) and oldal[s.country_id] == ellen]
        teljes = max(1.0, sum(map(regio_suly, sajat)) + sum(regio_suly(s) for o, s in volt if o.original_owner_id == x.id))
        for tart, s in sorted([(s.country_id, s) for _, s in volt] + [(None, s) for s in sajat],
                              key=lambda t: (t[0] is None, -regio_suly(t[1]))):
            kap = y.id
            if tart:                       # amit szövetséges foglalt el, az övé marad; az alattvalóé az uráé
                t = await session.get(Country, tart)
                kap = t.overlord_id if t.overlord_id and oldal.get(t.overlord_id) == ellen else t.id
            tetelek[f"r:{s.id}"] = {"nev": s.name, "ar": round(max(0.1, 100.0 * regio_suly(s) / teljes), 1), "tart": tart, "ad": x.id, "kap": kap}
        if y.overlord_id == x.id:
            tetelek[f"fug:{x.id}"] = {"nev": f"{y.name} független lesz", "ar": 20.0, "ad": x.id, "kap": y.id}
        if not x.overlord_id and y.overlord_id != x.id:
            tetelek[f"bab:{x.id}"] = {"nev": f"{x.name} bábállam lesz", "ar": AR_BAB, "ad": x.id, "kap": y.id}
        rendszer = (y.government_type or "democracy").lower()
        if rendszer != (x.government_type or "").lower():
            tetelek[f"korm:{x.id}"] = {"nev": f"Kormányváltás ({x.name}): {RENDSZER.get(rendszer, rendszer)}", "ar": AR_KORMANY,
                                       "ad": x.id, "kap": y.id, "uj": rendszer}
        for n in range(1, JOVATETEL_MAX + 1):
            tetelek[f"jov:{x.id}:{n}"] = {"nev": f"{x.name} jóvátétele: a GDP-je 10%-a, {JOVATETEL_KOR} kör alatt ({n}. rész)", "ar": AR_JOVATETEL,
                                          "ad": x.id, "kap": y.id}
        tetelek[f"lesz:{x.id}"] = {"nev": f"Leszerelés ({x.name}): fegyverkorlátozás", "ar": AR_LESZERELES, "ad": x.id, "kap": y.id}
        for c in (await session.scalars(select(Country).where(Country.overlord_id == x.id, Country.status == "active"))).all():
            if c.id != y.id and oldal.get(c.id) != ellen:
                ar_ = clamp(60.0 * float(c.gdp or 0.0) / max(1.0, float(x.gdp or 0.0)), 2.0, 25.0)
                tetelek[f"a:{c.id}"] = {"nev": f"Alattvaló átadása: {c.name}", "ar": round(ar_, 1), "ad": x.id, "kap": y.id}
    war.status = "conference"
    k = Bekekonferencia(war_id=war.id, vesztes_id=war.defender_id, nyertes_oldal="kozos", ok="közös megegyezés", keret=0.0,
                        soros=kezdo_id, lepes=1, lepes_kezdet=datetime.datetime.utcnow(), status="nyitott")
    for mezo, ertek in (("pontok", {}), ("sorrend", [a.id, b.id]), ("kesz", []), ("tetelek", tetelek), ("kovetelesek", [])):
        k.ir(mezo, ertek)
    session.add(k)
    session.add(RoundLog(round_number=await _kor(session), country_id=kezdo_id, event_type="PEACE_TREATY",
                         description=f"Béketárgyalás kezdődött ({war.name})"))
    await session.flush()
    return k


def kozos_szabad(tetelek: Dict[str, dict], csomag: List[str]) -> List[str]:
    """Ami még a csomagba tehető. Jóvátételből országonként csak a következő rész."""
    ki, jov = [], set()
    for x, t in tetelek.items():
        if x in csomag or (x.startswith("jov:") and t["ad"] in jov):
            continue
        if x.startswith("jov:"):
            jov.add(t["ad"])
        ki.append(x)
    return ki


def kozos_hiba(tetelek: Dict[str, dict], csomag: List[str]) -> Optional[str]:
    if sum(x.startswith("bab:") for x in csomag) > 1:
        return "A két ország nem lehet egymás bábállama."
    for cid in {t["ad"] for t in tetelek.values()}:
        ove = [x for x, t in tetelek.items() if x.startswith("r:") and t["ad"] == cid]
        if ove and all(x in csomag for x in ove):
            return "Legalább egy régiónak mindkét országnál maradnia kell. Teljes annektáláshoz megadás vagy kapituláció kell."
    return None


def kozos_kuld(k: Bekekonferencia, csomag: List[str], kinek: int) -> None:
    k.ir("kovetelesek", csomag)
    k.soros = kinek
    k.lepes += 1
    k.lepes_kezdet = datetime.datetime.utcnow()


async def ai_csomag(session: AsyncSession, k: Bekekonferencia, ai: Country) -> Tuple[bool, str]:
    """Az AI annyit enged, amennyire rosszul áll a háborúban; ha nyerésre áll, ő vár cserébe valamit."""
    from cogs.war import War
    war = await session.get(War, k.war_id)
    tetelek, csomag = k.olvas("tetelek"), k.olvas("kovetelesek")
    masik = await session.get(Country, next(c for c in k.olvas("sorrend") if c != ai.id))
    meret = clamp(float(masik.gdp or 1.0) / max(1.0, float(ai.gdp or 1.0)), 0.1, 3.0)
    ad = sum(tetelek[x]["ar"] for x in csomag if tetelek[x]["ad"] == ai.id)
    # csak a valódi ellenérték számít: a másik fél leszerelése vagy kormányváltása nem fizetség
    kap = sum(tetelek[x]["ar"] for x in csomag if tetelek[x]["ad"] != ai.id and x.split(":")[0] in ("r", "a", "jov")) * meret
    tamado = ai.id == war.attacker_id
    en, o = float(war.attacker_war_score or 0), float(war.defender_war_score or 0)
    en, o = (en, o) if tamado else (o, en)
    faradt = float((war.attacker_exhaustion if tamado else war.defender_exhaustion) or 0.0)
    arany, hatar = await kapitulacio_allas(session, war, ai)
    enged = 6.0 + 0.3 * (o - en) + 50.0 * arany / hatar + 10.0 * faradt
    if ad - kap <= enged:
        return True, ""
    if enged < 0:
        return False, "nyerésre áll, ezért cserébe többet vár"
    return False, "túl sokat kérsz tőle" if ad - kap > 2 * enged + 5 else "ez még kicsit sok neki"


async def vegrehajt_kozos(session: AsyncSession, k: Bekekonferencia) -> Dict[str, Any]:
    """Életbe lépteti az aláírt csomagot."""
    from cogs.war import War, transfer_state_ownership
    from simulation.subjects import make_subject, release_subject
    war = await session.get(War, k.war_id)
    kor, oldal = await _kor(session), await _oldalak(session, war)
    tetelek, csomag = k.olvas("tetelek"), k.olvas("kovetelesek")
    regiok = {int(x[2:]): tetelek[x]["kap"] for x in csomag if x.startswith("r:")}
    sorok: List[str] = []
    vissza = await visszaad(session, war, kor, frozenset(regiok))
    kapott: Dict[int, List[str]] = {}
    for sid, ki in regiok.items():
        s = await session.get(State, sid)
        if s.country_id not in oldal:      # közben harmadik félhez került
            continue
        if s.country_id != ki:
            await transfer_state_ownership(session, s, await session.get(Country, ki), kor, f"Békekonferencia ({war.name})")
        kapott.setdefault(ki, []).append(s.name)
    await session.flush()
    for ki, nevek in kapott.items():
        sorok.append(f"🗺️ **{(await session.get(Country, ki)).name}** megkapja ({len(nevek)}): " + ", ".join(nevek[:12])
                     + (" és még más régiók" if len(nevek) > 12 else ""))
    if vissza:
        sorok.append(f"↩️ {vissza} elfoglalt régió visszakerült az eredeti tulajdonosához.")
    for x in csomag:
        t = tetelek[x]
        if x.startswith("fug:"):
            c = await session.get(Country, t["kap"])
            if c.overlord_id == t["ad"]:
                release_subject(c)
                sorok.append(f"🏳️ **{c.name}** független lett.")
        elif x.startswith("a:"):
            c, ur = await session.get(Country, int(x[2:])), await session.get(Country, t["kap"])
            if c and c.overlord_id == t["ad"]:
                make_subject(c, ur, c.subject_type or "colony", float(c.autonomy or 0.0), c.tribute_rate)
                sorok.append(f"🔗 **{c.name}** mostantól **{ur.name}** alattvalója.")
    for cid in k.olvas("sorrend"):
        c = await session.get(Country, cid)
        lista = [(x.split(":")[0], tetelek[x]["kap"]) for x in csomag if tetelek[x]["ad"] == cid]
        sorok += await _kotelezettsegek(session, war, kor, c, lista, (tetelek.get(f"korm:{cid}") or {}).get("uj"))
    k.status, k.soros = "lezart", None
    await lezar(session, war, kor, f"közös megegyezés, {len(csomag)} feltétel")
    return {"sorok": sorok or ["Minden a háború előtti állapotba került."], "war": war.name}


async def ai_megadas(session: AsyncSession, war, ai: Country) -> Tuple[bool, str]:
    """Az AI vezette fél válasza, ha megadást követelnek tőle."""
    o = float((war.defender_war_score if ai.id == war.attacker_id else war.attacker_war_score) or 0)
    arany, hatar = await kapitulacio_allas(session, war, ai)
    return (o >= 75 or arany / hatar >= 0.8), "még nem adja meg magát. Tárgyalni a békekonferencia feltétellel lehet vele"

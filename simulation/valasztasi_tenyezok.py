"""Mi mozgatja a választókat: belső és külső tényezők, körönként.

Minden tényező két dolgot tehet:
- a kormánypártokat erősíti vagy gyengíti (kormany, százalékpont),
- egy-egy irányzat felé tereli a választókat (iranyzat): pl. jóvátétel -> nacionalisták, infláció -> szélsőségek.
A körzárás (elections.drift_support) ezekből számol; ugyanezt mutatja a /valasztas tenyezok és a weboldal.
"""
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import (BekesMegszallas, Country, Election, InternalAffair, NszKolcson, NszSzankcio, PoliticalParty,
                             RoundLog, State, Treaty)
from simulation.utils import clamp, nz

BELSO, KULSO = "belső", "külső"
KORMANY_HATAR = (-4.0, 2.5)      # egy körben ennyit változhat a kormány támogatottsága
IRANYZAT_HATAR = 3.0
VALASZTASI_EV = 1.4              # a választás körében jobban figyelnek az emberek
# az USA elnökválasztási modellje ezeket külön számolja (usa_valasztas.teljesitmeny)
USA_KULON = {"novekedes", "stabilitas", "inflacio", "vilaggazdasag", "belugy"}


@dataclass
class Hatas:
    kulcs: str
    nev: str
    oldal: str                                   # BELSO / KULSO
    kormany: float = 0.0
    iranyzat: Dict[str, float] = field(default_factory=dict)


@dataclass
class Vilag:
    """Az összes országhoz egyszer beolvasott közös adatok."""
    kor: int
    rendszer: Dict[int, str]
    haboru: Dict[int, list]                      # ország -> [(war, oldal)]
    terulet: Dict[str, List[int]]                # országkód -> [szerzett, vesztett] régiók ebben a körben
    jovatetel: Dict[int, List[float]]            # ország -> [fizet, kap] körönként
    megszallt: Dict[int, int]                    # ország -> idegen megszállás alatti régiók
    szankcio: Dict[int, int]
    kolcson: set
    szovetseg: Dict[int, int]
    szomszed: Dict[int, set]
    inflacio: Dict[int, float]
    fazis: str
    sulyossag: float
    jegyek: Dict[int, List[int]]
    veszrendelet: set


async def vilag(session: AsyncSession, kor: int) -> Vilag:
    from cogs.organizations import Organization, OrganizationMember
    from cogs.war import StateOccupation, War, WarParticipant, szomszedok
    from simulation.crisis import GlobalEconomyState, MonetaryState, WarReparation

    async def mind(q) -> list:
        return list((await session.scalars(q)).all())

    haboruk = {w.id: w for w in await mind(select(War).where((War.status == "active") | (War.ended_round == kor)))}
    haboru: Dict[int, list] = {}
    for p in await mind(select(WarParticipant).where(WarParticipant.war_id.in_(list(haboruk)))):
        haboru.setdefault(p.country_id, []).append((haboruk[p.war_id], p.side))

    terulet: Dict[str, List[int]] = {}
    veszrendelet, naplo = set(), await mind(select(RoundLog).where(
        RoundLog.round_number >= kor - 1, RoundLog.event_type.in_(("TERRITORY_CHANGE", "EMERGENCY_DECREE"))))
    for n in naplo:
        if n.event_type == "EMERGENCY_DECREE":
            veszrendelet.add(n.country_id)
        elif n.round_number == kor:
            m = re.search(r": (\S+) → (\S+) \(", n.description or "")
            if m:
                terulet.setdefault(m.group(2), [0, 0])[0] += 1
                terulet.setdefault(m.group(1), [0, 0])[1] += 1

    jovatetel: Dict[int, List[float]] = {}
    for r in await mind(select(WarReparation).where(WarReparation.is_active.is_(True))):
        jovatetel.setdefault(r.payer_id, [0.0, 0.0])[0] += float(r.per_round_amount or 0)
        jovatetel.setdefault(r.receiver_id, [0.0, 0.0])[1] += float(r.per_round_amount or 0)

    megszallt: Dict[int, int] = {}
    for m in await mind(select(BekesMegszallas).where(BekesMegszallas.vege_kor.is_(None))):
        megszallt[m.owner_id] = megszallt.get(m.owner_id, 0) + 1
    aktiv = [w.id for w in haboruk.values() if w.status == "active"]
    for o in await mind(select(StateOccupation).where(StateOccupation.war_id.in_(aktiv), StateOccupation.is_captured.is_(True))):
        if o.occupier_id != o.original_owner_id:
            megszallt[o.original_owner_id] = megszallt.get(o.original_owner_id, 0) + 1

    szovetseg: Dict[int, int] = {}
    for t in await mind(select(Treaty).where(Treaty.is_active.is_(True), Treaty.treaty_type == "alliance")):
        if t.expires_round is None or t.expires_round > kor:
            for i in (t.country_a_id, t.country_b_id):
                szovetseg[i] = szovetseg.get(i, 0) + 1
    paktumok = [o.id for o in await mind(select(Organization).where(
        Organization.is_active.is_(True), Organization.org_type == "military_alliance"))]
    tagok = await mind(select(OrganizationMember).where(OrganizationMember.org_id.in_(paktumok)))
    letszam: Dict[int, int] = {}
    for t in tagok:
        letszam[t.org_id] = letszam.get(t.org_id, 0) + 1
    for t in tagok:
        if letszam[t.org_id] > 1:   # az egyszemélyes paktum nem véd meg senkit
            szovetseg[t.country_id] = szovetseg.get(t.country_id, 0) + 1

    birtok = dict((await session.execute(select(State.hoi4_state_id, State.country_id).where(State.country_id.isnot(None)))).all())
    szomszed: Dict[int, set] = {}
    for regio, kik in szomszedok().items():
        a = birtok.get(regio)
        for m in kik:
            b = birtok.get(m)
            if a and b and a != b:
                szomszed.setdefault(a, set()).add(b)

    jegyek: Dict[int, List[int]] = {}
    for a in await mind(select(InternalAffair).where(          # a titkos ügyekről a választók nem tudnak
            InternalAffair.round_number == kor, InternalAffair.is_secret.is_(False),
            InternalAffair.status.in_(("approved", "partial")))):
        m = re.search(r"Osztályzat: ([+-]?\d)", a.gm_notes or "")
        if m:
            jegyek.setdefault(a.country_id, []).append(int(m.group(1)))

    glob = await session.scalar(select(GlobalEconomyState).limit(1))
    return Vilag(
        kor=kor, haboru=haboru, terulet=terulet, jovatetel=jovatetel, megszallt=megszallt, szovetseg=szovetseg,
        szomszed=szomszed, jegyek=jegyek, veszrendelet=veszrendelet,
        rendszer={i: (g or "").lower() for i, g in (await session.execute(select(Country.id, Country.government_type))).all()},
        szankcio={s.country_id: int(s.szint or 1) for s in await mind(select(NszSzankcio).where(NszSzankcio.vege_kor.is_(None)))},
        kolcson={k.country_id for k in await mind(select(NszKolcson).where(NszKolcson.hatralek > 0))},
        inflacio={m.country_id: float(m.inflation_rate or 0) for m in await mind(select(MonetaryState))},
        fazis=(glob.phase if glob else "") or "", sulyossag=float(glob.crisis_severity or 0) if glob else 0.0)


async def _ciklusok(session: AsyncSession, country: Country, vezeto: Optional[PoliticalParty]) -> int:
    """Hány egymást követő kihirdetett választás után maradt kormányon a mostani legnagyobb kormánypárt."""
    import json
    if vezeto is None:
        return 0
    n = 0
    for g in (await session.scalars(select(Election.government_json).where(
            Election.country_id == country.id, Election.status == "kihirdetve").order_by(Election.id.desc()).limit(6))).all():
        if vezeto.id not in json.loads(g or "[]"):
            break
        n += 1
    return n


async def tenyezok(session: AsyncSession, country: Country, parties: List[PoliticalParty], v: Vilag) -> List[Hatas]:
    """Az országra most ható tényezők, a legerősebb elöl."""
    ki: List[Hatas] = []

    def fel(kulcs: str, nev: str, oldal: str, kormany: float = 0.0, **iranyzat: float) -> None:
        irany = {k: round(x, 2) for k, x in iranyzat.items() if abs(x) >= 0.05}
        if abs(kormany) >= 0.05 or irany:
            ki.append(Hatas(kulcs, nev, oldal, round(kormany, 2), irany))

    def szaz(x: float, jegy: int = 0) -> str:
        return f"{x * 100:.{jegy}f}%".replace(".", ",")

    # a városi elégedetlenség a munkáspártokhoz, a vidéki a parasztpártokhoz megy
    varos = clamp(float(country.urbanization_rate or 0.3) / 0.6, 0.2, 1.0)
    kormanyon = [p for p in parties if p.in_government and not p.is_banned]
    gdp = max(1.0, float(country.gdp or 0))

    # ------------------------------------------------ belső
    nov = float(country.gdp_growth_rate or 0)
    baj = clamp((0.01 - nov) * 40, 0.0, 1.5)
    fel("novekedes", f"Gazdasági növekedés ({szaz(nov, 1)})", BELSO, clamp((nov - 0.025) * 40, -1.8, 1.0),
        szoc=baj * varos, komm=baj * varos * 0.8, agrar=baj * (1 - varos))
    stab = float(nz(country.stability, 0.5))
    felelem = clamp((0.40 - stab) * 5, 0.0, 1.5)
    fel("stabilitas", f"Stabilitás ({szaz(stab)})", BELSO, clamp((stab - 0.55) * 3.5, -1.4, 0.8), komm=felelem, szelso=felelem, nac=felelem * 0.6)
    corr = float(nz(country.corruption, 0.3))
    fel("korrupcio", f"Korrupció ({szaz(corr)})", BELSO, clamp((0.22 - corr) * 4, -1.5, 0.4))
    infl = v.inflacio.get(country.id, 0.0)
    if infl > 0.05:
        e = clamp((infl - 0.05) * 12, 0.1, 2.5)
        fel("inflacio", f"Infláció ({szaz(infl)})", BELSO, -e, komm=e * 0.6, szelso=e * 0.7, nac=e * 0.4, lib=-e * 0.3)
    ado = float(country.tax_rate or 0.25)
    if ado > 0.30:
        e = clamp((ado - 0.30) * 8, 0.0, 1.5)
        fel("ado", f"Magas adók ({szaz(ado)})", BELSO, -e, konz=e * 0.5, lib=e * 0.5, agrar=e * 0.3)
    elif ado < 0.22:
        fel("ado", f"Alacsony adók ({szaz(ado)})", BELSO, clamp((0.22 - ado) * 5, 0.0, 0.5))
    joleti = sum(float(x or 0) for x in (country.civil_budget_ratio, country.education_budget_ratio, country.healthcare_budget_ratio))
    if abs(joleti - 0.08) > 0.005:
        fel("joleti", f"Oktatás, egészségügy, közigazgatás (a GDP {szaz(joleti)}-a)", BELSO, clamp((joleti - 0.08) * 10, -0.8, 0.8),
            szoc=clamp((0.08 - joleti) * 8, 0.0, 0.6))
    jegyek = v.jegyek.get(country.id)
    if jegyek:
        fel("belugy", f"Belügyek ({len(jegyek)} elbírált ebben a körben)", BELSO, clamp(sum(jegyek) * 0.25, -1.5, 1.5))
    if country.id in v.veszrendelet:
        fel("veszrendelet", "Vészrendelet", BELSO, -0.6, szoc=0.3, lib=0.3)
    ciklus = await _ciklusok(session, country, max(kormanyon, key=lambda p: p.support or 0, default=None))
    fel("kopas", "Kormányzati kopás" + (f" ({ciklus} választás óta hatalmon)" if ciklus > 1 else ""), BELSO,
        -0.3 - 0.25 * clamp(ciklus - 1, 0, 3))
    if len(kormanyon) >= 3:
        fel("koalicio", f"Viták a {len(kormanyon)} párti koalícióban", BELSO, -0.25)

    # ------------------------------------------------ külső
    beke = False
    for w, oldal in v.haboru.get(country.id, []):
        if w.status != "active":
            beke = True
            continue
        tamado = oldal == "attacker"
        kimerult = float((w.attacker_exhaustion if tamado else w.defender_exhaustion) or 0)
        allas = (float(w.attacker_war_score or 0) - float(w.defender_war_score or 0)) / 100.0 * (1 if tamado else -1)
        if (w.started_round or 0) >= v.kor:
            fel("haboru", f"Háború kezdete: {w.name}", KULSO, (0.2 if tamado else 1.0) + clamp(allas, -1.0, 1.0),
                nac=0.6, konz=0.2, szoc=0.3 if tamado else 0.0)
        else:
            fel("haboru", f"Elhúzódó háború: {w.name}", KULSO, -0.8 - kimerult * 1.5 + clamp(allas * 1.5, -1.0, 1.2) + (0 if tamado else 0.3),
                szoc=0.4 + kimerult * 0.6, komm=0.3 + kimerult, nac=0.3)
    if beke:
        fel("beke", "Béke a háború után", KULSO, 0.5)
    szerzett, vesztett = v.terulet.get(country.tag, (0, 0))
    if szerzett > vesztett:
        n = szerzett - vesztett
        fel("terulet", f"Területszerzés ({n} régió)", KULSO, clamp(0.4 * n, 0.0, 1.5), nac=0.3)
    elif vesztett > szerzett:
        n = vesztett - szerzett
        e = clamp(0.6 * n, 0.0, 2.5)
        fel("terulet", f"Területvesztés ({n} régió)", KULSO, -e, nac=e * 0.7, szelso=e * 0.5, monar=e * 0.2)
    fizet, kap = v.jovatetel.get(country.id, (0.0, 0.0))
    if fizet > kap:
        e = clamp(0.3 + (fizet - kap) / gdp * 40, 0.3, 1.5)
        fel("jovatetel", "Jóvátételt fizet", KULSO, -e, nac=e * 0.7, szelso=e * 0.6)
    elif kap > fizet:
        fel("jovatetel", "Jóvátételt kap", KULSO, clamp((kap - fizet) / gdp * 40, 0.1, 0.5))
    megsz = v.megszallt.get(country.id, 0)
    if megsz:
        fel("megszallas", f"Idegen megszállás ({megsz} régió)", KULSO, -clamp(0.4 + 0.1 * megsz, 0.0, 1.0),
            nac=clamp(0.6 + 0.1 * megsz, 0.0, 1.2), szelso=0.4)
    szint = v.szankcio.get(country.id, 0)
    if szint:
        fel("szankcio", ("Népszövetségi elítélés", "Népszövetségi embargó", "Népszövetségi blokád")[min(szint, 3) - 1], KULSO,
            -0.4 * szint, nac=0.3 * szint)
    if country.id in v.kolcson:
        fel("kolcson", "Népszövetségi kölcsön és ellenőr", KULSO, 0.0, nac=0.3, lib=0.2)
    if country.overlord_id:
        fel("alavetett", "Idegen hatalomnak alárendelve", KULSO, -0.4, nac=0.6, regio=0.2, komm=0.2)
    if v.fazis == "depression":
        e = clamp(0.8 + v.sulyossag, 0.8, 2.0)
        fel("vilaggazdasag", "Világgazdasági válság", KULSO, -e, komm=e * 0.7, szelso=e * 0.7, szoc=e * 0.3 * varos, lib=-e * 0.4)
    elif v.fazis in ("boom", "overheated"):
        fel("vilaggazdasag", "Világgazdasági fellendülés", KULSO, 0.2)
    szov = v.szovetseg.get(country.id, 0)
    if szov:
        fel("szovetseg", f"Katonai szövetségek ({szov})", KULSO, clamp(0.15 * szov, 0.0, 0.45))
    korul = [v.rendszer.get(i) for i in v.szomszed.get(country.id, ())]
    if "communism" in korul:
        fel("voros_szomszed", "Kommunista szomszéd", KULSO, 0.0, komm=0.3 + (0.4 if stab < 0.45 else 0.0), konz=0.3, nac=0.2)
    if "fascism" in korul:
        fel("fasiszta_szomszed", "Fasiszta szomszéd", KULSO, 0.0, szelso=0.3 + (0.4 if stab < 0.45 else 0.0), szoc=0.3)

    if country.tag == "USA":
        ki = [h for h in ki if h.kulcs not in USA_KULON]
    return sorted(ki, key=lambda h: -(abs(h.kormany) + sum(abs(x) for x in h.iranyzat.values())))


def valtozas(parties: List[PoliticalParty], hatasok: List[Hatas], szorzo: float = 1.0) -> Dict[int, float]:
    """Pártonként a várható változás százalékpontban, véletlen nélkül."""
    elo = [p for p in parties if not p.is_banned]
    if len(elo) < 2:
        return {p.id: 0.0 for p in elo}
    sup = {p.id: max(0.0, float(p.support or 0)) for p in elo}
    gov = [p for p in elo if p.in_government]
    opp = [p for p in elo if not p.in_government]
    uj = dict(sup)
    if gov and opp:
        gsum, osum = sum(sup[p.id] for p in gov) or 1.0, sum(sup[p.id] for p in opp) or 1.0
        d = clamp(sum(h.kormany for h in hatasok), *KORMANY_HATAR) * szorzo
        # egy nagy többségű kormány alig tud tovább nőni, egy megtépázottnak marad a törzsbázisa
        d *= clamp((66 - gsum) / 30, 0.0, 1.0) if d > 0 else clamp(gsum / 40, 0.0, 1.0)
        for p in gov:
            uj[p.id] += d * sup[p.id] / gsum
        for p in opp:
            uj[p.id] -= d * sup[p.id] / osum
    irany: Dict[str, float] = {}
    for h in hatasok:
        for k, x in h.iranyzat.items():
            irany[k] = irany.get(k, 0.0) + x
    for p in elo:
        x = clamp(irany.get(p.ideology, 0.0), -IRANYZAT_HATAR, IRANYZAT_HATAR) * szorzo
        # a kis párt lassabban nő pontban mérve, a nagy párt a telítődés miatt
        uj[p.id] += x * (sup[p.id] / 20) ** 0.5 * clamp((60 - sup[p.id]) / 40, 0.0, 1.0)
    ossz = sum(max(0.3, x) for x in uj.values())
    alap = sum(sup.values()) or 1.0
    return {i: max(0.3, x) * 100 / ossz - sup[i] * 100 / alap for i, x in uj.items()}


def _pont(x: float) -> str:
    return f"{x:+.1f}".replace(".", ",").replace("-", "−")


def leiras(h: Hatas, parties: List[PoliticalParty]) -> str:
    """Pl. „Jóvátételt fizet: kormány −0,6 · erősíti: nacionalista” (csak az itt létező irányzatok)."""
    from simulation.elections import ideology_name
    van = {p.ideology for p in parties if not p.is_banned}
    reszek = [f"kormány {_pont(h.kormany)}"] if abs(h.kormany) >= 0.05 else []
    for szo, elojel in (("erősíti", 1), ("gyengíti", -1)):
        kik = [ideology_name(k) for k, x in sorted(h.iranyzat.items(), key=lambda t: -abs(t[1])) if x * elojel > 0 and k in van]
        if kik:
            reszek.append(f"{szo}: {', '.join(kik)}")
    return f"{h.nev}: {' · '.join(reszek)}" if reszek else ""


async def helyzet(session: AsyncSession, country: Country, parties: List[PoliticalParty], kor: int, valasztas: bool = False,
                  v: Optional[Vilag] = None):
    """(tényezők, várható változás pártonként): ezt mutatja a Discord és a weboldal."""
    h = await tenyezok(session, country, parties, v or await vilag(session, kor))
    return h, valtozas(parties, h, VALASZTASI_EV if valasztas else 1.0)

"""Választások: támogatottság-változás körönként, választás lebonyolítása, mandátumok, kormányalakítás.

A választás a körzáráskor fut le, ha eljött az éve. Az eredmény „jóváhagyásra vár” állapotba kerül:
a játékvezető kihirdetheti vagy átírhatja (/valasztas gm_jovahagy, weboldal). Ha a következő körzárásig
nem nyúl hozzá, a bot magától kihirdeti, hogy ne akadjon el a játék.
"""
from simulation.utils import nz
import json
import math
import random
from typing import Dict, List, Optional, Tuple

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import (Country, Election, ElectoralSystem, GameState, PoliticalParty, RoundLog)
from simulation.politika_1921 import IDEOLOGIES
from simulation.utils import clamp

NO_ELECTION_GOVS = {"communism", "fascism"}
PENDING = "jóváhagyásra vár"
ANNOUNCED = "kihirdetve"

# új demokráciában (államforma-váltás után) ezekkel a pártokkal indul a parlament
GENERIC_PARTIES = [
    ("KONZ", "Konzervatív Párt", "konz", 28), ("LIB", "Liberális Párt", "lib", 22),
    ("SZOC", "Szociáldemokrata Párt", "szoc", 24), ("AGR", "Parasztpárt", "agrar", 14),
    ("KER", "Keresztény Néppárt", "kersz", 8), ("KOMM", "Kommunista Párt", "komm", 4),
]


def ideology_name(key: str) -> str:
    return IDEOLOGIES.get(key, (key, 0, "#888"))[0]


def ideology_color(key: str) -> str:
    return IDEOLOGIES.get(key, ("", 0, "#888"))[2]


def ideology_pos(key: str) -> float:
    return IDEOLOGIES.get(key, ("", 0.0, ""))[1]


async def game_year(session: AsyncSession, round_number: Optional[int] = None) -> int:
    gs = await session.scalar(select(GameState).limit(1))
    if not gs:
        return 1921
    rnd = gs.current_round if round_number is None else round_number
    return int((gs.start_year or 1921) + int((rnd or 0) * float(gs.game_years_per_round or 1.0)))


async def get_system(session: AsyncSession, country_id: int) -> Optional[ElectoralSystem]:
    return await session.scalar(select(ElectoralSystem).where(ElectoralSystem.country_id == country_id))


async def get_parties(session: AsyncSession, country_id: int, include_banned: bool = True) -> List[PoliticalParty]:
    q = select(PoliticalParty).where(PoliticalParty.country_id == country_id)
    if not include_banned:
        q = q.where(PoliticalParty.is_banned == False)  # noqa: E712
    return list((await session.scalars(q.order_by(PoliticalParty.support.desc()))).all())


def elections_possible(country: Country, system: Optional[ElectoralSystem]) -> bool:
    return bool(system and system.has_elections and (country.government_type or "").lower() not in NO_ELECTION_GOVS)


def egypart(country: Country, system: Optional[ElectoralSystem], parties: List[PoliticalParty]) -> Optional[PoliticalParty]:
    """Az állampárt, ha az országban nincs versengő választás, és csak egy engedélyezett párt maradt."""
    live = [p for p in parties if not p.is_banned]
    return live[0] if len(live) == 1 and not elections_possible(country, system) else None


async def egypartrendszer(session: AsyncSession, country: Country, nev: str, rovidites: str, ideologia: str,
                          letszam: int, rendszer: str) -> PoliticalParty:
    """Egypártrendszer: a megadott párt (ha nincs, létrejön) kap minden helyet, a többit betiltja."""
    from cogs.internal_affairs import get_or_create_political_profile
    system = await get_system(session, country.id)
    if not system:
        system = ElectoralSystem(country_id=country.id)
        session.add(system)
    parties = await get_parties(session, country.id)
    part = next((p for p in parties if nev.lower() in ((p.name or "").lower(), (p.short or "").lower())), None)
    if not part:
        gs = await session.scalar(select(GameState).limit(1))
        part = PoliticalParty(country_id=country.id, short=rovidites, name=nev, ideology=ideologia,
                              founded_round=(gs.current_round if gs else 0) or 0)
        session.add(part)
    for p in parties:
        if p is not part:  # a támogatottságuk megmarad, demokráciában ezzel térhetnek vissza
            p.is_banned, p.in_government, p.seats = True, False, 0
    part.is_banned, part.in_government, part.support, part.seats = False, True, 100.0, letszam
    system.has_elections, system.next_election_year, system.early_kind = False, None, None
    system.regime, system.seats_total, system.rigging = rendszer, letszam, 0.0
    prof = await get_or_create_political_profile(session, country.id)
    prof.ruling_party = (part.short or part.name)[:80]
    await session.flush()
    return part


def normalize(parties: List[PoliticalParty]) -> None:
    """A nem betiltott pártok támogatottsága összesen 100%."""
    live = [p for p in parties if not p.is_banned]
    total = sum(max(0.0, p.support or 0.0) for p in live)
    if total <= 0:
        return
    for p in live:
        p.support = round(max(0.0, p.support or 0.0) * 100.0 / total, 2)


def shift_support(parties: List[PoliticalParty], target: PoliticalParty, gain: float) -> None:
    """A célpárt nyer gain pontot, a többiek a támogatottságuk arányában veszítenek."""
    others = [p for p in parties if p is not target and not p.is_banned]
    pool = sum(p.support or 0 for p in others)
    gain = min(gain, pool * 0.9)
    if gain <= 0 or pool <= 0:
        return
    for p in others:
        p.support = max(0.3, (p.support or 0) - gain * (p.support or 0) / pool)
    target.support = (target.support or 0) + gain
    normalize(parties)


# ------------------------------------------------------------------ mandátumok és kormány

def allocate_seats(shares: Dict[int, float], seats: int, system: str) -> Dict[int, int]:
    """Legnagyobb maradék módszer. Többségi rendszerben a nagy pártok túlreprezentáltak (egyéni kerületek)."""
    if not shares or seats <= 0:
        return {k: 0 for k in shares}
    power = 1.8 if system == "többségi" else 1.0
    w = {k: max(0.0, v) ** power for k, v in shares.items()}
    if system != "többségi":
        w = {k: (v if shares[k] >= 1.0 else 0.0) for k, v in w.items()}  # 1% alatt nincs mandátum
    tot = sum(w.values()) or 1.0
    quotas = {k: v * seats / tot for k, v in w.items()}
    out = {k: int(q) for k, q in quotas.items()}
    left = seats - sum(out.values())
    for k in sorted(quotas, key=lambda k: quotas[k] - out[k], reverse=True)[:left]:
        out[k] += 1
    return out


EXTREMES = {"komm", "szelso"}


def form_government(rows: List[dict], seats_total: int, previous: List[int]) -> List[int]:
    """Kormány: egypárti többség; különben a legnagyobb párt (ha korábban is kormányon volt, a régi
    koalíciójával együtt) annyi partnert vesz be, amennyi a többséghez kell, a lehető legszűkebb
    ideológiai sávban. Kommunisták és szélsőjobb csak a saját irányzatuk vezette kormányba lépnek be."""
    half = seats_total / 2.0
    rows = sorted([r for r in rows if r["seats"] > 0], key=lambda r: r["seats"], reverse=True)
    if not rows:
        return []
    lead = rows[0]
    if lead["seats"] > half:
        return [lead["party_id"]]
    coal = [lead]
    if lead["party_id"] in previous:
        coal += [r for r in rows[1:] if r["party_id"] in previous]

    def allowed(r):
        return r["ideology"] not in EXTREMES or r["ideology"] == lead["ideology"]

    rest = [r for r in rows if r not in coal and allowed(r)]
    while sum(r["seats"] for r in coal) <= half and rest:
        pos = [ideology_pos(r["ideology"]) for r in coal]

        def score(r):
            p = ideology_pos(r["ideology"])
            return (max(pos + [p]) - min(pos + [p])) - 2.0 * r["seats"] / seats_total
        rest.sort(key=score)
        coal.append(rest.pop(0))
    return [r["party_id"] for r in coal]


# ------------------------------------------------------------------ körönkénti változás

async def _countries_at_war(session: AsyncSession) -> set:
    try:
        rows = await session.execute(text(
            "SELECT wp.country_id FROM war_participants wp JOIN wars w ON w.id = wp.war_id WHERE w.status = 'active'"))
        return {r[0] for r in rows}
    except Exception:
        return set()


async def drift_support(session: AsyncSession, country: Country, parties: List[PoliticalParty], at_war: bool) -> None:
    """A kormánypártok lassan kopnak; jó kormányzással (stabilitás, alacsony korrupció) tarthatják magukat,
    háborúban és válságban gyorsabban veszítenek."""
    gov = [p for p in parties if p.in_government and not p.is_banned]
    opp = [p for p in parties if not p.in_government and not p.is_banned]
    if not gov or not opp:
        return
    stab = float(nz(country.stability, 0.5))
    corr = float(nz(country.corruption, 0.3))
    delta = (stab - 0.60) * 3.0 - (corr - 0.30) * 3.0 - (0.8 if at_war else 0.0) - 0.4
    delta = clamp(delta + random.gauss(0, 0.4), -3.0, 1.5)
    gsum = sum(p.support for p in gov) or 1.0
    osum = sum(p.support for p in opp) or 1.0
    for p in gov:
        p.support = max(0.3, p.support + delta * p.support / gsum)
    for p in opp:
        p.support = max(0.3, p.support - delta * p.support / osum + random.gauss(0, 0.25))
    normalize(parties)


# ------------------------------------------------------------------ választás

async def run_election(session: AsyncSession, country: Country, system: ElectoralSystem, year: int,
                       round_number: int) -> Election:
    parties = await get_parties(session, country.id, include_banned=False)
    rig = float(system.rigging or 0.0)
    gov_n = max(1, sum(1 for p in parties if p.in_government))
    true, raw = {}, {}
    for p in parties:
        sup = p.support or 0.0
        v = max(0.5 * sup, 0.1, sup + random.gauss(0, min(1.2, 0.3 + sup * 0.15) + sup * 0.04))
        true[p.id] = v
        raw[p.id] = v + (rig / gov_n if p.in_government and rig else 0.0)
    tot, ttot = sum(raw.values()) or 1.0, sum(true.values()) or 1.0
    shares = {k: v * 100.0 / tot for k, v in raw.items()}
    true = {k: v * 100.0 / ttot for k, v in true.items()}
    seats = allocate_seats(shares, int(system.seats_total or 100), system.system or "arányos")
    rows = [dict(party_id=p.id, short=p.short, name=p.name, ideology=p.ideology,
                 share=round(shares[p.id], 1), true=round(true[p.id], 2), seats=seats[p.id]) for p in parties]
    rows.sort(key=lambda r: (r["seats"], r["share"]), reverse=True)
    gov = form_government(rows, int(system.seats_total or 100), [p.id for p in parties if p.in_government])
    lit = float(country.literacy_rate or 0.5)
    turnout = clamp(0.40 + 0.35 * lit + 0.15 * float(nz(country.stability, 0.5)) + random.uniform(-0.04, 0.04), 0.25, 0.95)
    el = Election(country_id=country.id, round_number=round_number, year=year,
                  kind=system.early_kind or "rendes", status=PENDING, turnout=round(turnout, 3),
                  results_json=json.dumps(rows, ensure_ascii=False), government_json=json.dumps(gov))
    session.add(el)
    # amíg nincs kihirdetve, ne fusson le újra
    system.next_election_year = None
    return el


def parse_override(text_in: str, rows: List[dict]) -> List[dict]:
    """GM-felülírás: "EP:50, MSZDP:20" — a megadott pártok kapják ezeket, a többiek a maradékon osztoznak."""
    fixed = {}
    for part in (text_in or "").split(","):
        if ":" not in part:
            continue
        k, v = part.rsplit(":", 1)
        k = k.strip().lower()
        try:
            val = float(v.strip().replace("%", "").replace(",", "."))
        except ValueError:
            raise ValueError(f"Nem szám: {v.strip()}")
        match = [r for r in rows if r["short"].lower() == k or r["name"].lower() == k]
        if not match:
            raise ValueError(f"Nincs ilyen párt: {k}")
        fixed[match[0]["party_id"]] = val
    if sum(fixed.values()) > 100.0:
        raise ValueError("A megadott arányok összege több mint 100%.")
    rest = [r for r in rows if r["party_id"] not in fixed]
    rest_sum = sum(r["share"] for r in rest) or 1.0
    left = 100.0 - sum(fixed.values())
    for r in rows:
        r["share"] = round(fixed[r["party_id"]] if r["party_id"] in fixed else r["share"] * left / rest_sum, 1)
        r["true"] = r["share"]
    return rows


async def announce(session: AsyncSession, el: Election, approved_by: str, override: Optional[str] = None) -> Tuple[List[dict], List[int]]:
    """Kihirdetés: pártok támogatottsága és mandátumai, kormány, stabilitás, következő választás."""
    from cogs.internal_affairs import get_or_create_political_profile  # betöltési sorrend miatt itt

    country = await session.get(Country, el.country_id)
    system = await get_system(session, el.country_id)
    rows = json.loads(el.results_json or "[]")
    gov = json.loads(el.government_json or "[]")
    usa = country is not None and country.tag == "USA"
    if override:
        rows = parse_override(override, rows)
        seats = allocate_seats({r["party_id"]: r["share"] for r in rows}, int(system.seats_total or 100),
                               system.system or "arányos")
        for r in rows:
            r["seats"] = seats[r["party_id"]]
        rows.sort(key=lambda r: (r["seats"], r["share"]), reverse=True)
        if not usa:  # az USA-ban az elnök pártja kormányoz, nem a képviselőházi többség
            parties_prev = [p.id for p in await get_parties(session, el.country_id) if p.in_government]
            gov = form_government(rows, int(system.seats_total or 100), parties_prev)
    usa_adat = None
    if usa:
        from simulation.usa_valasztas import kihirdet
        usa_adat = await kihirdet(session, el)

    parties = {p.id: p for p in await get_parties(session, el.country_id)}
    old_gov = sorted(p.id for p in parties.values() if p.in_government)
    for p in parties.values():
        p.in_government = p.id in gov
        p.seats = 0
    for r in rows:
        p = parties.get(r["party_id"])
        if p:
            # a valódi támogatottság (az irányított választás kormánypárti többlete nélkül)
            p.support = r.get("true", r["share"])
            p.seats = r["seats"]
    normalize(list(parties.values()))

    total = int(system.seats_total or 100)
    gov_seats = sum(r["seats"] for r in rows if r["party_id"] in gov)
    prof = await get_or_create_political_profile(session, el.country_id)
    names = [parties[g].short or parties[g].name for g in gov if g in parties]
    prof.ruling_party = (" – ".join(names) or prof.ruling_party or "")[:80]
    prof.opposition_strength = clamp(1.0 - gov_seats / max(1, total), 0.05, 0.95)

    stab = 0.0
    if len(gov) == 1:
        stab += 0.02
    elif len(gov) >= 3:
        stab -= 0.02
    if sorted(gov) != old_gov:
        stab -= 0.02
    country.stability = clamp((nz(country.stability, 0.5)) + stab, 0.0, 1.0)

    system.last_election_year = el.year
    system.next_election_year = el.year + int(system.cycle_years or 4)
    if usa:  # páros években választanak, különben kimaradna az elnökválasztás
        system.next_election_year = el.year + (1 if el.year % 2 else 2)
    system.early_kind = None
    el.results_json = json.dumps(rows, ensure_ascii=False)
    el.government_json = json.dumps(gov)
    el.status = ANNOUNCED
    el.approved_by = approved_by
    winner = rows[0] if rows else None
    if usa_adat is not None:
        from simulation.usa_valasztas import osszefoglalo
        nevek = {p.short: p.name for p in parties.values()}
        leiras = f"{el.kind.capitalize()} {el.year}: " + " ".join(osszefoglalo(usa_adat, nevek)).replace("**", "")
        leiras += f" Képviselőház: " + ", ".join(f"{r['short']} {r['seats']}" for r in rows if r["seats"]) + "."
        session.add(RoundLog(round_number=el.round_number, country_id=el.country_id, event_type="ELECTION",
                             description=leiras[:900]))
    else:
        session.add(RoundLog(round_number=el.round_number, country_id=el.country_id, event_type="ELECTION",
                         description=(f"Választás {el.year}: " + (f"{winner['name']} {winner['share']:.1f}%, " if winner else "")
                                      + "kormány: " + (" – ".join(names) or "nincs"))))
    return rows, gov


async def process_elections_round(session: AsyncSession, current_round: int) -> List[Election]:
    """Körzáráskor: el nem bírált választások kihirdetése, támogatottság-változás, esedékes választások."""
    year = await game_year(session, current_round)
    for el in (await session.scalars(select(Election).where(Election.status == PENDING))).all():
        await announce(session, el, "automatikus (a GM nem bírálta el)")

    at_war = await _countries_at_war(session)
    new: List[Election] = []
    for system in (await session.scalars(select(ElectoralSystem))).all():
        country = await session.get(Country, system.country_id)
        if not country:
            continue
        gov_key = (country.government_type or "").lower()
        if gov_key == "democracy" and not system.has_elections:
            # államforma-váltás demokráciára: jövőre választás
            system.has_elections = True
            system.next_election_year = year + 1
            system.cycle_years = system.cycle_years or 4
            regi = await get_parties(session, country.id)
            if len(regi) > 1 and sum(not p.is_banned for p in regi) == 1:
                # az egypártrendszer vége: a betiltott pártok újra indulhatnak
                for p in regi:
                    p.is_banned = False
                normalize(regi)
                system.regime = "Demokratikus átmenet, többpártrendszer"
            if not regi:
                for short, name, ideo, sup in GENERIC_PARTIES:
                    session.add(PoliticalParty(country_id=country.id, short=short, name=name, ideology=ideo,
                                               support=sup, founded_round=current_round))
            continue
        if not elections_possible(country, system):
            continue
        parties = await get_parties(session, country.id)
        await drift_support(session, country, parties, country.id in at_war)
        if system.next_election_year and system.next_election_year <= year:
            if country.tag == "USA":
                from simulation.usa_valasztas import lebonyolit
                new.append(await lebonyolit(session, country, system, year, current_round))
            else:
                new.append(await run_election(session, country, system, year, current_round))
    return new


# ------------------------------------------------------------------ játékosműveletek

def campaign_gain(amount: float, gdp: float) -> float:
    """A GDP 0,2%-a kb. +1,7 pont; csökkenő hozam, legfeljebb +6 pont egy körben."""
    if amount <= 0 or gdp <= 0:
        return 0.0
    return min(6.0, 2.5 * math.log1p(amount / (gdp * 0.002)))

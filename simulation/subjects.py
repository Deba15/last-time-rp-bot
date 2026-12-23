"""Gyarmatok és bábállamok: adó az úrnak, autonómia, kiválás.

Egy ország akkor alattvaló, ha overlord_id ki van töltve. A típus ('colony' vagy
'puppet') a játékszabályokban kicsit eltér: a gyarmat többet fizet, lassabban nő az
autonómiája. 100-as autonómiánál az alattvaló béke útján kiválhat, előtte csak
függetlenségi háborúval.
"""
from simulation.utils import clamp, nz
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Country, RoundLog

SUBJECT_LABEL = {"colony": "gyarmat", "puppet": "báb"}
DEFAULT_TRIBUTE = {"colony": 0.15, "puppet": 0.10}
MAX_TRIBUTE = 0.50
# autonómia-növekedés körönként (év/kör szorzóval)
BASE_GROWTH = {"colony": 1.0, "puppet": 2.0}
CONTROL_EVENT = "SUBJECT_CONTROL"
CONTROL_DURATION = 5
CONTROL_DEP_CAP = 40.0
BASE_DEPENDENCY = {"colony": 30.0, "puppet": 10.0}


def subject_label(country: Country) -> str:
    return SUBJECT_LABEL.get(country.subject_type or "", "alattvaló")


async def subjects_of(session: AsyncSession, overlord_id: int) -> List[Country]:
    return list((await session.scalars(
        select(Country).where(Country.overlord_id == overlord_id, Country.status != "dissolved")
    )).all())


def make_subject(subject: Country, overlord: Country, kind: str, autonomy: float = 0.0,
                 tribute: Optional[float] = None) -> None:
    subject.overlord_id = overlord.id
    subject.subject_type = kind
    subject.autonomy = clamp(float(autonomy), 0.0, 100.0)
    subject.tribute_rate = DEFAULT_TRIBUTE.get(kind, 0.15) if tribute is None else clamp(tribute, 0.0, MAX_TRIBUTE)


def release_subject(subject: Country) -> None:
    subject.overlord_id = None
    subject.subject_type = None
    subject.autonomy = 0.0
    subject.tribute_rate = 0.0


def tribute_for_round(subject: Country, game_years: float) -> float:
    """Az alattvaló adóbevételének tribute_rate része, legfeljebb a kincstára."""
    revenue = float(subject.gdp or 0.0) * float(nz(subject.tax_rate, 0.2)) * game_years
    due = revenue * float(subject.tribute_rate or 0.0)
    return max(0.0, min(due, float(subject.treasury or 0.0)))


async def active_control_bonus(session: AsyncSession, subject_id: int, overlord_id: int,
                                 current_round: int) -> float:
    """Aktív befolyásolási függőségi bónusz egy adott alattvaló-úr párra."""
    rows = (await session.scalars(
        select(RoundLog).where(RoundLog.event_type == CONTROL_EVENT, RoundLog.country_id == subject_id)
    )).all()
    total = 0.0
    for r in rows:
        d = r.data
        if isinstance(d, dict) and d.get("overlord_id") == overlord_id and d.get("expires_round", 0) > current_round:
            total += float(nz(d.get("dep_bonus"), 0.0))
    return clamp(total, 0.0, CONTROL_DEP_CAP)


async def active_control_bonuses_map(session: AsyncSession, current_round: int) -> Dict[Tuple[int, int], float]:
    """Egyetlen DB-lekérdezés a körszimulációhoz: {(subject_id, overlord_id): clamped_bonus}."""
    rows = (await session.scalars(
        select(RoundLog).where(RoundLog.event_type == CONTROL_EVENT)
    )).all()
    totals: Dict[Tuple[int, int], float] = {}
    for r in rows:
        d = r.data
        if isinstance(d, dict) and d.get("expires_round", 0) > current_round and d.get("overlord_id") is not None:
            key = (r.country_id, int(d["overlord_id"]))
            totals[key] = totals.get(key, 0.0) + float(nz(d.get("dep_bonus"), 0.0))
    return {k: clamp(v, 0.0, CONTROL_DEP_CAP) for k, v in totals.items()}


def dependency_score(subject: Country, overlord: Country, control_bonus: float = 0.0) -> float:
    """Az alattvaló függősége az úrtól (0–100)."""
    base = BASE_DEPENDENCY.get(subject.subject_type or "", 20.0)
    ratio = float(nz(subject.gdp, 0.0)) / max(float(nz(overlord.gdp, 1.0)), 1.0)
    size_dep = 25.0 * (1.0 - min(1.0, ratio * 3.0))  # kis alattvaló erősen függ
    tax = float(nz(subject.tribute_rate, 0.0))
    tax_dep = 5.0 if tax <= 0.10 else (-10.0 if tax >= 0.25 else 0.0)
    return clamp(base + size_dep + tax_dep + float(nz(control_bonus, 0.0)), 0.0, 100.0)


def autonomy_growth(subject: Country, overlord: Country, overlord_at_war: bool, game_years: float,
                    control_bonus: float = 0.0) -> float:
    """Körönkénti autonómia-változás. Nagy adó, gyenge úr, erős alattvaló gyorsítja; a függőség visszahúzza."""
    g = BASE_GROWTH.get(subject.subject_type or "", 1.5)
    g += float(nz(subject.tribute_rate, 0.0)) * 6.0          # 15% adó: +0.9
    g += (0.5 - float(nz(overlord.stability, 0.5))) * 4.0     # instabil úr gyorsít
    if overlord_at_war:
        g += 1.0
    ratio = float(nz(subject.gdp, 0.0)) / max(float(nz(overlord.gdp, 1.0)), 1.0)
    g += min(3.0, ratio * 6.0)                              # az úrhoz mérten nagy gazdaság
    dep_pull = (dependency_score(subject, overlord, control_bonus) / 100.0) * 2.8
    g -= dep_pull
    return g * game_years


async def process_subjects_round(session: AsyncSession, current_round: int, game_years: float = 1.0,
                                 **_: Any) -> Dict[str, Any]:
    from cogs.war import War, WarParticipant  # körkörös import elkerülése

    subs = (await session.scalars(select(Country).where(Country.overlord_id.isnot(None)))).all()
    at_war = set((await session.scalars(
        select(WarParticipant.country_id).join(War, War.id == WarParticipant.war_id).where(War.status == "active")
    )).all())
    bonuses = await active_control_bonuses_map(session, current_round)
    report: Dict[str, Any] = {}
    for sub in subs:
        lord = await session.get(Country, sub.overlord_id)
        if not lord or (lord.status or "active") == "dissolved" or sub.status == "dissolved":
            release_subject(sub)
            session.add(RoundLog(round_number=current_round, country_id=sub.id, event_type="SUBJECT_RELEASED",
                                 description=f"{sub.name} függetlenné vált, mert a hűbérura megszűnt."))
            continue
        paid = tribute_for_round(sub, game_years)
        sub.treasury = float(nz(sub.treasury, 0.0)) - paid
        lord.treasury = float(nz(lord.treasury, 0.0)) + paid
        bonus = bonuses.get((sub.id, lord.id), 0.0)
        before = float(nz(sub.autonomy, 0.0))
        sub.autonomy = clamp(before + autonomy_growth(sub, lord, lord.id in at_war, game_years, bonus), 0.0, 100.0)
        dep = dependency_score(sub, lord, bonus)
        if before < 100.0 <= sub.autonomy:
            session.add(RoundLog(round_number=current_round, country_id=sub.id, event_type="SUBJECT_AUTONOMY",
                                 description=f"{sub.name} autonómiája elérte a 100-at: béke útján is kiválhat "
                                             f"{lord.name} fennhatósága alól (/alattvalo fuggetlenseg)."))
        report[sub.tag] = {
            "tribute": round(paid, 2),
            "autonomy": round(sub.autonomy, 1),
            "dependency": round(dep, 1),
            "overlord": lord.tag,
        }
    return report

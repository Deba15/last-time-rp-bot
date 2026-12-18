"""Gyarmatok és bábállamok: adó az úrnak, autonómia, kiválás.

Egy ország akkor alattvaló, ha overlord_id ki van töltve. A típus ('colony' vagy
'puppet') a játékszabályokban kicsit eltér: a gyarmat többet fizet, lassabban nő az
autonómiája. 100-as autonómiánál az alattvaló béke útján kiválhat, előtte csak
függetlenségi háborúval.
"""
from simulation.utils import nz
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Country, RoundLog
from simulation.utils import clamp

SUBJECT_LABEL = {"colony": "gyarmat", "puppet": "báb"}
DEFAULT_TRIBUTE = {"colony": 0.15, "puppet": 0.10}
MAX_TRIBUTE = 0.50
# autonómia-növekedés körönként (év/kör szorzóval)
BASE_GROWTH = {"colony": 1.0, "puppet": 2.0}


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


def autonomy_growth(subject: Country, overlord: Country, overlord_at_war: bool, game_years: float) -> float:
    """Körönkénti autonómia-változás. Nagy adó, gyenge úr, erős alattvaló gyorsítja."""
    g = BASE_GROWTH.get(subject.subject_type or "", 1.5)
    g += float(subject.tribute_rate or 0.0) * 6.0          # 15% adó: +0.9
    g += (0.5 - float(nz(overlord.stability, 0.5))) * 4.0     # instabil úr gyorsít
    if overlord_at_war:
        g += 1.0
    ratio = float(subject.gdp or 0.0) / max(float(overlord.gdp or 1.0), 1.0)
    g += min(3.0, ratio * 6.0)                              # az úrhoz mérten nagy gazdaság
    return g * game_years


async def process_subjects_round(session: AsyncSession, current_round: int, game_years: float = 1.0,
                                 **_: Any) -> Dict[str, Any]:
    from cogs.war import War, WarParticipant  # körkörös import elkerülése

    subs = (await session.scalars(select(Country).where(Country.overlord_id.isnot(None)))).all()
    at_war = set((await session.scalars(
        select(WarParticipant.country_id).join(War, War.id == WarParticipant.war_id).where(War.status == "active")
    )).all())
    report: Dict[str, Any] = {}
    for sub in subs:
        lord = await session.get(Country, sub.overlord_id)
        if not lord or (lord.status or "active") == "dissolved" or sub.status == "dissolved":
            release_subject(sub)
            session.add(RoundLog(round_number=current_round, country_id=sub.id, event_type="SUBJECT_RELEASED",
                                 description=f"{sub.name} függetlenné vált, mert a hűbérura megszűnt."))
            continue
        paid = tribute_for_round(sub, game_years)
        sub.treasury = float(sub.treasury or 0.0) - paid
        lord.treasury = float(lord.treasury or 0.0) + paid
        before = float(sub.autonomy or 0.0)
        sub.autonomy = clamp(before + autonomy_growth(sub, lord, lord.id in at_war, game_years), 0.0, 100.0)
        if before < 100.0 <= sub.autonomy:
            session.add(RoundLog(round_number=current_round, country_id=sub.id, event_type="SUBJECT_AUTONOMY",
                                 description=f"{sub.name} autonómiája elérte a 100-at: béke útján is kiválhat "
                                             f"{lord.name} fennhatósága alól (/alattvalo fuggetlenseg)."))
        report[sub.tag] = {"tribute": round(paid, 2), "autonomy": round(sub.autonomy, 1), "overlord": lord.tag}
    return report

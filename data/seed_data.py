import math
from typing import List, Optional
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from database.models import Country, State, Sector, DemographicGroup
from simulation.constants import SECTOR_DEFINITIONS


async def ensure_country_sectors(
    session: AsyncSession,
    country: Country,
    avg_development: Optional[float] = None,
) -> List[Sector]:
    """Idempotently ensures the 8 standard sectors exist for a country without creating duplicates."""
    existing_rows = (
        await session.scalars(
            select(Sector).where(Sector.country_id == country.id).order_by(Sector.id.asc())
        )
    ).all()

    by_name: dict[str, Sector] = {}
    for sec in existing_rows:
        if sec.name not in by_name:
            by_name[sec.name] = sec
        else:
            await session.delete(sec)

    if avg_development is None:
        avg_development = float(country.infrastructure_level or country.technology_level or 4.0)

    dev_factor = min(1.0, max(0.0, avg_development / 10.0))
    gdp_base = max(1_000_000.0, float(country.gdp or 1_000_000.0))
    tax_rate = float(country.tax_rate or 0.25)

    for sector_name, definitions in SECTOR_DEFINITIONS.items():
        if sector_name in by_name:
            continue
        weight_dev = definitions.get("gdp_weight_developed", 0.1)
        weight_undev = definitions.get("gdp_weight_developing", 0.1)
        actual_weight = weight_undev + (weight_dev - weight_undev) * dev_factor

        sector = Sector(
            country_id=country.id,
            name=sector_name,
            output=round(gdp_base * actual_weight, 2),
            employment=round(actual_weight, 4),
            efficiency=round(0.3 + dev_factor * 0.4, 2),
            growth_rate=0.02,
            tax_contribution=round(gdp_base * actual_weight * tax_rate, 2),
        )
        session.add(sector)
        by_name[sector_name] = sector

    await session.flush()
    return list(by_name.values())


class CountryInitializer:
    """Idempotent initializer for newly claimed countries."""

    async def initialize_country(self, country: Country, session: AsyncSession) -> None:
        """Set up a country with realistic starting values without duplicating existing sectors or demographics."""
        states = list(country.states) if getattr(country, "states", None) else []
        if not states:
            states = (
                await session.scalars(select(State).where(State.country_id == country.id))
            ).all()

        total_pop = sum(int(state.current_population or state.base_population or 0) for state in states)

        if states:
            avg_dev = sum(float(state.development_level or 3.0) for state in states) / len(states)
            avg_infra = sum(float(getattr(state, "infrastructure", 3.0) or 3.0) for state in states) / len(states)
        else:
            avg_dev = 5.0
            avg_infra = 3.0

        # Csak akkor sz?moljuk ?jra az alap?rt?keket, ha m?g nem futott le a HOI4Importer
        if (country.gdp or 0.0) <= 0.0:
            if total_pop > 0:
                country.total_population = total_pop
            gdp_per_capita = self._estimate_gdp_per_capita(avg_dev)
            estimated_gdp = max(1_000_000.0, (country.total_population or 500_000) * gdp_per_capita)
            country.gdp = round(estimated_gdp, 2)
            country.treasury = round(estimated_gdp * 0.10, 2)
            country.national_debt = round(estimated_gdp * 0.25, 2)
            country.technology_level = round(avg_dev, 2)
            country.infrastructure_level = round(avg_infra, 2)
            country.literacy_rate = min(0.99, max(0.20, avg_dev / 10.0))
            country.urbanization_rate = min(0.95, max(0.10, avg_dev / 10.0 * 0.85))
        elif (country.total_population or 0) <= 0 and total_pop > 0:
            country.total_population = total_pop

        country.is_active = True

        await self._create_sectors(country, avg_dev, session)

        for state in states:
            await self._create_demographic_groups(state, avg_dev, session)

        await session.flush()

    def _estimate_gdp_per_capita(self, avg_development: float) -> float:
        """Map development level (0-10) to GDP per capita using interpolation."""
        dev_map = {
            0: 500.0, 1: 1000.0, 2: 2500.0, 3: 5000.0, 4: 10000.0,
            5: 15000.0, 6: 25000.0, 7: 35000.0, 8: 45000.0, 9: 55000.0, 10: 70000.0,
        }

        lower_idx = max(0, min(9, math.floor(avg_development)))
        upper_idx = lower_idx + 1

        if avg_development <= 0:
            return dev_map[0]
        if avg_development >= 10:
            return dev_map[10]

        lower_val = dev_map[lower_idx]
        upper_val = dev_map[upper_idx]
        fraction = avg_development - lower_idx

        return lower_val + (upper_val - lower_val) * fraction

    async def _create_sectors(self, country: Country, avg_development: float, session: AsyncSession) -> List[Sector]:
        """Idempotently ensure the 8 sectors exist for the country."""
        return await ensure_country_sectors(session, country, avg_development=avg_development)

    async def _create_demographic_groups(
        self, state: State, country_dev: float, session: AsyncSession
    ) -> Optional[DemographicGroup]:
        """Create a default demographic group for each state only if none exists yet."""
        existing_id = await session.scalar(
            select(DemographicGroup.id).where(DemographicGroup.state_id == state.id).limit(1)
        )
        if existing_id is not None:
            return None

        dev_factor = min(1.0, max(0.0, country_dev / 10.0))
        pop = int(state.current_population or state.base_population or 0)

        pct_0_14 = 0.40 - (0.20 * dev_factor)
        pct_15_24 = 0.18 - (0.04 * dev_factor)
        pct_25_54 = 0.30 + (0.05 * dev_factor)
        pct_55_64 = 0.07 + (0.05 * dev_factor)
        pct_65plus = 1.0 - pct_0_14 - pct_15_24 - pct_25_54 - pct_55_64

        birth_rate = 0.04 - (0.025 * dev_factor)
        death_rate = 0.02 - (0.012 * dev_factor)

        group = DemographicGroup(
            state_id=state.id,
            ethnicity="default",
            religion="default",
            language="default",
            age_0_14=int(pop * pct_0_14),
            age_15_24=int(pop * pct_15_24),
            age_25_54=int(pop * pct_25_54),
            age_55_64=int(pop * pct_55_64),
            age_65_plus=int(pop * pct_65plus),
            birth_rate=birth_rate,
            death_rate=death_rate,
            migration_rate=0.0,
        )
        session.add(group)
        return group

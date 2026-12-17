"""
Demographic simulation engine with logistic population growth.
"""
from typing import Dict, Any, List
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from database.models import Country, State, DemographicGroup, Province
from simulation.constants import STATE_CATEGORY_BASE_POPULATION, TERRAIN_CAPACITY_MULTIPLIER
from simulation.utils import logistic_growth, calculate_terrain_multiplier

AGE_GROUPS = [
    (0, 14),    # Children
    (15, 29),   # Young Adults
    (30, 44),   # Adults
    (45, 59),   # Middle Age
    (60, 100)   # Seniors
]


def get_carrying_capacity(state: State, terrain_mult: float = 1.0, tech_level: float = 3.0) -> int:
    """Max population based on state category, infrastructure, technology, and terrain."""
    base_pop = max(
        int(state.base_population or 0),
        STATE_CATEGORY_BASE_POPULATION.get(state.category, 500_000),
    )

    infra = getattr(state, 'infrastructure', None)
    if infra is None:
        infra = getattr(state, 'development_level', 3.0) or 3.0
    infra_mult = 1.25 + (float(infra) * 0.12)
    tech_mult = 1.0 + (float(tech_level) * 0.08)
    effective_terrain = 0.65 + (terrain_mult * 0.35)

    return int(base_pop * infra_mult * tech_mult * effective_terrain)


async def get_terrain_capacity_multiplier(state: State, session: AsyncSession) -> float:
    """Average terrain capacity from provinces in the state using calculate_terrain_multiplier."""
    stmt = select(Province).where(Province.state_id == state.id)
    provinces = list((await session.execute(stmt)).scalars().all())
    if not provinces:
        return 1.0
    return max(0.1, calculate_terrain_multiplier(provinces, TERRAIN_CAPACITY_MULTIPLIER))


async def simulate_state_demographics(state: State, game_years: float, session: AsyncSession, country: Country = None) -> Dict[str, Any]:
    """Full demographic simulation for one state, using DemographicGroup cohorts if present."""
    target_country = country or state.country
    tech_level = target_country.technology_level if target_country and target_country.technology_level is not None else 3.0

    terrain_mult = await get_terrain_capacity_multiplier(state, session)
    capacity = get_carrying_capacity(state, terrain_mult, tech_level=tech_level)
    current_pop = state.current_population or 1

    health_ratio = getattr(target_country, 'healthcare_budget_ratio', 0.03) if target_country else 0.03
    health_factor = max(0.6, 1.0 - (health_ratio or 0.03) * 5.0)

    groups = getattr(state, 'demographic_groups', None) or []
    if groups:
        total_change = 0
        total_births = 0
        total_deaths = 0
        if current_pop <= capacity * 0.90:
            capacity_damp = 1.0
        elif current_pop < capacity * 1.35:
            ratio = (current_pop - capacity * 0.90) / max(1.0, capacity * 0.45)
            capacity_damp = max(0.45, 1.0 - ratio * 0.55)
        else:
            capacity_damp = 0.45

        for grp in groups:
            res = calculate_aging(grp, game_years, health_factor=health_factor, tech_level=tech_level, capacity_damp=capacity_damp)
            total_change += res['total_change']
            total_births += res['births']
            total_deaths += res['deaths']
        return {
            'total_change': int(total_change),
            'births': int(total_births),
            'deaths': int(total_deaths),
            'migration': 0,
        }

    growth_rate = 0.012 + (tech_level * 0.0005)
    pop_change = logistic_growth(current_pop, capacity, growth_rate, game_years)
    pop_change = max(min(pop_change, current_pop * 0.1), -current_pop * 0.1)

    return {
        'total_change': int(pop_change),
        'births': int(max(pop_change * 1.5, 0)),
        'deaths': int(max(pop_change * 0.5, 0)),
        'migration': 0
    }


async def simulate_country_demographics(country: Country, game_years: float, session: AsyncSession) -> Dict[str, Any]:
    """Aggregate all states."""
    total_change = 0
    states = country.states if hasattr(country, 'states') else []

    state_results = {}
    for state in states:
        res = await simulate_state_demographics(state, game_years, session, country=country)
        state_results[state.id] = res
        total_change += res['total_change']

    return {
        'total_change': total_change,
        'state_results': state_results
    }


def apply_population_changes(state: State, changes: Dict[str, Any], session: AsyncSession) -> None:
    """Apply to DB models."""
    state.current_population = (state.current_population or 0) + changes.get('total_change', 0)
    if state.current_population < 0:
        state.current_population = 0


def calculate_aging(
    group: DemographicGroup,
    game_years: float,
    health_factor: float = 1.0,
    tech_level: float = 3.0,
    capacity_damp: float = 1.0,
) -> Dict[str, Any]:
    """Age progression between cohorts plus births and tech/health-adjusted deaths."""
    c0 = group.age_0_14 or 0
    c1 = group.age_15_24 or 0
    c2 = group.age_25_54 or 0
    c3 = group.age_55_64 or 0
    c4 = group.age_65_plus or 0
    total_pop = c0 + c1 + c2 + c3 + c4
    if total_pop <= 0 or game_years <= 0:
        return {'total_change': 0, 'births': 0, 'deaths': 0}

    # Cohort aging transitions
    adv_0_1 = int(c0 * min(1.0, game_years / 15.0))
    adv_1_2 = int(c1 * min(1.0, game_years / 10.0))
    adv_2_3 = int(c2 * min(1.0, game_years / 30.0))
    adv_3_4 = int(c3 * min(1.0, game_years / 10.0))

    c0 = c0 - adv_0_1
    c1 = c1 + adv_0_1 - adv_1_2
    c2 = c2 + adv_1_2 - adv_2_3
    c3 = c3 + adv_2_3 - adv_3_4
    c4 = c4 + adv_3_4

    # Births & deaths
    births = int(total_pop * (group.birth_rate or 0.015) * game_years * capacity_damp)
    tech_mod = max(0.5, 1.0 - (tech_level * 0.04))
    eff_death_rate = (group.death_rate or 0.008) * health_factor * tech_mod
    deaths = int(total_pop * eff_death_rate * game_years)

    # Apply deaths primarily to older cohorts
    rem_deaths = deaths
    for attr_idx, val in enumerate([c4, c3, c2, c1, c0]):
        take = min(val, rem_deaths)
        if attr_idx == 0:
            c4 -= take
        elif attr_idx == 1:
            c3 -= take
        elif attr_idx == 2:
            c2 -= take
        elif attr_idx == 3:
            c1 -= take
        else:
            c0 -= take
        rem_deaths -= take

    c0 += births

    group.age_0_14 = max(0, c0)
    group.age_15_24 = max(0, c1)
    group.age_25_54 = max(0, c2)
    group.age_55_64 = max(0, c3)
    group.age_65_plus = max(0, c4)

    new_total = group.age_0_14 + group.age_15_24 + group.age_25_54 + group.age_55_64 + group.age_65_plus
    return {
        'total_change': new_total - total_pop,
        'births': births,
        'deaths': deaths,
    }
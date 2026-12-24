"""
Core economic simulation engine (connected to HOI4 resources, modifiers, crisis cycles, and inflation).
"""
from simulation.utils import nz
import math
from typing import Dict, Any, Optional
from sqlalchemy import Column, Integer, Float, ForeignKey, select, func
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Base, Country, State, Province, Sector, Budget, Modifier
from simulation.constants import (
    MAX_GROWTH_RATE,
    MIN_GROWTH_RATE,
    BASE_PRODUCTIVITY,
    MAX_PRODUCTIVITY,
    WORKING_AGE_RATIO,
    OPTIMAL_TAX_RATES,
    ECONOMIC_SYSTEM_MULTIPLIERS,
    DEBT_INTEREST_RATE,
    MODIFIER_SUM_LIMITS,
    GROWTH_TREND,
    GROWTH_CATCHUP_MAX,
    GROWTH_MULT_DAMPING,
    STATE_ENTERPRISE_INCOME_RATIO,
)
from simulation.crisis import (
    get_or_create_global_economy,
    calculate_country_crisis_exposure,
    get_or_create_monetary_state,
    calculate_inflation_effects,
)
from simulation.utils import clamp


class EconomicPolicy(Base):
    """Stores player-configured national budget spending ratios (% of GDP per round)."""
    __tablename__ = "economic_policies"

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), unique=True, index=True, nullable=False)
    military_ratio = Column(Float, default=0.02)        # 2.0% GDP
    welfare_ratio = Column(Float, default=0.04)         # 4.0% GDP
    education_ratio = Column(Float, default=0.02)       # 2.0% GDP
    healthcare_ratio = Column(Float, default=0.02)      # 2.0% GDP
    infrastructure_ratio = Column(Float, default=0.02)  # 2.0% GDP
    research_ratio = Column(Float, default=0.02)        # 2.0% GDP


async def get_or_create_economic_policy(session: AsyncSession, country_id: int) -> EconomicPolicy:
    policy = await session.scalar(select(EconomicPolicy).where(EconomicPolicy.country_id == country_id))
    if not policy:
        policy = EconomicPolicy(country_id=country_id)
        session.add(policy)
        await session.flush()
    return policy


async def get_country_modifier_sum(session: AsyncSession, country_id: int, mod_type: str) -> float:
    """Queries active modifiers matching database/models.py schema (modifier_type + is_active)."""
    stmt = select(Modifier.value).where(
        Modifier.country_id == country_id,
        Modifier.modifier_type == mod_type,
        Modifier.is_active == True,
    )
    values = (await session.execute(stmt)).scalars().all()
    total = sum(v for v in values if v is not None)
    low, high = MODIFIER_SUM_LIMITS.get(mod_type, (-1.0, 1.0))
    return clamp(total, low, high)


async def get_country_resources(session: AsyncSession, country_id: int) -> Dict[str, float]:
    """Sums all HOI4 province resources owned by the country's states (plus active trade adjustments)."""
    stmt = (
        select(
            func.coalesce(func.sum(Province.steel), 0.0),
            func.coalesce(func.sum(Province.oil), 0.0),
            func.coalesce(func.sum(Province.aluminium), 0.0),
            func.coalesce(func.sum(Province.tungsten), 0.0),
            func.coalesce(func.sum(Province.chromium), 0.0),
            func.coalesce(func.sum(Province.rubber), 0.0),
        )
        .join(State, Province.state_id == State.id)
        .where(State.country_id == country_id)
    )
    row = (await session.execute(stmt)).one()
    base_res = {
        "steel": float(row[0] or 0.0),
        "oil": float(row[1] or 0.0),
        "aluminium": float(row[2] or 0.0),
        "tungsten": float(row[3] or 0.0),
        "chromium": float(row[4] or 0.0),
        "rubber": float(row[5] or 0.0),
    }
    try:
        from cogs.trade import get_effective_resource_adjustments
        adj = await get_effective_resource_adjustments(session, country_id)
        for k in base_res:
            base_res[k] = max(0.0, base_res[k] + adj.get(k, 0.0))
    except Exception:
        pass
    return base_res


async def calculate_resource_bonus(country: Country, session: AsyncSession) -> float:
    """Normalizes total strategic resources of a country into a 1.00 - 1.45 productivity multiplier."""
    res = await get_country_resources(session, country.id)
    weighted = (
        res["steel"] * 1.0
        + res["oil"] * 1.4
        + res["aluminium"] * 1.2
        + res["tungsten"] * 1.3
        + res["chromium"] * 1.3
        + res["rubber"] * 1.2
    )
    bonus = 1.0 + min(0.45, (weighted ** 0.5) * 0.012)
    return round(bonus, 4)


async def calculate_sector_resource_bonus(country: Country, sector_name: str, session: AsyncSession) -> float:
    """Calculates sector-specific resource bonus from the country's HOI4 provinces."""
    res = await get_country_resources(session, country.id)
    if sector_name == "industry":
        score = res["steel"] + res["oil"] * 0.8 + res["aluminium"] * 0.7
    elif sector_name == "military_industry":
        score = res["steel"] * 1.1 + res["tungsten"] * 1.4 + res["chromium"] * 1.3 + res["aluminium"]
    elif sector_name == "energy":
        score = res["oil"] * 1.8
    elif sector_name == "mining":
        score = res["steel"] + res["tungsten"] + res["chromium"] + res["aluminium"]
    elif sector_name == "technology":
        score = res["aluminium"] * 1.2 + res["tungsten"]
    else:
        score = 0.0

    return round(1.0 + min(0.30, (score ** 0.5) * 0.008), 4)


def get_optimal_tax_rate(economic_system: str) -> float:
    return OPTIMAL_TAX_RATES.get(economic_system, 0.35)


def get_economic_system_multiplier(country: Country) -> float:
    eco_sys = getattr(country, "economic_system", "hybrid")
    return ECONOMIC_SYSTEM_MULTIPLIERS.get(eco_sys, 1.0)


async def calculate_potential_gdp(country: Country, session: AsyncSession) -> float:
    """Calculates theoretical max GDP using actual Country model columns."""
    pop = getattr(country, "total_population", None) or getattr(country, "population", 0) or 0
    working_age_pop = pop * WORKING_AGE_RATIO

    tech = float(getattr(country, "technology_level", 3.0) or 3.0)
    literacy = float(getattr(country, "literacy_rate", 0.5) or 0.5) * 10.0
    infra = float(getattr(country, "infrastructure_level", 3.0) or 3.0)

    combined_skill_factor = clamp((tech + literacy) / 20.0, 0.05, 1.0)
    productivity_per_capita = BASE_PRODUCTIVITY + (MAX_PRODUCTIVITY - BASE_PRODUCTIVITY) * combined_skill_factor
    infra_ceiling = 0.6 + (infra / 15.0)
    resource_bonus = await calculate_resource_bonus(country, session)

    return max(1_000_000.0, working_age_pop * productivity_per_capita * infra_ceiling * resource_bonus)


async def calculate_gdp_growth(country: Country, modifiers_sum: float, session: AsyncSession) -> float:
    """Core GDP growth calculation incorporating stability, corruption, tax drag, global crisis, and inflation."""
    potential_gdp = await calculate_potential_gdp(country, session)
    gdp = max(1.0, float(country.gdp or 1.0))
    gdp_ratio = clamp(gdp / potential_gdp, 0.02, 1.5)

    # Trend + plafonos felzárkózás; a potenciál felett csökkenő hozadék.
    base_growth = GROWTH_TREND + GROWTH_CATCHUP_MAX * (1.0 - min(gdp_ratio, 1.0))
    # A potenciál feletti fék külön levonás: a jó kormányzás szorzója ne fordítsa meg az előjelét.
    overheat_drag = max(0.0, gdp_ratio - 1.0) * 0.03

    stability = float(nz(getattr(country, "stability", None), 0.5))
    corruption = float(nz(getattr(country, "corruption", None), 0.3))
    infra = float(getattr(country, "infrastructure_level", 3.0) or 3.0)
    tech = float(getattr(country, "technology_level", 3.0) or 3.0)
    literacy = float(getattr(country, "literacy_rate", 0.5) or 0.5)

    eco_sys_mult = get_economic_system_multiplier(country)
    tax_rate = float(nz(getattr(country, "tax_rate", None), 0.25))
    optimal_tax = get_optimal_tax_rate(getattr(country, "economic_system", "hybrid"))
    tax_drag = 1.0 - clamp(abs(tax_rate - optimal_tax) * 1.8, 0.0, 0.55)

    growth_multiplier = (
        (0.4 + stability * 1.1)
        * (1.0 - corruption * 0.45)
        * (1.0 + infra * 0.03)
        * (1.0 + tech * 0.03)
        * (0.85 + literacy * 0.3)
        * eco_sys_mult
        * tax_drag
    )

    global_eco = await get_or_create_global_economy(session)
    crisis_fx = calculate_country_crisis_exposure(country, global_eco)

    monetary = await get_or_create_monetary_state(session, country.id)
    infl_fx = calculate_inflation_effects(monetary.inflation_rate)
    from simulation.szukseglet import novekedes_hatas   # hiányzó nyersanyag lassítja az ipart

    growth_multiplier = max(0.0, 1.0 + (growth_multiplier - 1.0) * GROWTH_MULT_DAMPING)

    final_growth = (
        (base_growth * growth_multiplier)
        - overheat_drag
        + modifiers_sum
        + crisis_fx["growth_delta"]
        + infl_fx["growth_delta"]
        + await novekedes_hatas(session, country)
    )
    return clamp(final_growth, MIN_GROWTH_RATE, MAX_GROWTH_RATE)


async def calculate_sector_output(
    country: Country, sector: Sector, game_years: float, session: AsyncSession
) -> Dict[str, Any]:
    """Per-sector output calculation using real Sector columns, province resources, and inflation erosion."""
    eco_sys = getattr(country, "economic_system", "hybrid")
    base_output = float(sector.output or 0.0)
    if base_output <= 0:
        base_output = max(10_000.0, (country.gdp or 1_000_000.0) * 0.08)

    tax_rate = float(nz(getattr(country, "tax_rate", None), 0.25))
    optimal_tax = get_optimal_tax_rate(eco_sys)
    tax_burden = max(0.0, tax_rate - optimal_tax)

    sec_bonus_mod = await get_country_modifier_sum(session, country.id, "SECTOR_BONUS")
    tax_eff_mod = await get_country_modifier_sum(session, country.id, "TAX_EFFICIENCY")
    res_mult = await calculate_sector_resource_bonus(country, sector.name, session)

    monetary = await get_or_create_monetary_state(session, country.id)
    infl_fx = calculate_inflation_effects(monetary.inflation_rate)

    growth_rate = float(sector.growth_rate or 0.02) + sec_bonus_mod * 0.25
    if tax_burden > 0.05:
        growth_rate -= tax_burden * 0.5

    if eco_sys == "planned":
        growth_rate *= 0.92
    elif eco_sys == "free_market":
        growth_rate *= 1.08

    eff = clamp(float(sector.efficiency or 0.5), 0.1, 1.5)
    # A hatékonyság és a nyersanyag-ellátottság csak növekedési előnyt ad (max ±3%/év).
    # Korábban szintszorzóként minden körben ráment a termelésre ((0.85+eff*0.3)*res_mult),
    # így a szektorok exponenciálisan elszakadtak a GDP-től, és velük az adóbevétel.
    quality_adj = clamp((eff - 0.75) * 0.02 + (res_mult - 1.0) * 0.05, -0.03, 0.03)
    period_growth = clamp((growth_rate + quality_adj) * game_years, -0.15, 0.25)
    new_output = base_output * (1.0 + period_growth)

    corruption = float(nz(getattr(country, "corruption", None), 0.3))
    effective_tax = clamp(
        tax_rate * (1.0 - corruption * 0.6) * (1.0 + tax_eff_mod) * infl_fx["tax_collection_mult"],
        0.005,
        0.85,
    )
    tax_revenue = new_output * effective_tax

    sector.tax_contribution = tax_revenue
    return {
        "output": new_output,
        "growth": period_growth,
        "tax": tax_revenue,
        "employment_change": period_growth * 0.15,
    }


def kotelezo_minimumok(country: Country) -> Dict[str, float]:
    """A költségvetés kötelező minimumai a GDP arányában. Ennyit akkor is kifizet az állam,
    ha a játékos kevesebbet állít be. admin: közigazgatás (mindig); welfare/healthcare: a
    szociális padló 60/40%-a; a többi tételé a saját padlója."""
    gdp_b = max(1.0, float(getattr(country, "gdp", 0.0) or 0.0) / 1_000_000_000.0)
    infra = float(getattr(country, "infrastructure_level", 3.0) or 3.0)
    tech = float(getattr(country, "technology_level", 3.0) or 3.0)
    literacy = float(getattr(country, "literacy_rate", 0.5) or 0.5)
    szoc = 0.025 + 0.018 * literacy + 0.003 * max(0.0, tech - 1.0)
    return {
        "admin": 0.045 + min(0.030, max(0.0, math.log10(gdp_b)) * 0.012),
        "infra": 0.006 * max(0.0, infra - 1.0),
        "edu": 0.010 + 0.020 * literacy,
        "szoc": szoc,
        "tech": 0.005 * max(0.0, tech - 1.0) + 0.0008 * (max(0.0, tech - 4.0) ** 2),
        "welfare": szoc * 0.60,
        "healthcare": szoc * 0.40,
    }


async def calculate_budget(
    country: Country,
    sector_results: Dict[str, Dict[str, Any]],
    game_years: float,
    session: Optional[AsyncSession] = None,
    round_number: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Calculates full national budget using player-set EconomicPolicy ratios,
    applies crisis trade multipliers, inflation tax erosion, and records a Budget row.
    """
    gdp = float(country.gdp or 0.0)
    tax_rate = float(nz(getattr(country, "tax_rate", None), 0.25))

    trade_crisis_mult = 1.0
    tax_infl_mult = 1.0
    if session is not None:
        global_eco = await get_or_create_global_economy(session)
        crisis_fx = calculate_country_crisis_exposure(country, global_eco)
        trade_crisis_mult = crisis_fx["trade_mult"]

        monetary = await get_or_create_monetary_state(session, country.id)
        infl_fx = calculate_inflation_effects(monetary.inflation_rate)
        tax_infl_mult = infl_fx["tax_collection_mult"]

    sector_income = sum(res["output"] for res in sector_results.values()) * STATE_ENTERPRISE_INCOME_RATIO * tax_infl_mult
    total_tax = sum(res["tax"] for res in sector_results.values())
    if total_tax <= 0 and gdp > 0:
        total_tax = gdp * tax_rate * (1.0 - float(nz(getattr(country, "corruption", None), 0.3)) * 0.5) * tax_infl_mult

    trade_mod = await get_country_modifier_sum(session, country.id, "TRADE") if session else 0.0
    trade_income = gdp * (0.04 + max(-0.03, trade_mod)) * max(0.10, tax_rate) * trade_crisis_mult
    total_income = (total_tax + sector_income + trade_income) * game_years

    if session:
        policy = await get_or_create_economic_policy(session, country.id)
        mil_r = policy.military_ratio
        wel_r = policy.welfare_ratio
        edu_r = policy.education_ratio
        hlt_r = policy.healthcare_ratio
        inf_r = policy.infrastructure_ratio
        res_r = policy.research_ratio
    else:
        mil_r, wel_r, edu_r, hlt_r, inf_r, res_r = 0.02, 0.04, 0.02, 0.02, 0.02, 0.02

    # 5 egymást nem fedő évesített fenntartási küszöb (kötelező rezsi-padló)
    m = kotelezo_minimumok(country)
    r_admin, r_infra, r_edu, r_szoc, r_tech = m["admin"], m["infra"], m["edu"], m["szoc"], m["tech"]

    underfunded_floors = []
    if wel_r < r_szoc * 0.60:
        underfunded_floors.append("welfare")
    if hlt_r < r_szoc * 0.40:
        underfunded_floors.append("healthcare")
    if edu_r < r_edu:
        underfunded_floors.append("education")
    if inf_r < r_infra:
        underfunded_floors.append("infrastructure")
    if res_r < r_tech:
        underfunded_floors.append("research")

    civil_cost = gdp * (r_admin + max(wel_r, r_szoc * 0.60)) * game_years
    healthcare_cost = gdp * max(hlt_r, r_szoc * 0.40) * game_years
    education_cost = gdp * max(edu_r, r_edu) * game_years
    infra_cost = gdp * max(inf_r, r_infra) * game_years
    research_cost = gdp * max(res_r, r_tech) * game_years
    military_cost = gdp * mil_r * game_years

    debt = float(getattr(country, "national_debt", 0.0) or 0.0)
    debt_service = debt * DEBT_INTEREST_RATE * game_years

    # Kincstári tartalék-kezelési/sterilizációs költség, ha a tartalék meghaladja a GDP 50%-át
    treasury_val = float(getattr(country, "treasury", 0.0) or 0.0)
    excess_hoard = max(0.0, treasury_val - (gdp * 0.50))
    hoard_drag = excess_hoard * 0.03 * game_years

    total_expenses = (
        civil_cost
        + military_cost
        + education_cost
        + healthcare_cost
        + infra_cost
        + research_cost
        + debt_service
        + hoard_drag
    )
    balance = total_income - total_expenses

    if edu_r > r_edu:
        country.literacy_rate = clamp((country.literacy_rate or 0.5) + (edu_r - r_edu) * 0.35 * game_years, 0.05, 1.0)
    if inf_r > r_infra:
        country.infrastructure_level = clamp((country.infrastructure_level or 3.0) + (inf_r - r_infra) * 3.5 * game_years, 0.5, 10.0)
    if hlt_r > r_szoc * 0.40:
        country.stability = clamp((nz(country.stability, 0.5)) + (hlt_r - r_szoc * 0.40) * 0.25 * game_years, 0.0, 1.0)

    if session is not None and round_number is not None:
        existing_budget = await session.scalar(
            select(Budget).where(
                Budget.country_id == country.id,
                Budget.round_number == round_number,
            )
        )
        if existing_budget:
            existing_budget.tax_revenue = total_tax * game_years
            existing_budget.sector_income = sector_income * game_years
            existing_budget.trade_income = trade_income * game_years
            existing_budget.military_spending = military_cost
            existing_budget.civil_spending = civil_cost + hoard_drag
            existing_budget.research_spending = research_cost
            existing_budget.infrastructure_spending = infra_cost
            existing_budget.education_spending = education_cost
            existing_budget.healthcare_spending = healthcare_cost
            existing_budget.debt_interest = debt_service
            existing_budget.total_income = total_income
            existing_budget.total_expenses = total_expenses
            existing_budget.balance = balance
        else:
            session.add(
                Budget(
                    country_id=country.id,
                    round_number=round_number,
                    tax_revenue=total_tax * game_years,
                    sector_income=sector_income * game_years,
                    trade_income=trade_income * game_years,
                    military_spending=military_cost,
                    civil_spending=civil_cost + hoard_drag,
                    research_spending=research_cost,
                    infrastructure_spending=infra_cost,
                    education_spending=education_cost,
                    healthcare_spending=healthcare_cost,
                    debt_interest=debt_service,
                    total_income=total_income,
                    total_expenses=total_expenses,
                    balance=balance,
                )
            )

    return {
        "income_tax": total_tax * game_years,
        "income_sector": sector_income * game_years,
        "income_trade": trade_income * game_years,
        "expense_civil": civil_cost,
        "expense_military": military_cost,
        "expense_education": education_cost,
        "expense_healthcare": healthcare_cost,
        "expense_infrastructure": infra_cost,
        "expense_research": research_cost,
        "expense_debt": debt_service,
        "expense_hoard_drag": hoard_drag,
        "balance": balance,
        "total_income": total_income,
        "total_expenses": total_expenses,
        "underfunded_floors": underfunded_floors,
    }

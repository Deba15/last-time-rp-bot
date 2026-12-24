"""
Round management system.
"""
from simulation.utils import nz
import asyncio
import importlib
from typing import Dict, Any, List
from datetime import datetime
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from database.models import Country, GameState, RoundLog, Sector, State, Treaty
from simulation.economy import (
    calculate_gdp_growth,
    calculate_budget,
    calculate_sector_output,
    get_or_create_economic_policy,
)
from simulation.crisis import (
    get_or_create_global_economy,
    calculate_country_crisis_exposure,
    get_or_create_monetary_state,
    process_reparations_and_inflation_round,
    process_global_economy_round,
)
from simulation.demographics import simulate_country_demographics, apply_population_changes
from simulation.modifiers import calculate_modifier_sum, expire_modifiers, ModifierType
from simulation.utils import clamp
from utils.formatters import format_currency


async def _run_optional_round_hook(module_path: str, func_name: str, session: AsyncSession, current_round: int, **kwargs) -> None:
    """Safely invokes round hooks from cogs without crashing if a cog is optional."""
    try:
        mod = importlib.import_module(module_path)
        fn = getattr(mod, func_name, None)
        if callable(fn):
            await fn(session, current_round, **kwargs)
    except ImportError:
        pass


ROUND_CLOSE_LOCK = asyncio.Lock()


class RoundManager:

    async def close_round(self, session: AsyncSession) -> Dict[str, Any]:
        """Full round close procedure."""
        async with ROUND_CLOSE_LOCK:
            return await self._close_round_locked(session)

    async def _close_round_locked(self, session: AsyncSession) -> Dict[str, Any]:
        """Locked inner round close implementation."""
        stmt = select(GameState).limit(1)
        res = await session.execute(stmt)
        game_state = res.scalar_one_or_none()

        if not game_state:
            return {"error": "No active game state found."}

        current_round = game_state.current_round
        game_years = float(game_state.game_years_per_round or 1.0)

        report: Dict[str, Any] = {"round": current_round, "countries": {}}
        mil_budget_map: Dict[int, float] = {}

        global_eco = await get_or_create_global_economy(session)

        stmt = select(Country).options(
            selectinload(Country.states).selectinload(State.country),
            selectinload(Country.states).selectinload(State.demographic_groups),
            selectinload(Country.sectors),
            selectinload(Country.budgets),
        )
        res = await session.execute(stmt)
        countries = res.scalars().all()

        for country in countries:
            c_status = getattr(country, "status", "active") or "active"

            # 1. Megszűnt országok teljes kihagyása
            if c_status == "dissolved":
                country.gdp = 0.0
                for sec in country.sectors:
                    sec.output = 0.0
                continue

            # 2. Ellenállás / Terület nélküli emigráns kormány (nincs normál gazdaság/adó/kiadás)
            if c_status == "resistance" or len(country.states) == 0:
                country.gdp = 0.0
                for sec in country.sectors:
                    sec.output = 0.0
                country.resistance_strength = clamp(
                    float(getattr(country, "resistance_strength", 0.0) or 0.0) + 4.0,
                    0.0,
                    100.0,
                )
                session.add(
                    RoundLog(
                        round_number=current_round,
                        country_id=country.id,
                        event_type="RESISTANCE_TICK",
                        description=(
                            f"Földalatti ellenállás: {country.resistance_strength:.0f}/100 erő | "
                            f"Emigráns alap: {format_currency(country.treasury)}"
                        ),
                    )
                )
                continue

            policy = await get_or_create_economic_policy(session, country.id)
            country.military_budget_ratio = policy.military_ratio
            country.civil_budget_ratio = policy.welfare_ratio
            country.research_budget_ratio = policy.research_ratio
            country.infrastructure_budget_ratio = policy.infrastructure_ratio
            country.education_budget_ratio = policy.education_ratio
            country.healthcare_budget_ratio = policy.healthcare_ratio

            demo_result = await simulate_country_demographics(country, game_years, session)

            growth_mods = await calculate_modifier_sum(country.id, ModifierType.GROWTH, session)
            gdp_growth = await calculate_gdp_growth(country, growth_mods, session)

            # Új GDP: a kör közbeni szektorberuházások (szektorösszeg - GDP többlet) beépülnek,
            # de egy körben legfeljebb a GDP 10%-áig.
            old_gdp = float(country.gdp or 0.0)
            pre_sector_sum = sum(float(s.output or 0.0) for s in country.sectors)
            invest_excess = clamp(pre_sector_sum - old_gdp, 0.0, old_gdp * 0.10) if old_gdp > 0 else 0.0
            new_gdp = (old_gdp + invest_excess) * (1 + (gdp_growth * game_years))

            sector_results = {}
            for sector in country.sectors:
                s_res = await calculate_sector_output(country, sector, game_years, session)
                sector_results[sector.name] = s_res

            # A szektorok a GDP részarányai: összegüket a GDP-hez igazítjuk, így az adóalap
            # nem szakadhat el a GDP-től (a relatív szektornövekedés csak az arányokat tolja el).
            raw_sum = sum(r["output"] for r in sector_results.values())
            if raw_sum > 0 and new_gdp > 0:
                scale = new_gdp / raw_sum
                for r in sector_results.values():
                    r["output"] *= scale
                    r["tax"] *= scale
            for sector in country.sectors:
                r = sector_results.get(sector.name)
                if r:
                    sector.output = r["output"]
                    sector.tax_contribution = r["tax"]

            prev_tech = float(country.technology_level or 3.0)
            prev_lit = float(country.literacy_rate or 0.5)

            budget_result = await calculate_budget(
                country,
                sector_results,
                game_years,
                session=session,
                round_number=current_round,
            )
            mil_budget_map[country.id] = float(budget_result.get("expense_military", 0.0))

            # Alulfinanszírozottság: a kötelező padló számlázva van, amortizáció CSAK deficit + üres kincstár esetén
            cash_depleted = (budget_result["balance"] < 0) and (((country.treasury or 0.0) + budget_result["balance"]) <= 0)
            underfunded_floors = budget_result.get("underfunded_floors") or []
            if cash_depleted:
                country.infrastructure_level = clamp((country.infrastructure_level or 3.0) - 0.05 * game_years, 0.5, 10.0)
                country.stability = clamp((nz(country.stability, 0.5)) - 0.02, 0.0, 0.95)
                country.literacy_rate = clamp((country.literacy_rate or 0.5) - 0.005 * game_years, 0.05, 1.0)
                if demo_result["total_change"] > 0:
                    demo_result["total_change"] = int(demo_result["total_change"] * 0.8)
                    for sid, s_res in demo_result.get("state_results", {}).items():
                        if s_res.get("total_change", 0) > 0:
                            s_res["total_change"] = int(s_res["total_change"] * 0.8)
                country.technology_level = prev_tech

            # Jóléti / közigazgatási ráta visszacsatolása a korrupcióra (strukturális padlóval) és stabilitásra
            civ_ratio = float(policy.welfare_ratio or 0.04)
            base_floor = {
                "free_market": 0.06,
                "hybrid": 0.10,
                "planned": 0.12,
                "authoritarian": 0.14,
            }.get(country.economic_system or "hybrid", 0.10)
            corruption_floor = max(0.05, base_floor - (country.technology_level or 3.0) * 0.004)

            if civ_ratio >= 0.02:
                if (nz(country.corruption, 0.3)) > corruption_floor:
                    country.corruption = max(
                        corruption_floor,
                        (nz(country.corruption, 0.3)) - clamp(civ_ratio * 0.20, 0.002, 0.010),
                    )
                country.stability = clamp(
                    (nz(country.stability, 0.5)) + clamp(civ_ratio * 0.12, 0.001, 0.008),
                    0.0,
                    0.95,
                )
            else:
                country.corruption = clamp((nz(country.corruption, 0.3)) + 0.01, 0.0, 1.0)
                country.stability = clamp((nz(country.stability, 0.5)) - 0.01, 0.0, 0.95)

            for state in country.states:
                if state.id in demo_result.get("state_results", {}):
                    apply_population_changes(state, demo_result["state_results"][state.id], session)

            country.total_population = (country.total_population or 0) + demo_result["total_change"]

            country.gdp = new_gdp
            country.gdp_growth_rate = gdp_growth

            country.treasury = (country.treasury or 0) + budget_result["balance"]

            # Parlagon heverő kincstár: a GDP 25%-a feletti rész évi 20%-a elfolyik
            # (pazarlás, lobbik, árfolyamveszteség). Így a pénzt érdemes elkölteni, nem halmozni.
            hoard_unrest = False
            hoard_erosion = 0.0
            if (country.gdp or 0.0) > 0 and country.treasury > country.gdp * 0.25:
                excess = country.treasury - (country.gdp * 0.25)
                hoard_erosion = excess * 0.20 * game_years
                country.treasury -= hoard_erosion
                if (nz(country.tax_rate, 0.25)) > 0.30:
                    country.stability = clamp((nz(country.stability, 0.5)) - 0.015 * game_years, 0.0, 0.95)
                    hoard_unrest = True

            # Ha mínuszba megy a kincstár és nincs bekapcsolva az automatikus pénznyomtatás,
            # akkor államadósságba fordul
            monetary = await get_or_create_monetary_state(session, country.id)
            if country.treasury < 0 and not monetary.auto_monetize_deficit:
                country.national_debt = (country.national_debt or 0) + abs(country.treasury)
                country.treasury = 0.0

            # Világgazdasági ciklus stabilitási hatása
            crisis_fx = calculate_country_crisis_exposure(country, global_eco)
            if crisis_fx["stability_delta"] != 0.0:
                country.stability = clamp((nz(country.stability, 0.5)) + crisis_fx["stability_delta"], 0.0, 0.95)

            country.construction_used_this_round = 0.0

            await expire_modifiers(country.id, current_round, session)
            await self.update_stability(country, budget_result, demo_result, session)

            events = await self.check_automatic_events(country, session, current_round)
            if underfunded_floors:
                events.append({
                    "type": "mandatory_floor_topup",
                    "message": f"Kötelező rezsi-padló automatikusan pótolva: {', '.join(underfunded_floors)}.",
                })
            if cash_depleted:
                events.append({
                    "type": "fiscal_amortization",
                    "message": "Deficit és üres kincstár miatti amortizáció (-0.05 infra, -2% stab, -0.5% írástudás).",
                })
            if hoard_erosion > 0:
                events.append({
                    "type": "treasury_idle",
                    "message": (f"Parlagon heverő kincstár: a GDP 25%-a feletti tartalékból "
                                f"{format_currency(hoard_erosion, country.currency_symbol or '$')} elfolyt."),
                })
            if hoard_unrest:
                events.append({
                    "type": "hoard_tax_unrest",
                    "message": "Magas adó mellett parlagon heverő kincstár (-1.5% stabilitás).",
                })
            if global_eco.phase == "depression":
                events.append({"type": "global_depression", "message": f"Világgazdasági válság hatása ({crisis_fx['growth_delta']*100:+.1f}% GDP növekedés)."})

            pop_now = getattr(country, "total_population", 0) or 0
            log = RoundLog(
                country_id=country.id,
                round_number=current_round,
                event_type="ROUND_SUMMARY",
                description=(
                    f"GDP: {format_currency(country.gdp)} ({gdp_growth*100:+.1f}%) | "
                    f"Kincstár: {format_currency(country.treasury)} | Lakosság: {pop_now:,} | "
                    f"Stabilitás: {country.stability*100:.0f}%"
                ),
                data={
                    "gdp": round(float(country.gdp or 0.0), 2),
                    "total_population": int(pop_now),
                    "stability": round(float(nz(country.stability, 0.5)), 4),
                    "events": events,
                },
            )
            session.add(log)

            report["countries"][country.id] = await self.generate_round_report(
                country,
                {"growth": gdp_growth, "budget": budget_result, "events": events},
                session,
            )

        # Lejárt szerződések deaktiválása
        expired_treaties = (
            await session.execute(
                select(Treaty).where(
                    Treaty.is_active == True,
                    Treaty.expires_round.isnot(None),
                    Treaty.expires_round <= current_round,
                )
            )
        ).scalars().all()
        for t in expired_treaties:
            t.is_active = False

        # Háborús jóvátételek + Hiperinfláció + Világgazdasági ciklus frissítése
        rep_inf_report = await process_reparations_and_inflation_round(session, current_round)
        global_report = await process_global_economy_round(session, current_round)
        report["reparations_and_inflation"] = rep_inf_report
        report["global_economy"] = global_report

        # Alrendszerek körzárási feldolgozása
        await _run_optional_round_hook("cogs.research", "process_research_round", session, current_round)
        await _run_optional_round_hook(
            "cogs.military",
            "process_military_round",
            session,
            current_round,
            game_years=game_years,
            mil_budget_map=mil_budget_map,
        )
        # a szállítási szerződések kifizetése megelőzi a fegyvergyártást, utána derül ki, kinek mi hiányzik
        await _run_optional_round_hook("cogs.trade", "process_trade_round", session, current_round)
        await _run_optional_round_hook("simulation.szukseglet", "process_szukseglet_round", session, current_round)
        # hadiipar: a gyártósorok legyártják a hadianyagot (a katonai kör után, a háború előtt)
        await _run_optional_round_hook("simulation.hadiipar", "process_hadiipar_round", session, current_round)
        await _run_optional_round_hook("cogs.war", "process_war_round", session, current_round)
        await _run_optional_round_hook("cogs.diplomacy", "process_diplomacy_round", session, current_round)
        await _run_optional_round_hook("cogs.organizations", "process_organizations_round", session, current_round)
        await _run_optional_round_hook("cogs.internal_affairs", "process_politics_round", session, current_round)
        await _run_optional_round_hook("simulation.elections", "process_elections_round", session, current_round)
        # gyarmatok és bábok: adó az úrnak, autonómia
        await _run_optional_round_hook("simulation.subjects", "process_subjects_round", session, current_round,
                                       game_years=game_years)

        # békebeli megszállások: adó a megszállónak, a csapatok költsége
        await _run_optional_round_hook("simulation.megszallas", "process_megszallas_round", session, current_round,
                                       game_years=game_years)

        # Népszövetség: szavazások lezárása, határidők, szankciók, kölcsönök
        await _run_optional_round_hook("simulation.nepszovetseg", "process_nepszovetseg_round", session, current_round,
                                       game_years=game_years)

        # a „Kínai Köztársaság” név Peking birtokosáé
        await _run_optional_round_hook("simulation.kina_nev", "process_china_name_round", session, current_round)

        game_state.current_round += 1
        game_state.last_round_close = datetime.utcnow()
        await session.flush()

        # gépi országok: az új kör elején döntenek (költségvetés, kutatás, hadsereg, beruházás)
        try:
            from simulation.ai_orszagok import process_ai_round
            report["ai"] = await process_ai_round(session, game_state.current_round)
        except Exception:
            import logging
            logging.getLogger(__name__).exception("A gépi országok köre hibára futott")

        # nyersanyagpiac: a gépi országok feladják az új kör hirdetéseit
        await _run_optional_round_hook("simulation.piac", "process_piac_round", session, game_state.current_round)

        return report

    async def update_stability(self, country: Country, budget_result: Dict[str, Any], demo_result: Dict[str, Any], session: AsyncSession) -> None:
        """Stability changes based on economy, corruption, and high-stability political drag."""
        stability_change = 0.0

        if budget_result["balance"] > 0:
            stability_change += 0.008
        else:
            # Hiány: csak akkor rázza meg az országot, ha nincs mögötte tartalék. Egy gyarmati
            # sarcból hízó kincstárú birodalom kis költségvetési hiánya nem okoz zavargást.
            gdp = max(1.0, float(country.gdp or 0.0))
            tartalek = float(country.treasury or 0.0) / gdp
            if tartalek < 0.10:
                stability_change -= 0.02

        corr = getattr(country, "corruption", 0.3)
        stability_change -= corr * 0.05

        stab = float(nz(country.stability, 0.5))
        high_stab_drag = max(0.0, (stab - 0.72) * 0.06)

        country.stability = clamp(stab + stability_change - high_stab_drag, 0.0, 0.95)

    async def check_automatic_events(self, country: Country, session: AsyncSession,
                                     current_round: int = 0) -> List[Dict[str, Any]]:
        """Check thresholds for automatic events."""
        events = []
        stability = nz(country.stability, 0.5)
        eco_sys = getattr(country, "economic_system", "hybrid")

        if stability < 0.15:
            events.extend(await self._forradalmi_valsag(country, session, current_round))

        if stability < 0.25 and eco_sys == "free_market":
            events.append({"type": "capital_flight", "message": "Súlyos tőkemenekülés indult meg az országból."})

        return events

    async def _forradalmi_valsag(self, country: Country, session: AsyncSession, current_round: int) -> List[Dict[str, Any]]:
        """15% alatti stabilitásnál a válság kitör: zavargások, tőkekivonás, gazdasági visszaesés.
        Utána az új rend (vagy a megtorlás) ideiglenesen konszolidál, így az ország nem ragad 0%-on.
        Négy körön belül csak egyszer törhet ki."""
        from database.models import Modifier
        NEV = "Forradalmi zűrzavar"
        korabbi = (await session.execute(
            select(Modifier).where(Modifier.country_id == country.id, Modifier.name == NEV,
                                   Modifier.applied_round > current_round - 4)
        )).scalars().first()
        if korabbi:
            return [{"type": "revolution_unrest",
                     "message": "A forradalmi válság még tart, az ország nem konszolidálódott."}]

        veszteseg = max(0.0, float(country.treasury or 0.0)) * 0.10
        country.treasury = float(country.treasury or 0.0) - veszteseg
        country.corruption = clamp(nz(country.corruption, 0.3) + 0.05, 0.0, 1.0)
        country.stability = clamp(nz(country.stability, 0.5) + 0.15, 0.0, 0.95)
        session.add(Modifier(
            country_id=country.id, name=NEV, modifier_type="GROWTH", value=-0.03,
            description="Sztrájkok, zavargások, tőkemenekülés a forradalmi válság után",
            applied_round=current_round, expires_round=current_round + 2, is_active=True,
        ))
        szoveg = (f"Forradalmi válság tört ki ({country.name}): zavargások és sztrájkok, "
                  f"a kincstár 10%-a elúszott, két évig -3% GDP-növekedés, +5% korrupció. "
                  f"A rend helyreállítása után a stabilitás {country.stability * 100:.0f}%.")
        session.add(RoundLog(round_number=current_round, country_id=country.id,
                             event_type="REVOLUTION", description=szoveg))
        return [{"type": "revolution", "message": szoveg}]

    async def generate_round_report(self, country: Country, results: Dict[str, Any], session: AsyncSession) -> Dict[str, Any]:
        """Create structured report for Discord display."""
        return {
            "country_name": country.name,
            "gdp_growth": f"{results.get('growth', 0)*100:.2f}%",
            "budget_balance": results.get("budget", {}).get("balance", 0),
            "events": results.get("events", []),
        }
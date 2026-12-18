from simulation.utils import nz
from typing import Dict, Any, List, Tuple
from sqlalchemy import Column, Integer, Float, String, Boolean, ForeignKey, select, func, or_
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Base, Country, Sector, RoundLog, Treaty
from simulation.utils import clamp
from utils.formatters import format_currency


# =====================================================================
# ADATBÁZIS MODELLEK (Világválság, Monetáris Állapot és Jóvátételek)
# =====================================================================

class GlobalEconomyState(Base):
    """A világgazdasági ciklus és a Nagy Gazdasági Világválság dinamikus állapota."""
    __tablename__ = "global_economy_state"

    id = Column(Integer, primary_key=True)
    phase = Column(String, default="boom", nullable=False)        # boom, overheated, depression, recovery
    bubble_index = Column(Float, default=22.0, nullable=False)    # 0.0 - 100.0
    crisis_severity = Column(Float, default=0.0, nullable=False)  # 0.0 - 1.6
    rounds_in_phase = Column(Integer, default=0, nullable=False)
    protectionism_heat = Column(Float, default=0.0, nullable=False)
    crisis_occurred = Column(Boolean, default=False, nullable=False)


class MonetaryState(Base):
    """Országonkénti inflációs, pénznyomtatási és valutastabilitási állapot."""
    __tablename__ = "monetary_states"

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), unique=True, index=True, nullable=False)
    inflation_rate = Column(Float, default=0.025, nullable=False)   # 0.025 = 2.5% / kör; 0.50+ = hiperinfláció
    money_printed_total = Column(Float, default=0.0, nullable=False)
    gold_reserve_ratio = Column(Float, default=0.45, nullable=False)  # 0.0 .. 1.0 (valutafedezet)
    auto_monetize_deficit = Column(Boolean, default=False, nullable=False)
    default_strikes = Column(Integer, default=0, nullable=False)


class WarReparation(Base):
    """Két ország közötti háborús jóvátételi fizetési kötelezettség."""
    __tablename__ = "war_reparations"

    id = Column(Integer, primary_key=True)
    payer_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    receiver_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    war_name = Column(String, default="Háborús jóvátétel", nullable=False)
    total_amount = Column(Float, nullable=False)
    remaining_amount = Column(Float, nullable=False)
    per_round_amount = Column(Float, nullable=False)
    remaining_rounds = Column(Integer, default=8, nullable=False)
    is_active = Column(Boolean, default=True, index=True, nullable=False)
    missed_payments = Column(Integer, default=0, nullable=False)


PHASE_LABELS = {
    "boom": "📈 Konjunktúra (békeévek fellendülése)",
    "overheated": "🔥 Túlfűtött spekulációs piac (buborékveszély)",
    "depression": "📉 Nagy gazdasági világválság",
    "recovery": "🛠️ Válság utáni kilábalás",
}


# =====================================================================
# SEGÉDFÜGGVÉNYEK ÉS INFLÁCIÓS MODELLEZÉS
# =====================================================================

async def get_or_create_global_economy(session: AsyncSession) -> GlobalEconomyState:
    state = await session.scalar(select(GlobalEconomyState).limit(1))
    if not state:
        state = GlobalEconomyState(
            phase="boom",
            bubble_index=22.0,
            crisis_severity=0.0,
            rounds_in_phase=0,
            protectionism_heat=0.0,
            crisis_occurred=False,
        )
        session.add(state)
        await session.flush()
    return state


async def get_or_create_monetary_state(session: AsyncSession, country_id: int) -> MonetaryState:
    m = await session.scalar(select(MonetaryState).where(MonetaryState.country_id == country_id))
    if not m:
        m = MonetaryState(
            country_id=country_id,
            inflation_rate=0.025,
            money_printed_total=0.0,
            gold_reserve_ratio=0.45,
            auto_monetize_deficit=False,
            default_strikes=0,
        )
        session.add(m)
        await session.flush()
    return m


def get_inflation_tier(inflation_rate: float) -> Tuple[str, str]:
    """Visszaadja az inflációs fokozat kódját és magyar megnevezését."""
    if inflation_rate < 0.0:
        return "deflation", "❄️ Defláció (árcsökkenés és kereslethiány)"
    if inflation_rate <= 0.08:
        return "stable", "🟢 Stabil valuta (egészséges árszínvonal)"
    if inflation_rate <= 0.20:
        return "elevated", "🟡 Emelkedő infláció (drágulás)"
    if inflation_rate <= 0.50:
        return "galloping", "🟠 Vágtató infláció (súlyos pénzromlás)"
    return "hyperinflation", "🔴 Hiperinfláció (a pénz napról napra veszít az értékéből)"


def calculate_inflation_effects(inflation_rate: float) -> Dict[str, float]:
    """
    Kiszámítja az infláció hatását a GDP-növekedésre, az adóbeszedés reálértékére
    (Olivera-Tanzi hatás), a stabilitásra és az államadósság elinflálódására.
    """
    inf = float(inflation_rate or 0.025)
    if inf < 0.0:
        return {
            "growth_delta": round(clamp(inf * 0.4, -0.04, 0.0), 4),
            "tax_collection_mult": 0.96,
            "stability_delta": -0.005,
            "debt_erosion_rate": 0.0,
        }
    if inf <= 0.08:
        return {
            "growth_delta": 0.003,
            "tax_collection_mult": 1.00,
            "stability_delta": 0.0,
            "debt_erosion_rate": round(inf * 0.25, 4),
        }
    if inf <= 0.20:
        excess = inf - 0.08
        return {
            "growth_delta": round(-excess * 0.12, 4),
            "tax_collection_mult": round(clamp(1.0 - excess * 1.1, 0.78, 1.0), 4),
            "stability_delta": round(-excess * 0.08, 4),
            "debt_erosion_rate": round(inf * 0.35, 4),
        }
    if inf <= 0.50:
        excess = inf - 0.20
        return {
            "growth_delta": round(-0.015 - excess * 0.15, 4),
            "tax_collection_mult": round(clamp(0.85 - excess * 1.3, 0.45, 0.85), 4),
            "stability_delta": round(-0.012 - excess * 0.12, 4),
            "debt_erosion_rate": round(min(0.25, inf * 0.45), 4),
        }
    hyper_excess = min(5.0, inf - 0.50)
    return {
        "growth_delta": round(clamp(-0.065 - hyper_excess * 0.03, -0.16, -0.065), 4),
        "tax_collection_mult": round(clamp(0.45 - hyper_excess * 0.10, 0.20, 0.45), 4),
        "stability_delta": round(clamp(-0.045 - hyper_excess * 0.02, -0.10, -0.045), 4),
        "debt_erosion_rate": round(clamp(0.25 + hyper_excess * 0.08, 0.25, 0.55), 4),
    }


def calculate_country_crisis_exposure(country: Country, state: GlobalEconomyState) -> Dict[str, float]:
    """
    Kiszámítja az adott országra ható világgazdasági GDP-, kereskedelmi- és stabilitás-módosítót
    az ország gazdasági rendszere, adóssága és tartalékai alapján.
    """
    phase = state.phase
    eco_sys = (getattr(country, "economic_system", "hybrid") or "hybrid").lower()
    gdp = max(1.0, float(country.gdp or 1.0))
    debt_ratio = clamp(float(country.national_debt or 0.0) / gdp, 0.0, 2.5)
    treasury_ratio = clamp(float(country.treasury or 0.0) / gdp, 0.0, 1.5)

    sys_exposure = {
        "free_market": 1.30,
        "hybrid": 0.90,
        "planned": 0.35,
    }.get(eco_sys, 0.90)

    if phase == "boom":
        growth_delta = 0.015 * sys_exposure
        trade_mult = 1.15
        stability_delta = 0.005
    elif phase == "overheated":
        growth_delta = 0.022 * sys_exposure
        trade_mult = 1.20
        stability_delta = -0.005 * sys_exposure
    elif phase == "depression":
        sev = clamp(state.crisis_severity, 0.25, 1.60)
        buffer_factor = clamp(1.0 + (debt_ratio * 0.45) - (treasury_ratio * 0.40), 0.55, 1.65)
        raw_drop = -0.075 * sev * sys_exposure * buffer_factor
        growth_delta = clamp(raw_drop, -0.16, -0.01)
        trade_mult = clamp(1.0 - (0.35 * sev * sys_exposure), 0.40, 0.95)
        stability_delta = clamp(-0.03 * sev * sys_exposure * buffer_factor, -0.08, -0.005)
    else:  # recovery
        growth_delta = -0.008 * sys_exposure
        trade_mult = 0.92
        stability_delta = 0.0

    return {
        "growth_delta": round(growth_delta, 4),
        "trade_mult": round(trade_mult, 4),
        "stability_delta": round(stability_delta, 4),
        "exposure_mult": round(sys_exposure, 2),
    }


# =====================================================================
# JÓVÁTÉTEL, PÉNZNYOMTATÁS ÉS VALUTAREFORM MŰVELETEK
# =====================================================================

async def impose_war_reparation(
    session: AsyncSession,
    payer_id: int,
    receiver_id: int,
    total_amount: float,
    rounds: int,
    war_name: str,
    current_round: int,
) -> WarReparation:
    """Új háborús jóvátételi kötelezettséget jegyez be két ország között."""
    clean_rounds = max(1, min(30, int(rounds)))
    clean_total = max(1000.0, float(total_amount))
    per_round = round(clean_total / clean_rounds, 2)

    rep = WarReparation(
        payer_id=payer_id,
        receiver_id=receiver_id,
        war_name=war_name[:100],
        total_amount=clean_total,
        remaining_amount=clean_total,
        per_round_amount=per_round,
        remaining_rounds=clean_rounds,
        is_active=True,
        missed_payments=0,
    )
    session.add(rep)
    await session.flush()

    payer = await session.get(Country, payer_id)
    receiver = await session.get(Country, receiver_id)
    session.add(
        RoundLog(
            round_number=current_round,
            country_id=payer_id,
            event_type="WAR_REPARATION_IMPOSED",
            description=(
                f"Háborús jóvátétel kivetve ({war_name}): "
                f"{payer.tag if payer else payer_id} → {receiver.tag if receiver else receiver_id} "
                f"összesen {format_currency(clean_total)} ({clean_rounds} körön át, {format_currency(per_round)}/kör)."
            ),
        )
    )
    return rep


async def print_money(
    session: AsyncSession,
    country: Country,
    amount: float,
    current_round: int,
    reason: str = "Fedezetlen bankjegy-kibocsátás",
) -> Dict[str, Any]:
    """
    Fedezetlen pénznyomtatás: azonnal feltölti a kincstárat, de rontja az aranyfedezetet
    és nemlineárisan növeli az inflációt (amely 50% felett hiperinflációs spirálba vált).
    """
    monetary = await get_or_create_monetary_state(session, country.id)
    gdp = max(100_000.0, float(country.gdp or 1_000_000.0))
    print_ratio = max(0.0, amount / gdp)

    spiral_mult = 1.0 + max(0.0, monetary.inflation_rate * 2.4) + (1.0 - monetary.gold_reserve_ratio) * 0.6
    inf_spike = (print_ratio ** 0.80) * 1.90 * spiral_mult

    old_inf = monetary.inflation_rate
    monetary.inflation_rate = round(clamp(old_inf + inf_spike, -0.05, 25.0), 4)
    monetary.money_printed_total = round((monetary.money_printed_total or 0.0) + amount, 2)
    monetary.gold_reserve_ratio = round(clamp(monetary.gold_reserve_ratio - print_ratio * 0.45, 0.02, 1.0), 3)

    country.treasury = float(country.treasury or 0.0) + amount

    session.add(
        RoundLog(
            round_number=current_round,
            country_id=country.id,
            event_type="MONEY_PRINTING",
            description=(
                f"{reason}: +{format_currency(amount)} nyomtatva. "
                f"Infláció: {old_inf * 100:.1f}% → {monetary.inflation_rate * 100:.1f}%."
            ),
        )
    )
    return {
        "printed": amount,
        "old_inflation": old_inf,
        "new_inflation": monetary.inflation_rate,
        "gold_reserve": monetary.gold_reserve_ratio,
    }


async def execute_currency_reform(
    session: AsyncSession,
    country: Country,
    current_round: int,
) -> Dict[str, Any]:
    """
    Valutareform (Rentenmark / aranyalapú stabilizáció):
    Megfékezi a vágtató vagy hiperinflációt, de komoly pénzügyi tartalékot vagy stabilizációs hitelt igényel.
    """
    monetary = await get_or_create_monetary_state(session, country.id)
    if monetary.inflation_rate < 0.08:
        return {"ok": False, "error": "Csak 8% feletti infláció esetén van szükség valutareformra."}

    gdp = max(100_000.0, float(country.gdp or 1_000_000.0))
    reform_cost = round(gdp * 0.08, 2)
    treasury = float(country.treasury or 0.0)

    used_loan = False
    if treasury >= reform_cost:
        country.treasury = treasury - reform_cost
    else:
        shortfall = reform_cost - max(0.0, treasury)
        country.treasury = 0.0
        country.national_debt = float(country.national_debt or 0.0) + shortfall
        used_loan = True

    old_inf = monetary.inflation_rate
    monetary.inflation_rate = 0.035
    monetary.gold_reserve_ratio = max(0.40, monetary.gold_reserve_ratio)
    country.stability = clamp((nz(country.stability, 0.5)) + 0.02, 0.0, 1.0)

    session.add(
        RoundLog(
            round_number=current_round,
            country_id=country.id,
            event_type="CURRENCY_REFORM",
            description=(
                f"Valutareform végrehajtva (költség: {format_currency(reform_cost)}). "
                f"Infláció stabilizálva: {old_inf * 100:.1f}% → 3.5%."
            ),
        )
    )
    return {
        "ok": True,
        "old_inflation": old_inf,
        "new_inflation": monetary.inflation_rate,
        "cost": reform_cost,
        "used_loan": used_loan,
    }


# =====================================================================
# KÖRZÁRÁSI FELDOLGOZÓK (Jóvátételek + Infláció + Világválság)
# =====================================================================

async def process_reparations_and_inflation_round(
    session: AsyncSession, current_round: int
) -> Dict[int, Dict[str, Any]]:
    """
    Körzáráskor levonja az esedékes háborús jóvátételeket, kezeli a fedezetlen
    hiányok miatti pénznyomtatást, és alkalmazza az inflációs spirál hatásait.
    """
    summary: Dict[int, Dict[str, Any]] = {}

    active_reps = (
        await session.scalars(select(WarReparation).where(WarReparation.is_active == True))
    ).all()

    for rep in active_reps:
        payer = await session.get(Country, rep.payer_id)
        receiver = await session.get(Country, rep.receiver_id)
        if not payer or not receiver:
            rep.is_active = False
            continue

        due = min(float(rep.per_round_amount), float(rep.remaining_amount))
        if due <= 0:
            rep.is_active = False
            continue

        payer_mon = await get_or_create_monetary_state(session, payer.id)
        payer_treasury = float(payer.treasury or 0.0)

        if payer_treasury >= due:
            payer.treasury = payer_treasury - due
            receiver.treasury = float(receiver.treasury or 0.0) + due
            rep.remaining_amount = round(max(0.0, rep.remaining_amount - due), 2)
            rep.remaining_rounds = max(0, rep.remaining_rounds - 1)
            paid_note = f"Jóvátétel kifizetve ({format_currency(due)} → {receiver.tag})"
        elif payer_mon.auto_monetize_deficit:
            shortfall = due - max(0.0, payer_treasury)
            await print_money(
                session,
                payer,
                shortfall,
                current_round,
                reason=f"Jóvátételi kényszer-pénznyomtatás ({receiver.tag} részére)",
            )
            payer.treasury = max(0.0, float(payer.treasury or 0.0) - due)
            receiver.treasury = float(receiver.treasury or 0.0) + due
            rep.remaining_amount = round(max(0.0, rep.remaining_amount - due), 2)
            rep.remaining_rounds = max(0, rep.remaining_rounds - 1)
            paid_note = f"Jóvátétel fedezetlen pénznyomtatásból fizetve ({format_currency(shortfall)} nyomtatva)"
        else:
            partial = max(0.0, payer_treasury)
            payer.treasury = 0.0
            receiver.treasury = float(receiver.treasury or 0.0) + partial
            rep.remaining_amount = round(max(0.0, rep.remaining_amount - partial), 2)
            rep.missed_payments += 1
            payer_mon.default_strikes += 1
            payer.stability = clamp((nz(payer.stability, 0.5)) - 0.03, 0.0, 1.0)
            paid_note = f"⚠️ {payer.name} nem tudta kifizetni a jóvátétel esedékes részletét."
            session.add(
                RoundLog(
                    round_number=current_round,
                    country_id=receiver.id,
                    event_type="REPARATION_DEFAULT",
                    description=(
                        f"{payer.name} ({payer.tag}) megtagadta / nem tudta kifizetni a jóvátételt "
                        f"({receiver.tag} felé, mulasztások: {rep.missed_payments})."
                    ),
                )
            )

        if rep.remaining_amount <= 0.01 or rep.remaining_rounds <= 0:
            rep.is_active = False

        summary.setdefault(payer.id, {"events": []})["events"].append(paid_note)

    countries = (await session.scalars(select(Country).where(Country.gdp > 0))).all()
    for c in countries:
        mon = await get_or_create_monetary_state(session, c.id)

        if (c.treasury or 0.0) < 0 and mon.auto_monetize_deficit:
            deficit = abs(float(c.treasury))
            c.treasury = 0.0
            await print_money(
                session,
                c,
                deficit,
                current_round,
                reason="Költségvetési hiány fedezetlen monetizációja",
            )
        else:
            cool_step = 0.012 if mon.inflation_rate <= 0.25 else 0.005
            mon.inflation_rate = round(max(0.015, mon.inflation_rate - cool_step), 4)
            mon.gold_reserve_ratio = round(clamp(mon.gold_reserve_ratio + 0.005, 0.02, 0.85), 3)

        fx = calculate_inflation_effects(mon.inflation_rate)
        if fx["stability_delta"] != 0.0:
            c.stability = clamp((nz(c.stability, 0.5)) + fx["stability_delta"], 0.0, 1.0)

        if (c.national_debt or 0.0) > 0 and fx["debt_erosion_rate"] > 0:
            c.national_debt = round(max(0.0, float(c.national_debt) * (1.0 - fx["debt_erosion_rate"])), 2)

        tier_code, tier_label = get_inflation_tier(mon.inflation_rate)
        entry = summary.setdefault(c.id, {"events": []})
        entry["inflation_rate"] = mon.inflation_rate
        entry["tier_code"] = tier_code
        entry["tier_label"] = tier_label

        if tier_code in ("galloping", "hyperinflation"):
            entry["events"].append(f"{tier_label} ({mon.inflation_rate * 100:.1f}%)")
            session.add(
                RoundLog(
                    round_number=current_round,
                    country_id=c.id,
                    event_type="HYPERINFLATION_ALERT",
                    description=f"{c.name} ({c.tag}): {tier_label} — aktuális infláció: {mon.inflation_rate * 100:.1f}%.",
                )
            )

    return summary


async def process_global_economy_round(session: AsyncSession, current_round: int) -> Dict[str, Any]:
    """
    Körzáráskor frissíti a világgazdasági buborékindexet a játékosok valódi gazdasági
    döntései alapján, és dinamikusan elindítja vagy enyhíti a világválságot.
    """
    state = await get_or_create_global_economy(session)
    countries = (await session.scalars(select(Country).where(Country.gdp > 0))).all()
    if not countries:
        return {"phase": state.phase, "bubble_index": state.bubble_index}

    sorted_by_gdp = sorted(countries, key=lambda c: float(c.gdp or 0.0), reverse=True)
    top_powers = sorted_by_gdp[:5]
    top_gdp_sum = sum(float(c.gdp or 0.0) for c in top_powers) or 1.0

    weighted_debt_ratio = sum(
        (float(c.national_debt or 0.0) / max(1.0, float(c.gdp or 1.0))) * float(c.gdp or 0.0)
        for c in top_powers
    ) / top_gdp_sum

    free_market_share = sum(
        float(c.gdp or 0.0) for c in top_powers if (c.economic_system or "hybrid") == "free_market"
    ) / top_gdp_sum

    fin_sum = float(
        (await session.scalar(select(func.coalesce(func.sum(Sector.output), 0.0)).where(Sector.name == "finance"))) or 0.0
    )
    all_sec_sum = float(
        (await session.scalar(select(func.coalesce(func.sum(Sector.output), 0.0)))) or 1.0
    )
    finance_share = fin_sum / max(1.0, all_sec_sum)

    active_trade_treaties = int(
        (await session.scalar(
            select(func.count(Treaty.id)).where(Treaty.is_active == True, Treaty.treaty_type == "trade")
        )) or 0
    )

    active_rep_count = int(
        (await session.scalar(select(func.count(WarReparation.id)).where(WarReparation.is_active == True))) or 0
    )

    state.rounds_in_phase += 1
    event_banner = None

    if state.phase in ("boom", "overheated"):
        bubble_delta = (
            3.5
            + (weighted_debt_ratio * 10.0)
            + (free_market_share * 4.5)
            + max(0.0, (finance_share - 0.14) * 35.0)
            + (state.protectionism_heat * 2.5)
            + min(3.0, active_rep_count * 0.8)
            - min(2.0, active_trade_treaties * 0.3)
        )
        # A tőzsdei spekuláció akkor is fúvódik, ha a nagyhatalmak nem adósodnak el: játékosi
        # beavatkozás nélkül (22-es kezdő indexről) a krach a 15. kör táján (1936) jön. Kereskedelmi szerződések
        # lassítják, adósság, szabadpiac és jóvátételek gyorsítják.

        state.bubble_index = round(clamp(state.bubble_index + bubble_delta, 0.0, 100.0), 1)
        state.protectionism_heat = max(0.0, round(state.protectionism_heat - 0.3, 2))

        if state.bubble_index >= 78.0:
            raw_sev = 0.45 + ((state.bubble_index - 70.0) / 30.0) * 0.65 + (weighted_debt_ratio * 0.55)
            state.crisis_severity = round(clamp(raw_sev, 0.35, 1.55), 2)
            state.phase = "depression"
            state.rounds_in_phase = 0
            state.crisis_occurred = True
            event_banner = (
                f"🚨 **Tőzsdekrach: kitört a világválság.** "
                f"(Súlyosság: `{state.crisis_severity:.2f}x` | Buborékindex: `{state.bubble_index:.0f}/100`)"
            )
        elif state.bubble_index >= 55.0 and state.phase == "boom":
            state.phase = "overheated"
            state.rounds_in_phase = 0
            event_banner = "⚠️ **Túlfűtött a világpiac.** A spekulációs buborék veszélyesen nagyra nőtt."

    elif state.phase == "depression":
        recovery_step = (
            0.16
            + min(0.10, active_trade_treaties * 0.015)
            - min(0.10, weighted_debt_ratio * 0.12)
            - min(0.08, state.protectionism_heat * 0.04)
        )
        recovery_step = clamp(recovery_step, 0.05, 0.30)
        state.crisis_severity = round(max(0.0, state.crisis_severity - recovery_step), 2)
        state.bubble_index = round(max(15.0, state.bubble_index - 12.0), 1)
        state.protectionism_heat = max(0.0, round(state.protectionism_heat - 0.25, 2))

        if state.crisis_severity <= 0.25 or state.rounds_in_phase >= 6:
            state.phase = "recovery"
            state.crisis_severity = 0.0
            state.rounds_in_phase = 0
            event_banner = "🌤️ **Túl vagyunk a válság mélypontján.** Elindult a kilábalás."

    else:  # recovery
        state.bubble_index = round(clamp(state.bubble_index + 1.5, 15.0, 45.0), 1)
        if state.rounds_in_phase >= 2:
            state.phase = "boom"
            state.rounds_in_phase = 0

    if event_banner:
        for c in countries:
            session.add(
                RoundLog(
                    round_number=current_round,
                    country_id=c.id,
                    event_type="GLOBAL_CRISIS",
                    description=event_banner,
                )
            )

    return {
        "phase": state.phase,
        "phase_label": PHASE_LABELS.get(state.phase, state.phase),
        "bubble_index": state.bubble_index,
        "crisis_severity": state.crisis_severity,
        "event_banner": event_banner,
    }
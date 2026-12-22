"""Várható körzárás: a kör zárásának pénzügyi számítása próbaképp, mentés nélkül.

Saját, soha el nem mentett munkamenetben futtatja ugyanazokat a képleteket, mint a
round_manager, majd mindent visszagörget. Az élő játékállapotot nem módosítja.
"""
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from database.engine import SessionLocal
from database.models import Country, GameState, Treaty
from simulation.economy import calculate_gdp_growth, calculate_sector_output, calculate_budget
from simulation.modifiers import calculate_modifier_sum, ModifierType
from simulation.utils import clamp


async def varhato_kor(country_id: int) -> Optional[Dict[str, Any]]:
    """A következő körzárás várható pénzmozgásai az adott országra (ugyanabban a pénznemben)."""
    async with SessionLocal() as s:
        try:
            # autoflush nélkül: a próbaszámítás módosításai nem jutnak el az adatbázisig
            with s.no_autoflush:
                return await _szamol(s, country_id)
        finally:
            await s.rollback()


async def _szamol(s, country_id: int) -> Optional[Dict[str, Any]]:
    gs = await s.scalar(select(GameState).limit(1))
    years = float(gs.game_years_per_round or 1.0) if gs else 1.0
    country = await s.scalar(
        select(Country).where(Country.id == country_id).options(selectinload(Country.sectors))
    )
    if not country or (country.status or "active") in ("dissolved", "resistance"):
        return None

    treasury0 = float(country.treasury or 0.0)
    old_gdp = float(country.gdp or 0.0)

    growth_mods = await calculate_modifier_sum(country.id, ModifierType.GROWTH, s)
    growth = await calculate_gdp_growth(country, growth_mods, s)
    pre_sum = sum(float(x.output or 0.0) for x in country.sectors)
    invest_excess = clamp(pre_sum - old_gdp, 0.0, old_gdp * 0.10) if old_gdp > 0 else 0.0
    new_gdp = (old_gdp + invest_excess) * (1 + growth * years)

    sector_results = {}
    for sec in country.sectors:
        sector_results[sec.name] = await calculate_sector_output(country, sec, years, s)
    raw = sum(r["output"] for r in sector_results.values())
    if raw > 0 and new_gdp > 0:
        k = new_gdp / raw
        for r in sector_results.values():
            r["output"] *= k
            r["tax"] *= k

    b = await calculate_budget(country, sector_results, years, session=s, round_number=None)

    tetelek = {"koltsegvetes": b["balance"]}

    # Hadsereg: ha a fenntartás több, mint a hadügyi keret, a különbség a kincstárból megy
    try:
        from cogs.military import calculate_military_summary
        summ = await calculate_military_summary(s, country)
        upkeep = round(float(summ["upkeep"]) * years, 2)
    except Exception:
        upkeep = 0.0
    tetelek["hadsereg_potlas"] = -max(0.0, upkeep - float(b["expense_military"]))

    # Alattvalók adója (be és ki)
    from simulation.subjects import tribute_for_round
    ado_ki = tribute_for_round(country, years) if country.overlord_id else 0.0
    alattvalok = (await s.scalars(select(Country).where(Country.overlord_id == country.id))).all()
    ado_be = sum(tribute_for_round(x, years) for x in alattvalok if (x.status or "active") != "dissolved")
    tetelek["alattvalo_ado_be"] = ado_be
    tetelek["ado_az_urnak"] = -ado_ki

    # Jóvátétel
    try:
        from simulation.crisis import WarReparation
        reps = (await s.scalars(select(WarReparation).where(WarReparation.is_active == True))).all()
        fiz = sum(min(float(r.per_round_amount), float(r.remaining_amount)) for r in reps if r.payer_id == country.id)
        kap = sum(min(float(r.per_round_amount), float(r.remaining_amount)) for r in reps if r.receiver_id == country.id)
    except Exception:
        fiz = kap = 0.0
    tetelek["jovatetel"] = kap - fiz

    # Békebeli megszállások: elvont adó, illetve bevétel mínusz költség
    from simulation.megszallas import varhato_penz
    tetelek["megszallas"] = await varhato_penz(s, country.id, years, b["income_tax"])

    from simulation.nepszovetseg import kolcson, torleszto
    k = await kolcson(s, country.id)
    if k and k.kezdet_kor < (gs.current_round if gs else 0):
        tetelek["nsz_kolcson"] = -sum(torleszto(k, years))

    # Nyersanyag-szerződések
    try:
        from cogs.trade import TradeContract
        rnd = gs.current_round if gs else 1
        cs = (await s.scalars(select(TradeContract).where(
            TradeContract.is_active == True, TradeContract.expires_round > rnd))).all()
        from simulation.nepszovetseg import elo_szerzodesek
        keresk = 0.0
        for c in await elo_szerzodesek(s, list(cs)):
            if c.seller_id == country.id:
                keresk += float(c.price_per_round or 0.0)
            elif c.buyer_id == country.id:
                van = await s.scalar(select(Treaty).where(
                    Treaty.is_active == True, Treaty.treaty_type == "trade",
                    ((Treaty.country_a_id == c.buyer_id) & (Treaty.country_b_id == c.seller_id))
                    | ((Treaty.country_a_id == c.seller_id) & (Treaty.country_b_id == c.buyer_id))))
                keresk -= float(c.price_per_round or 0.0) * (1.03 if van else 1.06)
    except Exception:
        keresk = 0.0
    tetelek["szerzodesek"] = keresk

    # Elfolyás: a GDP 25%-a feletti kincstár 20%-a
    t = treasury0 + b["balance"]
    elfolyas = max(0.0, t - new_gdp * 0.25) * 0.20 * years if new_gdp > 0 else 0.0
    tetelek["elfolyas"] = -elfolyas

    # Hadianyag-gyártás (a gyártósorok körzáráskor fizetnek, a megmaradt pénz erejéig)
    try:
        from database.models import HadiiparAllapot
        from simulation import hadiipar as hi
        a = await s.get(HadiiparAllapot, country.id)
        if a is not None and sum(hi.sorok(a).values()) > 0:
            gy = await hi.terv(s, country, a, penz=max(0.0, treasury0 + sum(tetelek.values())))
            tetelek["hadianyag"] = -gy["koltseg"]
    except Exception:
        pass

    netto = sum(tetelek.values())
    return {
        "kor": gs.current_round if gs else 0,
        "gdp_most": old_gdp,
        "gdp_varhato": new_gdp,
        "novekedes": growth,
        "kincstar_most": treasury0,
        "kincstar_varhato": treasury0 + netto,
        "bevetel": b["total_income"],
        "bevetel_ado": b["income_tax"],
        "bevetel_allami": b["income_sector"],
        "bevetel_kereskedelem": b["income_trade"],
        "kiadas": b["total_expenses"],
        "kiadas_bontas": {
            "Közigazgatás és jólét": b["expense_civil"] + b["expense_hoard_drag"],
            "Hadügy": b["expense_military"],
            "Oktatás": b["expense_education"],
            "Egészségügy": b["expense_healthcare"],
            "Infrastruktúra": b["expense_infrastructure"],
            "Kutatás": b["expense_research"],
            "Adósság kamata": b["expense_debt"],
        },
        "potolt_padlok": b.get("underfunded_floors") or [],
        "tetelek": tetelek,
        "netto": netto,
        "adossag": float(country.national_debt or 0.0),
    }

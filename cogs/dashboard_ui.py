import datetime
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select, desc, or_, func
from sqlalchemy.orm import selectinload

from database.engine import get_session
from database.models import (
    Country,
    GameState,
    Sector,
    Budget,
    Modifier,
    RoundLog,
    InternalAffair,
    Treaty,
)
from utils.formatters import (
    format_currency,
    format_percentage,
    format_population,
    create_progress_bar,
)
from simulation.utils import clamp
from cogs.country import country_autocomplete


GOV_LABELS_HU = {
    "democracy": "🏛️ Parlamentáris demokrácia",
    "fascism": "🦅 Totalitárius nacionalizmus / fasizmus",
    "communism": "☭ Kommunizmus / tanácsrendszer",
    "authoritarian": "👑 Autoriter / Monarchia",
    "monarchy": "👑 Monarchia",
}

ECON_LABELS_HU = {
    "free_market": "🏛️ Szabadpiaci kapitalizmus",
    "hybrid": "⚖️ Vegyes / irányított gazdaság",
    "planned": "🏭 Állami tervgazdaság",
}

SECTOR_LABELS_HU = {
    "agriculture": "🌾 Mezőgazdaság",
    "industry": "🏭 Nehéz- és feldolgozóipar",
    "energy": "⚡ Energiaipar",
    "technology": "🔬 Tudomány és technológia",
    "finance": "🏦 Pénzügy és bankrendszer",
    "military_industry": "⚔️ Hadiipar",
    "services": "🛒 Kereskedelem és szolgáltatások",
    "mining": "⛏️ Bányászat és nyersanyag",
}

DOCTRINE_LABELS_HU = {
    "trench_defense": "🛡️ Állásháborús védelem",
    "mobile_warfare": "⚡ Villámháborús manőverezés",
    "mass_assault": "🚩 Tömegroham doktrína",
    "grand_fleet": "⚓ Nagyflotta doktrína",
}


async def _build_tab_embed(country_id: int, tab: str) -> discord.Embed:
    """Felépíti a kiválasztott lapfülhöz tartozó részletes, magyar nyelvű Discord Embedet."""
    async with get_session() as session:
        stmt = (
            select(Country)
            .options(
                selectinload(Country.sectors),
                selectinload(Country.budgets),
                selectinload(Country.modifiers),
                selectinload(Country.internal_affairs),
            )
            .where(Country.id == country_id)
        )
        country = await session.scalar(stmt)
        if not country:
            return discord.Embed(
                title="❌ Hiba",
                description="Az ország nem található az adatbázisban.",
                color=discord.Color.red(),
            )

        gs = await session.scalar(select(GameState).limit(1))
        cur_round = gs.current_round if gs else 0
        game_years_per_round = float(gs.game_years_per_round or 0.5) if gs else 0.5
        game_year = (gs.start_year + int(cur_round * game_years_per_round)) if gs else 1936
        sym = country.currency_symbol or "$"

        # Opcionális almodul-adatok biztonságos lekérdezése
        pp_val = 50.0
        pp_gain = 12.0
        ruling_party = "Nemzeti Kormány"
        opposition = 0.20
        try:
            from cogs.internal_affairs import PoliticalProfile
            prof = await session.scalar(
                select(PoliticalProfile).where(PoliticalProfile.country_id == country.id)
            )
            if prof:
                pp_val = float(prof.political_power or 0.0)
                ruling_party = prof.ruling_party or "Nemzeti Kormány"
                opposition = float(prof.opposition_strength or 0.20)
            stab = float(country.stability or 0.5)
            corr = float(country.corruption or 0.3)
            lit = float(country.literacy_rate or 0.5)
            pp_gain = clamp(10.0 + (stab * 12.0) + (lit * 5.0) - (corr * 8.0), 3.0, 28.0)
        except Exception:
            pass

        mil_summary = {
            "active_total": 0,
            "reserve_total": 0,
            "training_total": 0,
            "effective_power": 0.0,
            "units": [],
            "variants": [],
        }
        mil_profile = None
        mil_units = []
        try:
            from cogs.military import UNIT_CATALOG, calculate_military_summary

            mil_summary = await calculate_military_summary(session, country)
            mil_profile = mil_summary.get("profile")
            mil_units = mil_summary.get("units", [])
        except Exception:
            UNIT_CATALOG = {}

        active_wars = []
        try:
            from cogs.war import War
            active_wars = (
                await session.scalars(
                    select(War).where(
                        War.status == "active",
                        or_(War.attacker_id == country.id, War.defender_id == country.id),
                    )
                )
            ).all()
        except Exception:
            pass

        footer_text = f"Kör #{cur_round} ({game_year}) • {country.name} [{country.tag}] • Válts lapfület az alsó gombokkal"

        # =================================================================
        # 1. LAPFÜL: ÁTTEKINTÉS (FŐOLDAL)
        # =================================================================
        if tab == "overview":
            gov_label = GOV_LABELS_HU.get((country.government_type or "").lower(), country.government_type)
            econ_label = ECON_LABELS_HU.get((country.economic_system or "").lower(), country.economic_system)
            debt_ratio = ((country.national_debt or 0.0) / country.gdp * 100.0) if (country.gdp or 0) > 0 else 0.0

            war_banner = (
                f"🚨 **AKTÍV HÁBORÚ ({len(active_wars)} db)**"
                if active_wars
                else "🕊️ Békeállapot"
            )

            embed = discord.Embed(
                title=f"🏛️ Államvezetési irányítópult — {country.name} ({country.tag})",
                description=(
                    f"**Államforma:** {gov_label} | **Gazdaság:** {econ_label}\n"
                    f"**Külpolitikai státusz:** {war_banner} | **Kormányzó erő:** {ruling_party}"
                ),
                color=discord.Color.red() if active_wars else discord.Color.gold(),
            )

            embed.add_field(
                name="💰 Pénzügy és gazdaság",
                value=(
                    f"• **GDP:** `{format_currency(country.gdp or 0, sym)}` ({format_percentage(country.gdp_growth_rate or 0)})\n"
                    f"• **Kincstár:** `{format_currency(country.treasury or 0, sym)}`\n"
                    f"• **Államadósság:** `{format_currency(country.national_debt or 0, sym)}` (`{debt_ratio:.1f}%` GDP)\n"
                    f"• **Adókulcs:** `{(country.tax_rate or 0.25) * 100:.1f}%`"
                ),
                inline=True,
            )

            embed.add_field(
                name="👥 Társadalom és fejlettség",
                value=(
                    f"• **Lakosság:** `{format_population(country.total_population or 0)}`\n"
                    f"• **Írástudás:** `{(country.literacy_rate or 0.5) * 100:.1f}%` | **Városiasodás:** `{(country.urbanization_rate or 0.3) * 100:.1f}%`\n"
                    f"• **Technológia:** `{country.technology_level or 3.0:.2f} / 10.0`\n"
                    f"• **Infrastruktúra:** `{country.infrastructure_level or 3.0:.2f} / 10.0`"
                ),
                inline=True,
            )

            stab_bar = create_progress_bar(country.stability or 0.5, 1.0, length=8)
            corr_bar = create_progress_bar(country.corruption or 0.3, 1.0, length=8)
            embed.add_field(
                name="⚖️ Belpolitikai egyensúly",
                value=(
                    f"• **Stabilitás:** {stab_bar}\n"
                    f"• **Korrupció:** {corr_bar}\n"
                    f"• **Politikai Erő (PP):** `{pp_val:.1f} / 200` *(+{pp_gain:.1f}/kör)*"
                ),
                inline=False,
            )

            tier_map = {"austerity": "Tartalékos", "standard": "Szabványos", "elite": "Elit / gárda"}
            tier_txt = tier_map.get(getattr(mil_profile, "equipment_tier", "standard"), "Szabványos")
            act_u = mil_summary.get("active_total", mil_summary.get("active_units", 0))
            res_u = mil_summary.get("reserve_total", mil_summary.get("reserve_units", 0))
            trn_u = mil_summary.get("training_total", mil_summary.get("training_units", 0))
            tot_p = mil_summary.get("effective_power", mil_summary.get("total_power", 0.0))
            ann_upk = float(mil_summary.get("annual_upkeep", mil_summary.get("upkeep", 0.0)) or 0.0)
            per_upk = ann_upk * game_years_per_round
            embed.add_field(
                name="⚔️ Védelmi összefoglaló",
                value=(
                    f"• **Aktív haderő:** `{act_u}` egység "
                    f"(Tartalék: `{res_u}`, Kiképzés alatt: `{trn_u}`)\n"
                    f"• **Becsült harcérték:** `{tot_p:,.1f}` | **Felszereltség:** {tier_txt}\n"
                    f"• **Haderő-fenntartás:** `{format_currency(ann_upk, sym)}/év` (`{format_currency(per_upk, sym)}/kör`)"
                ),
                inline=False,
            )

            embed.set_footer(text=footer_text)
            return embed

        # =================================================================
        # 2. LAPFÜL: GAZDASÁG, SZEKTOROK ÉS NYERSANYAGOK
        # =================================================================
        if tab == "economy":
            embed = discord.Embed(
                title=f"💰 Gazdaság és termelés — {country.name} ({country.tag})",
                color=discord.Color.green(),
            )

            # Építési kapacitás és költségvetési terv
            infra = float(country.infrastructure_level or 3.0)
            gdp_val = max(500_000.0, float(country.gdp or 1_000_000.0))
            infra = float(country.infrastructure_level or 3.0)
            ind_out = sum(
                float(s.output or 0.0)
                for s in (country.sectors or [])
                if getattr(s, "name", "") in ("industry", "military_industry")
            )
            industry_share = clamp(ind_out / gdp_val, 0.0, 0.60)
            max_cap = gdp_val * (0.15 + (infra * 0.02) + (industry_share * 0.25))
            used_cap = 0.0
            budget_lines = "Alapértelmezett költségvetési kulcsok aktívak."
            try:
                from cogs.economy_actions import RoundInvestment
                from simulation.economy import get_or_create_economic_policy

                used_cap = float(
                    (
                        await session.scalar(
                            select(func.coalesce(func.sum(RoundInvestment.amount), 0.0)).where(
                                RoundInvestment.country_id == country.id,
                                RoundInvestment.round_number == cur_round,
                            )
                        )
                    )
                    or 0.0
                )
                pol = await get_or_create_economic_policy(session, country.id)
                budget_lines = (
                    f"🪖 Hadügy: `{pol.military_ratio*100:.1f}%` | 🏥 Jólét: `{pol.welfare_ratio*100:.1f}%` | "
                    f"🎓 Oktatás: `{pol.education_ratio*100:.1f}%`\n"
                    f"🩺 EÜ: `{pol.healthcare_ratio*100:.1f}%` | 🛤️ Infra: `{pol.infrastructure_ratio*100:.1f}%` | "
                    f"🔬 Kutatás: `{pol.research_ratio*100:.1f}%`"
                )
            except Exception:
                pass

            rem_cap = max(0.0, max_cap - used_cap)
            embed.add_field(
                name=f"🏗️ Építési kapacitás (Kör #{cur_round})",
                value=(
                    f"Szabad keret: **{format_currency(rem_cap, sym)}** / `{format_currency(max_cap, sym)}`\n"
                    f"*Használd az `/economy invest` parancsot a beruházásokhoz.*"
                ),
                inline=False,
            )

            embed.add_field(
                name="📑 Költségvetési arányok (% GDP / kör)",
                value=budget_lines,
                inline=False,
            )

            # Legutóbbi kör költségvetési egyenlege + Monetáris & Világgazdasági állapot
            fin_parts = []
            if country.budgets:
                last_b = sorted(country.budgets, key=lambda b: b.round_number)[-1]
                fin_parts.append(
                    f"• **Utolsó elszámolás (Kör #{last_b.round_number}):** "
                    f"Bevétel `{format_currency(last_b.total_income, sym)}` | "
                    f"Kiadás `{format_currency(last_b.total_expenses, sym)}` | "
                    f"Egyenleg `{format_currency(last_b.balance, sym)}`"
                )
            try:
                from simulation.crisis import get_or_create_monetary_state, get_or_create_global_economy, PHASE_LABELS
                mon = await get_or_create_monetary_state(session, country.id)
                g_eco = await get_or_create_global_economy(session)
                phase_lbl = PHASE_LABELS.get(g_eco.phase, g_eco.phase)
                fin_parts.append(
                    f"• **Infláció:** `{(mon.inflation_rate or 0.025)*100:.1f}%` | "
                    f"**Aranyfedezet:** `{(mon.gold_reserve_ratio or 0.45)*100:.0f}%` | "
                    f"**Világgazdaság:** {phase_lbl}"
                )
            except Exception:
                fin_parts.append("• Monetáris / világgazdasági adatok nem elérhetők.")

            if (country.treasury or 0.0) > (country.gdp or 0.0) * 0.50:
                fin_parts.append("⚠️ **Parlagon heverő tartalék (>50% GDP):** `3%/év` erózió!")

            embed.add_field(name="📊 Pénzügyi Mérleg & Valuta", value="\n".join(fin_parts), inline=False)

            # Nyersanyagok
            try:
                from simulation.economy import get_country_resources
                res = await get_country_resources(session, country.id)
                res_txt = (
                    f"🔩 Acél: `{res['steel']:.0f}` | 🛢️ Olaj: `{res['oil']:.0f}` | 🪙 Alumínium: `{res['aluminium']:.0f}`\n"
                    f"⚙️ Volfrám: `{res['tungsten']:.0f}` | 🛡️ Króm: `{res['chromium']:.0f}` | 🌳 Kaucsuk: `{res['rubber']:.0f}`"
                )
            except Exception:
                res_txt = "Nyersanyagadatok nem elérhetők."
            embed.add_field(name="⛏️ Stratégiai nyersanyag-egyenleg", value=res_txt, inline=False)

            # Szektorok tömör listája
            if country.sectors:
                sec_lines = []
                for s in sorted(country.sectors, key=lambda x: x.output or 0, reverse=True):
                    lbl = SECTOR_LABELS_HU.get(s.name, s.name.title())
                    sec_lines.append(
                        f"{lbl}: **{format_currency(s.output or 0, sym)}** "
                        f"*(Hatékonyság: `{(s.efficiency or 0.5)*100:.0f}%`, Fogl.: `{(s.employment or 0)*100:.0f}%`)*"
                    )
                embed.add_field(name="🏭 Gazdasági szektorok", value="\n".join(sec_lines)[:1024], inline=False)

            embed.add_field(
                name="💡 Hasznos Parancsok",
                value="`/economy invest` *(ÉK túlpörgetés: 2.2×/3.5×/5.0×)* | `/economy prestige` | `/economy gold_reserve` | `/economy foreign_aid`",
                inline=False,
            )

            embed.set_footer(text=footer_text)
            return embed

        # =================================================================
        # 3. LAPFÜL: BELPOLITIKA, MÓDOSÍTÓK ÉS RP-ÜGYEK
        # =================================================================
        if tab == "politics":
            gov_label = GOV_LABELS_HU.get((country.government_type or "").lower(), country.government_type)
            embed = discord.Embed(
                title=f"📜 Belpolitika és módosítók — {country.name} ({country.tag})",
                description=(
                    f"**Államforma:** {gov_label}\n"
                    f"**Kormányzó párt / erő:** {ruling_party} | **Belső ellenzék:** `{opposition*100:.0f}%`\n"
                    f"**Politikai Erő (PP):** `{pp_val:.1f} / 200` *(+{pp_gain:.1f}/kör)*"
                ),
                color=discord.Color.dark_gold(),
            )

            active_mods = [m for m in country.modifiers if m.is_active]
            if active_mods:
                mod_lines = []
                for m in active_mods[:10]:
                    exp = f"Kör #{m.expires_round}-ig" if m.expires_round else "Állandó"
                    mod_lines.append(f"• **{m.name}** (`{m.modifier_type}`: `{m.value:+.3f}`) — *{exp}*")
                embed.add_field(name=f"⚙️ Aktív módosítók ({len(active_mods)} db)", value="\n".join(mod_lines)[:1024], inline=False)
            else:
                embed.add_field(name="⚙️ Aktív módosítók", value="Nincs aktív módosító.", inline=False)

            affairs = sorted(country.internal_affairs, key=lambda a: a.id, reverse=True)[:4]
            if affairs:
                aff_lines = [
                    f"• `#{a.id}` **{a.title}** [{a.status}] *(Kör #{a.round_number})*"
                    for a in affairs
                ]
                embed.add_field(name="📋 Legutóbbi RP-ügyek (`/belpolitika`)", value="\n".join(aff_lines), inline=False)
            else:
                embed.add_field(name="📋 Legutóbbi RP-ügyek", value="Még nincs rögzített RP-ügy.", inline=False)

            embed.set_footer(text=footer_text)
            return embed

        # =================================================================
        # 4. LAPFÜL: HADSEREG ÉS HÁBORÚK
        # =================================================================
        if tab == "military":
            embed = discord.Embed(
                title=f"⚔️ Haderő és hadműveletek — {country.name} ({country.tag})",
                color=discord.Color.dark_red(),
            )

            if mil_profile:
                doc_txt = DOCTRINE_LABELS_HU.get(mil_profile.doctrine, mil_profile.doctrine)
                tier_map = {"austerity": "Tartalékos / spórolós", "standard": "Szabványos", "elite": "Elit / gárda"}
                focus_map = {
                    "balanced": "Kiegyensúlyozott",
                    "firepower_heavy": "Tűzerő-fókuszú",
                    "mobility_recon": "Mozgékonyság & felderítés",
                    "fortress_guard": "Erőd- és légvédelmi",
                }
                tier_txt = tier_map.get(getattr(mil_profile, "equipment_tier", "standard"), "Szabványos")
                focus_txt = focus_map.get(getattr(mil_profile, "support_focus", "balanced"), "Kiegyensúlyozott")
                treaty_txt = "🚫 Békeszerződéses korlátozás alatt" if mil_profile.treaty_restricted else "✅ Szabad fegyverkezés"
                ann_upk = float(mil_summary.get("annual_upkeep", mil_summary.get("upkeep", 0.0)) or 0.0)
                per_upk = ann_upk * game_years_per_round
                embed.add_field(
                    name="🎖️ Vezérkari állapot",
                    value=(
                        f"• **Doktrína:** {doc_txt}\n"
                        f"• **Felszereltség:** {tier_txt} | **Fókusz:** {focus_txt}\n"
                        f"• **Sorozás:** `{(mil_profile.conscription_rate or 0.015)*100:.1f}%` | **Erődítések:** `{mil_profile.fortification_level}/10` | **Lojalitás:** `{(mil_profile.loyalty or 0.8)*100:.0f}%`\n"
                        f"• **Fenntartás:** `{format_currency(ann_upk, sym)}/év` (`{format_currency(per_upk, sym)}/kör`) | **Státusz:** {treaty_txt}"
                    ),
                    inline=False,
                )

            u_lines = []
            for v in mil_summary.get("variants", []):
                tot = (v.active_count or 0) + (v.reserve_count or 0) + (v.training_count or 0)
                if tot <= 0:
                    continue
                u_lines.append(
                    f"• ⭐ **{v.custom_name}:** Aktív `{v.active_count}` | Tartalék `{v.reserve_count}` | Kiképzés `{v.training_count}`"
                )
            if mil_units:
                for u in mil_units:
                    tot = (u.active_count or 0) + (u.reserve_count or 0) + (u.training_count or 0)
                    if tot <= 0:
                        continue
                    u_name = UNIT_CATALOG.get(u.unit_code, {}).get("name", u.unit_code)
                    u_lines.append(
                        f"• **{u_name}:** Aktív `{u.active_count}` | Tartalék `{u.reserve_count}` | Kiképzés `{u.training_count}`"
                    )
            tot_p = mil_summary.get("effective_power", mil_summary.get("total_power", 0.0))
            embed.add_field(
                name=f"🪖 Hadosztályok és flotta (összharcérték: {tot_p:,.1f})",
                value="\n".join(u_lines)[:1024] if u_lines else "Nincs hadrendbe állított egység.",
                inline=False,
            )
            if active_wars:
                w_lines = []
                for w in active_wars:
                    side = "Támadó" if w.attacker_id == country.id else "Védekező"
                    w_lines.append(
                        f"• **#{w.id} {w.name}** ({side}) — Ütem: `{w.battle_turn}` | "
                        f"Pontszám: Támadó `{w.attacker_war_score:.0f}` vs Védő `{w.defender_war_score:.0f}`"
                    )
                embed.add_field(name="🔥 Aktív háborúk (`/war status`)", value="\n".join(w_lines)[:1024], inline=False)

            embed.set_footer(text=footer_text)
            return embed

        # =================================================================
        # 5. LAPFÜL: KUTATÁS-FEJLESZTÉS
        # =================================================================
        if tab == "research":
            embed = discord.Embed(
                title=f"🔬 Kutatás-fejlesztés — {country.name} ({country.tag})",
                description=f"Általános technológiai fejlettség: **{country.technology_level or 3.0:.2f} / 10.0**",
                color=discord.Color.blue(),
            )
            try:
                from cogs.research import ResearchProfile, ResearchProject, TECH_TREE, MAX_TECH_LEVEL, calculate_daily_rp
                r_prof = await session.scalar(
                    select(ResearchProfile).where(ResearchProfile.country_id == country.id)
                )
                if r_prof:
                    rp_per_round = await calculate_daily_rp(session, country, r_prof)
                    embed.description = (
                        f"Általános technológiai fejlettség: **{country.technology_level or 3.0:.2f} / 10.0**\n"
                        f"Körönkénti K+F termelés: **`{rp_per_round:.1f} RP/kör`**"
                    )
                    branches = [
                        ("infantry_weapons", r_prof.infantry_weapons),
                        ("armor_mechanization", r_prof.armor_mechanization),
                        ("aviation_radar", r_prof.aviation_radar),
                        ("naval_engineering", r_prof.naval_engineering),
                        ("industry_logistics", r_prof.industry_logistics),
                        ("rocketry_nuclear", r_prof.rocketry_nuclear),
                        ("electronics_intel", r_prof.electronics_intel),
                        ("economy_medicine", r_prof.economy_medicine),
                    ]
                    b_lines = []
                    for b_key, lvl in branches:
                        b_meta = TECH_TREE.get(b_key, {})
                        b_name = b_meta.get("name", b_key)
                        lvl_title = b_meta.get("levels", {}).get(lvl, ("Alapszint", ""))[0]
                        b_lines.append(f"• **{b_name}:** `{lvl}/{MAX_TECH_LEVEL}` — *{lvl_title}*")
                    embed.add_field(
                        name=f"🌳 Kutatási szakágak (fókusz: `{r_prof.research_focus}`)",
                        value="\n".join(b_lines)[:1024],
                        inline=False,
                    )
                else:
                    embed.add_field(
                        name="🌳 Kutatási szakágak",
                        value=f"Minden szakág **1/{MAX_TECH_LEVEL}** alapszinten áll (`/research tree`).",
                        inline=False,
                    )

                projects = (
                    await session.scalars(
                        select(ResearchProject).where(
                            ResearchProject.country_id == country.id,
                            ResearchProject.is_active == True,
                        )
                    )
                ).all()
                if projects:
                    p_lines = []
                    for p in projects:
                        b_short = TECH_TREE.get(p.branch, {}).get("short", p.branch)
                        bar = create_progress_bar(p.progress_rp or 0, p.required_rp or 100, length=8)
                        lic = " *(Licenc)*" if p.is_licensed else ""
                        p_lines.append(f"• **{b_short} ({p.target_level}. szint)**{lic}: {bar}")
                    embed.add_field(name="⏳ Folyamatban lévő projektek", value="\n".join(p_lines), inline=False)
                else:
                    embed.add_field(name="⏳ Folyamatban lévő projektek", value="Nincs aktív kutatási projekt.", inline=False)
            except Exception:
                embed.description = "A kutatási modul adatai jelenleg nem elérhetők."

            embed.set_footer(text=footer_text)
            return embed

        # =================================================================
        # 6. LAPFÜL: DIPLOMÁCIA ÉS KÖRNAPLÓ
        # =================================================================
        embed = discord.Embed(
            title=f"🤝 Diplomácia és körtörténet — {country.name} ({country.tag})",
            color=discord.Color.teal(),
        )

        treaties = (
            await session.scalars(
                select(Treaty).where(
                    Treaty.is_active == True,
                    or_(Treaty.country_a_id == country.id, Treaty.country_b_id == country.id),
                )
            )
        ).all()
        if treaties:
            t_lines = []
            for t in treaties[:8]:
                other_id = t.country_b_id if t.country_a_id == country.id else t.country_a_id
                other = await session.scalar(select(Country).where(Country.id == other_id))
                other_lbl = f"{other.name} ({other.tag})" if other else f"ID:{other_id}"
                exp = f"Kör #{t.expires_round}-ig" if t.expires_round else "Határozatlan"
                t_lines.append(f"• `#{t.id}` **{t.treaty_type}** ↔ {other_lbl} *({exp})*")
            embed.add_field(name=f"📜 Aktív szerződések ({len(treaties)} db)", value="\n".join(t_lines), inline=False)
        else:
            embed.add_field(name="📜 Aktív szerződések", value="Nincs aktív kétoldalú szerződés.", inline=False)

        # Szervezetek
        try:
            from cogs.organizations import Organization, OrganizationMember
            memberships = (
                await session.scalars(
                    select(OrganizationMember).where(OrganizationMember.country_id == country.id)
                )
            ).all()
            if memberships:
                org_lines = []
                for m in memberships:
                    org = await session.scalar(select(Organization).where(Organization.id == m.org_id))
                    if org and org.is_active:
                        org_lines.append(f"• **{org.name} (`{org.tag}`)** — Szerep: `{m.role}`")
                if org_lines:
                    embed.add_field(name="🌐 Nemzetközi szervezetek", value="\n".join(org_lines), inline=False)
        except Exception:
            pass

        # Utolsó 4 körnapló esemény
        logs = (
            await session.scalars(
                select(RoundLog)
                .where(RoundLog.country_id == country.id)
                .order_by(desc(RoundLog.round_number), desc(RoundLog.id))
                .limit(4)
            )
        ).all()
        if logs:
            l_lines = [
                f"• **Kör #{l.round_number}** [`{l.event_type}`]: {(l.description or '')[:140]}"
                for l in logs
            ]
            embed.add_field(name="📰 Legutóbbi események", value="\n".join(l_lines)[:1024], inline=False)

        embed.set_footer(text=footer_text)
        return embed


class CountryDashboardView(discord.ui.View):
    """Interaktív lapfüles kezelőfelület az ország összes adatához."""

    def __init__(self, author_id: int, country_id: int, active_tab: str = "overview"):
        super().__init__(timeout=300)
        self.author_id = author_id
        self.country_id = country_id
        self.active_tab = active_tab
        self._sync_button_styles()

    def _sync_button_styles(self) -> None:
        for item in self.children:
            if isinstance(item, discord.ui.Button) and item.custom_id:
                tab_key = item.custom_id.replace("dash_", "")
                if tab_key == "refresh":
                    item.style = discord.ButtonStyle.secondary
                elif tab_key == self.active_tab:
                    item.style = discord.ButtonStyle.primary
                else:
                    item.style = discord.ButtonStyle.secondary

    async def _switch_tab(self, interaction: discord.Interaction, tab: str) -> None:
        if interaction.user.id != self.author_id:
            return await interaction.response.send_message(
                "❌ Csak a parancsot megnyitó játékos válthat lapfület. Saját nézetet az `/attekintes` paranccsal nyithatsz.",
                ephemeral=True,
            )
        await interaction.response.defer()
        self.active_tab = tab
        self._sync_button_styles()
        embed = await _build_tab_embed(self.country_id, self.active_tab)
        await interaction.edit_original_response(embed=embed, view=self)

    @discord.ui.button(label="🏛️ Áttekintés", custom_id="dash_overview", row=0)
    async def btn_overview(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._switch_tab(interaction, "overview")

    @discord.ui.button(label="💰 Gazdaság", custom_id="dash_economy", row=0)
    async def btn_economy(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._switch_tab(interaction, "economy")

    @discord.ui.button(label="📜 Belpolitika", custom_id="dash_politics", row=0)
    async def btn_politics(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._switch_tab(interaction, "politics")

    @discord.ui.button(label="⚔️ Hadsereg", custom_id="dash_military", row=1)
    async def btn_military(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._switch_tab(interaction, "military")

    @discord.ui.button(label="🔬 Kutatás", custom_id="dash_research", row=1)
    async def btn_research(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._switch_tab(interaction, "research")

    @discord.ui.button(label="🤝 Diplomácia", custom_id="dash_diplomacy", row=1)
    async def btn_diplomacy(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._switch_tab(interaction, "diplomacy")

    @discord.ui.button(label="🔄 Frissítés", custom_id="dash_refresh", row=1)
    async def btn_refresh(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._switch_tab(interaction, self.active_tab)


class DashboardUICog(commands.Cog):
    """Összefoglaló, interaktív államvezetési felület Discordon."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(
        name="attekintes",
        description="Az országod adatai lapfülekre bontva: gazdaság, belpolitika, hadsereg, kutatás, diplomácia",
    )
    @app_commands.autocomplete(country_tag=country_autocomplete)
    @app_commands.describe(country_tag="Opcionális országkód (üresen hagyva a saját országodat nyitja meg)")
    async def attekintes(self, interaction: discord.Interaction, country_tag: Optional[str] = None):
        await interaction.response.defer()
        async with get_session() as session:
            if country_tag:
                country = await session.scalar(
                    select(Country).where(Country.tag == country_tag.upper())
                )
            else:
                country = await session.scalar(
                    select(Country).where(Country.discord_user_id == interaction.user.id)
                )

            if not country:
                return await interaction.followup.send(
                    "❌ Nem található ország, vagy még nincs hozzád rendelve egy sem.",
                    ephemeral=True,
                )
            country_id = country.id

        view = CountryDashboardView(author_id=interaction.user.id, country_id=country_id, active_tab="overview")
        embed = await _build_tab_embed(country_id, "overview")
        await interaction.followup.send(embed=embed, view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(DashboardUICog(bot))

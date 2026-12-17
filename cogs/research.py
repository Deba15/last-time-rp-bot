"""Kutatás: HOI4-alapú technológiai fa (simulation/tech_tree.py).

Egy technológia akkor kutatható, ha legalább egy előfeltétele megvan, és nem kutattad
a kizáró párját. Egyszerre annyi projekt futhat, ahány kutatóhelyed van.
"""
from typing import Any, Dict, List, Optional, Set

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import (
    Boolean,
    Column,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    select,
    text,
)
from sqlalchemy.ext.asyncio import AsyncSession

from database.engine import engine, get_session
from database.models import Base, Country, GameState, Modifier, RoundLog
from simulation.tech_tree import (
    BRANCHES,
    TECHS,
    available,
    branch_level,
    branch_progress,
    cost_and_rp,
    effect_text,
    is_available,
    sum_effects,
    tech_name,
)
from simulation.utils import clamp
from cogs.country import country_autocomplete


# =====================================================================
# ADATBÁZIS
# =====================================================================

class ResearchProfile(Base):
    """Kutatási fókusz + ágszintek (1–8, a kutatott technológiák arányából; régi kód ezt olvassa)."""
    __tablename__ = "research_profiles"

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), unique=True, index=True, nullable=False)
    infantry_weapons = Column(Integer, default=1)
    armor_mechanization = Column(Integer, default=1)
    aviation_radar = Column(Integer, default=1)
    naval_engineering = Column(Integer, default=1)
    industry_logistics = Column(Integer, default=1)
    rocketry_nuclear = Column(Integer, default=1)
    electronics_intel = Column(Integer, default=1)
    economy_medicine = Column(Integer, default=1)
    research_focus = Column(String, default="balanced")


class ResearchProject(Base):
    """Régi, ágszintes projekt-tábla. Már nem használjuk, csak a régi mentések miatt marad."""
    __tablename__ = "research_projects"
    __table_args__ = (UniqueConstraint("country_id", "branch", name="uq_country_research_branch"),)

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    branch = Column(String, index=True, nullable=False)
    target_level = Column(Integer, nullable=False)
    progress_rp = Column(Float, default=0.0)
    required_rp = Column(Float, nullable=False)
    is_licensed = Column(Boolean, default=False)
    is_active = Column(Boolean, default=True)


class ResearchedTech(Base):
    __tablename__ = "researched_techs"
    __table_args__ = (UniqueConstraint("country_id", "tech_key", name="uq_country_tech"),)

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    tech_key = Column(String, nullable=False)
    researched_round = Column(Integer, default=0)


class TechProject(Base):
    __tablename__ = "tech_projects"
    __table_args__ = (UniqueConstraint("country_id", "tech_key", name="uq_country_tech_project"),)

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    tech_key = Column(String, nullable=False)
    progress_rp = Column(Float, default=0.0)
    required_rp = Column(Float, nullable=False)
    is_licensed = Column(Boolean, default=False)


FOCUS_LABELS = {
    "balanced": "Kiegyensúlyozott (nincs külön bónusz)",
    "land": "Szárazföldi haderő (+25% gyalogság, tüzérség, páncélosok)",
    "air_naval": "Légierő és flotta (+25%)",
    "industrial": "Ipar és polgári tudomány (+25%)",
    "strategic": "Elektronika, rakéták és atomprogram (+25%)",
}
FOCUS_BRANCHES = {
    "land": {"infantry_weapons", "armor_mechanization"},
    "air_naval": {"aviation_radar", "naval_engineering"},
    "industrial": {"industry_logistics", "economy_medicine"},
    "strategic": {"electronics_intel", "rocketry_nuclear"},
}

BRANCH_CHOICES = [app_commands.Choice(name=v["name"], value=k) for k, v in BRANCHES.items()]

# régi kód kompatibilitás: a dashboard ezt importálja
TECH_TREE = {k: {"name": v["name"], "short": v["short"], "levels": {}} for k, v in BRANCHES.items()}
MAX_TECH_LEVEL = 8

WEB_PATH = "/kutatas"
# Egy évnyi kutatás szorzója. 1 kör = 1 év mellett egy középhatalom kb. 200 RP-t termel évente,
# így 1921–1949 között nagyjából 50–70 technológiát fejleszt ki a 173-ból.
RP_PER_YEAR = 5.0


# =====================================================================
# SEGÉDFÜGGVÉNYEK (más modulok is hívják)
# =====================================================================

async def get_or_create_research_profile(session: AsyncSession, country_id: int) -> ResearchProfile:
    prof = await session.scalar(select(ResearchProfile).where(ResearchProfile.country_id == country_id))
    if not prof:
        prof = ResearchProfile(country_id=country_id)
        session.add(prof)
        await session.flush()
    return prof


async def researched_set(session: AsyncSession, country_id: int) -> Set[str]:
    rows = await session.scalars(select(ResearchedTech.tech_key).where(ResearchedTech.country_id == country_id))
    return set(rows.all())


async def sync_profile_levels(session: AsyncSession, country_id: int, have: Optional[Set[str]] = None) -> None:
    prof = await get_or_create_research_profile(session, country_id)
    have = have if have is not None else await researched_set(session, country_id)
    for b, (done, total) in branch_progress(have).items():
        setattr(prof, b, branch_level(done, total))


def get_max_research_slots(country: Country) -> int:
    """Alapból 2 kutatóhely; magasabb általános tech-szintnél 3, majd 4."""
    tech = country.technology_level or 1.0
    if tech >= 7.0:
        return 4
    if tech >= 4.0:
        return 3
    return 2


async def calculate_daily_rp(session: AsyncSession, country: Country, profile: Optional[ResearchProfile] = None) -> float:
    """Körönkénti kutatási pont (RP): éves termelés × a kör hossza években (game_years_per_round)."""
    tech_base = 18.0 + ((country.technology_level or 1.0) * 4.5)
    infra_bonus = (country.infrastructure_level or 1.0) * 2.0
    budget_mult = 1.0
    mod_mult = 1.0
    try:
        from simulation.economy import get_country_modifier_sum, get_or_create_economic_policy
        policy = await get_or_create_economic_policy(session, country.id)
        edu_r = float(policy.education_ratio or 0.02)
        res_r = float(policy.research_ratio or 0.02)
        budget_mult = 0.85 + (edu_r * 3.0) + (res_r * 4.5)
        tech_mod = await get_country_modifier_sum(session, country.id, "TECH_RESEARCH")
        mod_mult = max(0.5, 1.0 + tech_mod)
    except Exception:
        pass
    fx = sum_effects(await researched_set(session, country.id))
    science_mult = 1.0 + fx.get("rp", 0.0)
    stab_mult = 0.75 + ((country.stability or 0.5) * 0.5)
    gs = await session.scalar(select(GameState).limit(1))
    years = float(gs.game_years_per_round or 1.0) if gs else 1.0
    yearly = (tech_base + infra_bonus) * budget_mult * mod_mult * stab_mult * science_mult * RP_PER_YEAR
    return round(yearly * years, 1)


async def get_research_bonuses(session: AsyncSession, country_id: int) -> Dict[str, Any]:
    """A kutatott technológiák összesített hatása. A kulcsok a régi rendszerével egyeznek."""
    prof = await get_or_create_research_profile(session, country_id)
    have = await researched_set(session, country_id)
    fx = sum_effects(have)
    return {
        "profile": prof,
        "researched": have,
        "infantry_mult": 1.0 + fx.get("inf", 0.0),
        "armor_mult": 1.0 + fx.get("arm", 0.0),
        "air_mult": 1.0 + fx.get("air", 0.0),
        "naval_mult": 1.0 + fx.get("nav", 0.0),
        "air_defense_bonus": fx.get("air_def", 0.0),
        "prod_cost_mult": max(0.6, 1.0 - fx.get("prod", 0.0)),
        "synthetic_oil": fx.get("oil", 0.0),
        "synthetic_rubber": fx.get("rubber", 0.0),
        "synthetic_steel": fx.get("steel", 0.0),
        "synthetic_aluminium": fx.get("alu", 0.0),
        "cipher_bonus": int(round(fx.get("cipher", 0.0))),
        "electronics_combat_mult": 1.0 + fx.get("elec", 0.0),
        "strategic_strike_mult": 1.0 + fx.get("strat", 0.0),
        "nuclear_armed": fx.get("nuclear", 0.0) > 0,
        "med_growth_bonus": fx.get("growth", 0.0),
        "rp_bonus": fx.get("rp", 0.0),
    }


async def current_game_year(session: AsyncSession) -> int:
    gs = await session.scalar(select(GameState).limit(1))
    if not gs:
        return 1921
    return int((gs.start_year or 1921) + int((gs.current_round or 0) * float(gs.game_years_per_round or 0.5)))


async def process_research_round(session: AsyncSession, current_round: int) -> Dict[int, List[str]]:
    """Körzáráskor: polgári tudomány hatásai, projektek előrehaladása, kész technológiák."""
    countries = (await session.scalars(select(Country))).all()
    completed_by_country: Dict[int, List[str]] = {}

    for country in countries:
        prof = await get_or_create_research_profile(session, country.id)
        have = await researched_set(session, country.id)
        fx = sum_effects(have)

        g_bonus = fx.get("growth", 0.0)
        if g_bonus > 0:
            mod = await session.scalar(select(Modifier).where(
                Modifier.country_id == country.id, Modifier.name == "Tudományos és Orvosi Fejlődés"))
            if mod:
                mod.value = g_bonus
                mod.is_active = True
            else:
                session.add(Modifier(
                    country_id=country.id, name="Tudományos és Orvosi Fejlődés", modifier_type="GROWTH",
                    value=g_bonus, description="A kutatott ipari, agrár- és orvosi technológiák hozadéka",
                    applied_round=current_round, expires_round=None, is_active=True,
                ))
        s_bonus = fx.get("stab", 0.0)
        if s_bonus > 0:
            country.stability = clamp((country.stability or 0.5) + s_bonus, 0.0, 0.95)

        projects = (await session.scalars(select(TechProject).where(TechProject.country_id == country.id))).all()
        if not projects:
            continue

        total_rp = await calculate_daily_rp(session, country, prof)
        rp_per_slot = total_rp / len(projects)
        notes: List[str] = []
        for proj in projects:
            t = TECHS.get(proj.tech_key)
            if not t:
                await session.delete(proj)
                continue
            focus_mult = 1.25 if t["branch"] in FOCUS_BRANCHES.get(prof.research_focus or "", set()) else 1.0
            proj.progress_rp = (proj.progress_rp or 0.0) + rp_per_slot * focus_mult
            if proj.progress_rp < proj.required_rp:
                continue
            session.add(ResearchedTech(country_id=country.id, tech_key=proj.tech_key, researched_round=current_round))
            have.add(proj.tech_key)
            await session.delete(proj)
            country.technology_level = round(clamp((country.technology_level or 1.0) + 0.03, 1.0, 10.0), 2)
            msg = f"{t['name']} ({BRANCHES[t['branch']]['short']})"
            notes.append(msg)
            session.add(RoundLog(round_number=current_round, country_id=country.id, event_type="RESEARCH_COMPLETE",
                                 description=f"Kutatás kész: {msg}"))
        if notes:
            await sync_profile_levels(session, country.id, have)
            completed_by_country[country.id] = notes

    return completed_by_country


def _tech_line(t: dict, cur_year: int, gdp: float, sym: str) -> str:
    c = cost_and_rp(t["key"], cur_year, gdp)
    ahead = f" ⚠️ +{(c['ahead_mult'] - 1) * 100:.0f}% korai" if c["years_ahead"] else ""
    return (f"**{t['name']}** ({t['year']}) · `{c['required_rp']:.0f} RP`, `{sym}{c['cost']:,.0f}`{ahead}\n"
            f"└ {effect_text(t['fx'])}")


# =====================================================================
# DISCORD PARANCSOK (/research)
# =====================================================================

async def _available_autocomplete(interaction: discord.Interaction, current: str) -> List[app_commands.Choice[str]]:
    async with get_session() as session:
        c = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
        if not c:
            return []
        have = await researched_set(session, c.id)
        running = set((await session.scalars(select(TechProject.tech_key).where(TechProject.country_id == c.id))).all())
    cur = (current or "").lower()
    out = []
    for t in available(have):
        if t["key"] in running:
            continue
        label = f"{t['name']} ({t['year']}) · {BRANCHES[t['branch']]['short']}"
        if cur and cur not in label.lower():
            continue
        out.append(app_commands.Choice(name=label[:100], value=t["key"]))
        if len(out) >= 25:
            break
    return out


async def _running_autocomplete(interaction: discord.Interaction, current: str) -> List[app_commands.Choice[str]]:
    async with get_session() as session:
        c = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
        if not c:
            return []
        keys = (await session.scalars(select(TechProject.tech_key).where(TechProject.country_id == c.id))).all()
    return [app_commands.Choice(name=tech_name(k)[:100], value=k) for k in keys
            if (current or "").lower() in tech_name(k).lower()][:25]


class ResearchCog(commands.GroupCog, group_name="research", description="Kutatás: HOI4-alapú technológiai fa"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            res = await conn.execute(text("PRAGMA table_info(research_profiles)"))
            cols = {row[1] for row in res.fetchall()}
            for col in ("rocketry_nuclear", "electronics_intel", "economy_medicine"):
                if cols and col not in cols:
                    await conn.execute(text(f"ALTER TABLE research_profiles ADD COLUMN {col} INTEGER DEFAULT 1"))

    async def _country(self, session: AsyncSession, user_id: int) -> Optional[Country]:
        return await session.scalar(select(Country).where(Country.discord_user_id == user_id))

    @app_commands.command(name="status", description="Országod kutatásai: ágak, futó projektek, RP-termelés")
    async def status(self, interaction: discord.Interaction):
        async with get_session() as session:
            country = await self._country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)
            prof = await get_or_create_research_profile(session, country.id)
            have = await researched_set(session, country.id)
            projects = (await session.scalars(select(TechProject).where(TechProject.country_id == country.id))).all()
            slots = get_max_research_slots(country)
            rp_rate = await calculate_daily_rp(session, country, prof)
            year = await current_game_year(session)

            embed = discord.Embed(
                title=f"🔬 Kutatás — {country.name}",
                description=(f"Év: **{year}** · kutatóhelyek: **{len(projects)}/{slots}** · "
                             f"termelés: **{rp_rate:.1f} RP/kör**\n"
                             f"Fókusz: {FOCUS_LABELS.get(prof.research_focus, prof.research_focus)}\n"
                             f"A teljes fa a weboldal Kutatás oldalán látszik."),
                color=0x2f5d3a,
            )
            lines = [f"{BRANCHES[b]['name']}: **{d}/{t}**" for b, (d, t) in branch_progress(have).items()]
            embed.add_field(name="Kutatott technológiák", value="\n".join(lines), inline=False)
            if projects:
                pl = []
                for p in projects:
                    pct = min(100.0, (p.progress_rp or 0) / p.required_rp * 100)
                    lic = " (licenc)" if p.is_licensed else ""
                    pl.append(f"• **{tech_name(p.tech_key)}**{lic}: `{p.progress_rp:.0f}/{p.required_rp:.0f} RP` ({pct:.0f}%)")
                embed.add_field(name="Folyamatban", value="\n".join(pl)[:1024], inline=False)
            else:
                embed.add_field(name="Folyamatban", value="Nincs futó kutatás. Indítani a `/research start` paranccsal lehet.",
                                inline=False)
            await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="tree", description="Egy ág most kutatható technológiái költséggel és hatással")
    @app_commands.choices(ag=BRANCH_CHOICES)
    async def tree(self, interaction: discord.Interaction, ag: app_commands.Choice[str]):
        async with get_session() as session:
            country = await self._country(session, interaction.user.id)
            have = await researched_set(session, country.id) if country else set()
            year = await current_game_year(session)
        gdp = float(country.gdp or 0) if country else 1_000_000.0
        sym = (country.currency_symbol if country else None) or "$"
        avail = available(have, ag.value)
        done, total = branch_progress(have)[ag.value]
        embed = discord.Embed(title=f"{BRANCHES[ag.value]['name']} — {done}/{total} kész",
                              description=f"Év: **{year}**. A korábban kutatott technológia drágább és lassabb.",
                              color=0x2f5d3a)
        text_ = "\n".join(_tech_line(t, year, gdp, sym) for t in avail[:12]) or "Ebben az ágban most nincs kutatható technológia."
        if len(avail) > 12:
            text_ += f"\n… és még {len(avail) - 12} (a `/research start` listájában mind ott van)"
        embed.add_field(name="Most kutatható", value=text_[:1024], inline=False)
        if len(text_) > 1024:
            embed.add_field(name="​", value=text_[1024:2048], inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="focus", description="Kutatási fókusz (+25% RP a választott ágakra)")
    @app_commands.choices(fokusz=[app_commands.Choice(name=v, value=k) for k, v in FOCUS_LABELS.items()])
    async def focus(self, interaction: discord.Interaction, fokusz: app_commands.Choice[str]):
        async with get_session() as session:
            country = await self._country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)
            prof = await get_or_create_research_profile(session, country.id)
            prof.research_focus = fokusz.value
            await session.commit()
        await interaction.response.send_message(f"🧭 **{country.name}** kutatási fókusza: {fokusz.name}.")

    async def _start(self, interaction: discord.Interaction, tech: str, seller: Optional[Country] = None):
        async with get_session() as session:
            country = await self._country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)
            t = TECHS.get(tech)
            if not t:
                return await interaction.response.send_message("❌ Nincs ilyen technológia. Válassz a listából.", ephemeral=True)
            if seller:
                seller = await session.get(Country, seller.id)
            have = await researched_set(session, country.id)
            if tech in have:
                return await interaction.response.send_message(f"❌ A(z) **{t['name']}** már megvan.", ephemeral=True)
            if not is_available(tech, have):
                if any(x in have for x in t["xor"]):
                    why = "a kizáró párját (" + ", ".join(tech_name(x) for x in t["xor"] if x in have) + ") már kutattad"
                else:
                    why = "előbb ezek egyike kell: " + ", ".join(tech_name(r) for r in t["req"])
                return await interaction.response.send_message(f"❌ **{t['name']}** még nem kutatható: {why}.", ephemeral=True)
            projects = (await session.scalars(select(TechProject).where(TechProject.country_id == country.id))).all()
            if any(p.tech_key == tech for p in projects):
                return await interaction.response.send_message("❌ Ezt már kutatod.", ephemeral=True)
            slots = get_max_research_slots(country)
            if len(projects) >= slots:
                return await interaction.response.send_message(
                    f"❌ Minden kutatóhelyed foglalt ({len(projects)}/{slots}). Állíts le egyet a `/research cancel` paranccsal.",
                    ephemeral=True)

            year = await current_game_year(session)
            calc = cost_and_rp(tech, year, float(country.gdp or 0))
            sym = country.currency_symbol or "$"
            cost, req_rp, fee = calc["cost"], calc["required_rp"], 0.0
            if seller:
                if tech not in await researched_set(session, seller.id):
                    return await interaction.response.send_message(
                        f"❌ **{seller.name}** nem rendelkezik ezzel a technológiával.", ephemeral=True)
                fee = round(cost * 0.45, 2)
                cost = round(fee + cost * 0.35, 2)
                req_rp = round(req_rp * 0.6, 1)
            if (country.treasury or 0.0) < cost:
                return await interaction.response.send_message(
                    f"❌ Nincs rá elég pénz: `{sym}{cost:,.0f}` kellene, a kincstárban `{sym}{country.treasury or 0:,.0f}` van.",
                    ephemeral=True)
            country.treasury -= cost
            if seller:
                seller.treasury = (seller.treasury or 0.0) + fee
            session.add(TechProject(country_id=country.id, tech_key=tech, progress_rp=0.0, required_rp=req_rp,
                                    is_licensed=bool(seller)))
            await session.commit()

        early = (f"\n⚠️ {calc['year']}-es technológia, ezért +{(calc['ahead_mult'] - 1) * 100:.0f}% RP és költség."
                 if calc["years_ahead"] else "")
        if seller:
            msg = (f"📜 **{country.name}** licencet vett **{seller.name}** országtól: **{t['name']}**.\n"
                   f"Licencdíj {seller.name} részére: `{sym}{fee:,.0f}`, teljes költség: `{sym}{cost:,.0f}`, "
                   f"kutatási igény: `{req_rp:.0f} RP` (40%-kal kevesebb).")
        else:
            msg = (f"🔬 **{country.name}** elkezdte kutatni: **{t['name']}** ({BRANCHES[t['branch']]['short']}).\n"
                   f"Költség: `{sym}{cost:,.0f}`, kutatási igény: `{req_rp:.0f} RP`. Hatás: {effect_text(t['fx'])}.")
        await interaction.response.send_message(msg + early)

    @app_commands.command(name="start", description="Új technológia kutatásának indítása")
    @app_commands.describe(technologia="Csak a most kutatható technológiák jelennek meg")
    @app_commands.autocomplete(technologia=_available_autocomplete)
    async def start(self, interaction: discord.Interaction, technologia: str):
        await self._start(interaction, technologia)

    @app_commands.command(name="cancel", description="Futó kutatás leállítása (a ráfordított RP és pénz elvész)")
    @app_commands.autocomplete(technologia=_running_autocomplete)
    async def cancel(self, interaction: discord.Interaction, technologia: str):
        async with get_session() as session:
            country = await self._country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)
            p = await session.scalar(select(TechProject).where(TechProject.country_id == country.id,
                                                                TechProject.tech_key == technologia))
            if not p:
                return await interaction.response.send_message("❌ Ezt nem kutatod.", ephemeral=True)
            await session.delete(p)
            await session.commit()
        await interaction.response.send_message(f"⏹️ **{country.name}** leállította a kutatást: {tech_name(technologia)}.",
                                                ephemeral=True)

    @app_commands.command(name="license", description="Licenc vásárlása: egy másik ország már kifejlesztett technológiája olcsóbban")
    @app_commands.autocomplete(partner_tag=country_autocomplete, technologia=_available_autocomplete)
    async def license(self, interaction: discord.Interaction, partner_tag: str, technologia: str):
        async with get_session() as session:
            seller = await session.scalar(select(Country).where(Country.tag == partner_tag.upper()))
        me_id = interaction.user.id
        if not seller or seller.discord_user_id == me_id:
            return await interaction.response.send_message("❌ Érvénytelen partnerország.", ephemeral=True)
        await self._start(interaction, technologia, seller=seller)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ResearchCog(bot))

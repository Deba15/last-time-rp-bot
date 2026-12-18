from simulation.utils import nz
import discord
from discord.ext import commands
from discord import app_commands
from database.engine import get_session
from database.models import Country, Sector, Budget, Modifier, State, DemographicGroup, GameState
from utils.audit import send_audit_log
from simulation.utils import clamp, diminishing_returns
from utils.formatters import (
    format_large_number, format_percentage, format_currency, format_population,
    format_change, create_progress_bar, format_growth_indicator
)
from sqlalchemy import select, desc
from sqlalchemy.orm import selectinload

async def country_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    """Autocomplete for country tags."""
    async with get_session() as session:
        stmt = select(Country.tag, Country.name).where(
            Country.tag.ilike(f'%{current}%') | Country.name.ilike(f'%{current}%')
        ).limit(25)
        result = await session.execute(stmt)
        return [app_commands.Choice(name=f"{row.name} ({row.tag})", value=row.tag) for row in result.all()]

class CountryCog(commands.GroupCog, group_name="orszag", description="Országadatok, népesség, összehasonlítás"):
    """Cog for country commands."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def get_target_country(self, session, tag: str | None, user_id: int):
        """Helper to get a country by tag or by discord owner ID."""
        if tag:
            return await session.scalar(select(Country).where(Country.tag == tag.upper()))
        return await session.scalar(select(Country).where(Country.discord_user_id == user_id))

    @app_commands.command(name="info", description="Egy ország fő adatai")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    async def info(self, interaction: discord.Interaction, country_tag: str | None = None):
        """Shows general information about a country."""
        await interaction.response.defer()
        async with get_session() as session:
            country = await self.get_target_country(session, country_tag, interaction.user.id)
            if not country:
                return await interaction.followup.send("❌ Nincs ilyen ország, vagy neked nincs országod.", ephemeral=True)

            color = discord.Color.green() if country.gdp_growth_rate >= 0 else discord.Color.red()
            embed = discord.Embed(title=f"🌍 {country.name} ({country.tag})", color=color)
            from utils.cimkek import GOV_LABELS_HU, ECON_LABELS_HU
            embed.add_field(name="Államforma", value=GOV_LABELS_HU.get(country.government_type, country.government_type))
            embed.add_field(name="Gazdaság", value=ECON_LABELS_HU.get(country.economic_system, country.economic_system))
            embed.add_field(name="GDP", value=format_currency(country.gdp, country.currency_symbol))
            embed.add_field(name="Népesség", value=format_population(country.total_population))
            embed.add_field(name="Stabilitás", value=create_progress_bar(country.stability, 1.0) + f" {country.stability*100:.0f}%")
            embed.add_field(name="Korrupció", value=create_progress_bar(country.corruption, 1.0) + f" {country.corruption*100:.0f}%")
            embed.add_field(name="Technológia", value=f"{country.technology_level:.1f}/10")
            embed.add_field(name="Infrastruktúra", value=f"{country.infrastructure_level:.1f}/10")
            embed.add_field(name="Írástudás", value=f"{country.literacy_rate*100:.1f}%")
            embed.add_field(name="Városiasodás", value=f"{country.urbanization_rate*100:.1f}%")
            embed.add_field(name="Kincstár", value=format_currency(country.treasury, country.currency_symbol))
            embed.add_field(name="Államadósság", value=format_currency(country.national_debt, country.currency_symbol))
            from utils.arculat import arculat, diszit
            fajlok = diszit(embed, await arculat(session, country))

            await interaction.followup.send(embed=embed, files=fajlok)

    async def _arculat_cel(self, session, interaction: discord.Interaction, orszag: str | None):
        """A módosítandó ország: GM bármelyiket, játékos csak a sajátját."""
        from utils.permissions import is_gm, is_admin
        gm = is_gm(interaction) or is_admin(interaction)
        if orszag and gm:
            return await session.scalar(select(Country).where(Country.tag == orszag.upper()))
        if orszag and not gm:
            sajat = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
            return sajat if sajat and sajat.tag == orszag.upper() else None
        return await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))

    @app_commands.command(name="vezeto", description="Az országod vezetőjének neve, címe és portréja")
    @app_commands.describe(nev="A vezető neve", cim="Pl. Elnök, Miniszterelnök, Király",
                           portre="Arckép (PNG vagy JPG)", orszag="Csak játékvezetőnek: melyik ország")
    @app_commands.autocomplete(orszag=country_autocomplete)
    async def vezeto(self, interaction: discord.Interaction, nev: str | None = None, cim: str | None = None,
                     portre: discord.Attachment | None = None, orszag: str | None = None):
        await interaction.response.defer(ephemeral=True)
        from database.models import OrszagArculat
        from utils.arculat import arculat, diszit, kep_mentese
        async with get_session() as session:
            country = await self._arculat_cel(session, interaction, orszag)
            if not country:
                return await interaction.followup.send("❌ Nincs országod, vagy ezt az országot csak a játékvezető módosíthatja.", ephemeral=True)
            sor = await session.get(OrszagArculat, country.id) or OrszagArculat(country_id=country.id)
            session.add(sor)
            if nev:
                sor.vezeto_nev = nev.strip()[:80]
                if not portre:
                    sor.portre = None
            if cim:
                sor.vezeto_cim = cim.strip()[:60]
            if portre:
                try:
                    sor.portre = await kep_mentese(portre, country.tag, "portre")
                except ValueError as exc:
                    return await interaction.followup.send(f"❌ {exc}", ephemeral=True)
            if nev or portre:
                country.leader_image = None  # a weben megadott kép a régi vezetőé
            await session.flush()
            a = await arculat(session, country)
            embed = discord.Embed(title=f"{country.name} vezetője", description=f"**{a['cim']}** {a['nev']}".strip(),
                                  color=discord.Color.dark_gold())
            fajlok = diszit(embed, a, vezeto=False)
            if a.get("portre"):
                from utils.arculat import KEPEK
                import os
                fajlok.append(discord.File(os.path.join(KEPEK, a["portre"]), filename="nagy_portre.jpg"))
                embed.set_image(url="attachment://nagy_portre.jpg")
            await interaction.followup.send(embed=embed, files=fajlok, ephemeral=True)

    @app_commands.command(name="zaszlo", description="Új zászló az országodnak (pl. államforma-váltás után)")
    @app_commands.describe(kep="A zászló képe (PNG vagy JPG)", orszag="Csak játékvezetőnek: melyik ország")
    @app_commands.autocomplete(orszag=country_autocomplete)
    async def zaszlo(self, interaction: discord.Interaction, kep: discord.Attachment, orszag: str | None = None):
        await interaction.response.defer(ephemeral=True)
        from database.models import OrszagArculat
        from utils.arculat import arculat, diszit, kep_mentese
        async with get_session() as session:
            country = await self._arculat_cel(session, interaction, orszag)
            if not country:
                return await interaction.followup.send("❌ Nincs országod, vagy ezt az országot csak a játékvezető módosíthatja.", ephemeral=True)
            try:
                rel = await kep_mentese(kep, country.tag, "zaszlo")
            except ValueError as exc:
                return await interaction.followup.send(f"❌ {exc}", ephemeral=True)
            sor = await session.get(OrszagArculat, country.id) or OrszagArculat(country_id=country.id)
            sor.zaszlo = rel
            session.add(sor)
            await session.flush()
            embed = discord.Embed(title=f"{country.name} új zászlaja", color=discord.Color.dark_gold())
            fajlok = diszit(embed, await arculat(session, country), vezeto=False)
            await interaction.followup.send(embed=embed, files=fajlok, ephemeral=True)


    @app_commands.command(name="demographics", description="Népesség, városiasodás, írástudás")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    async def demographics(self, interaction: discord.Interaction, country_tag: str | None = None):
        """Shows demographic view."""
        await interaction.response.defer()
        async with get_session() as session:
            country = await self.get_target_country(session, country_tag, interaction.user.id)
            if not country:
                return await interaction.followup.send("❌ Nincs ilyen ország.", ephemeral=True)

            embed = discord.Embed(title=f"👥 Népesség: {country.name}", color=discord.Color.green())
            embed.add_field(name="Népesség", value=format_population(country.total_population))
            embed.add_field(name="Városiasodás", value=f"{country.urbanization_rate*100:.1f}%")
            embed.add_field(name="Írástudás", value=f"{country.literacy_rate*100:.1f}%")

            await interaction.followup.send(embed=embed)

    @app_commands.command(name="modifiers", description="Az országra ható módosítók")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    async def modifiers(self, interaction: discord.Interaction, country_tag: str | None = None):
        """Lists active modifiers for a country."""
        await interaction.response.defer()
        async with get_session() as session:
            if country_tag:
                stmt = select(Country).options(selectinload(Country.modifiers)).where(Country.tag == country_tag.upper())
            else:
                stmt = select(Country).options(selectinload(Country.modifiers)).where(Country.discord_user_id == interaction.user.id)

            country = await session.scalar(stmt)
            if not country:
                return await interaction.followup.send("❌ Nincs ilyen ország.", ephemeral=True)

            embed = discord.Embed(title=f"⚙️ Módosítók: {country.name}", color=discord.Color.purple())
            active_mods = [m for m in country.modifiers if m.is_active]
            if active_mods:
                for mod in active_mods:
                    rounds_left = mod.expires_round if mod.expires_round else "állandó"
                    embed.add_field(
                        name=f"{mod.name} ({mod.modifier_type})",
                        value=f"Érték: `{mod.value:+.3f}`\nLejár: {rounds_left}{'. kör' if mod.expires_round else ''}\n{mod.description or ''}",
                        inline=False
                    )
            else:
                embed.description = "Nincs érvényes módosító."

            await interaction.followup.send(embed=embed)


    @app_commands.command(name="compare", description="Két ország egymás mellett")
    @app_commands.autocomplete(tag1=country_autocomplete, tag2=country_autocomplete)
    async def compare(self, interaction: discord.Interaction, tag1: str, tag2: str):
        """Compares two countries."""
        await interaction.response.defer()
        async with get_session() as session:
            c1 = await session.scalar(select(Country).where(Country.tag == tag1.upper()))
            c2 = await session.scalar(select(Country).where(Country.tag == tag2.upper()))

            if not c1 or not c2:
                return await interaction.followup.send("❌ Legalább az egyik ország nem létezik.", ephemeral=True)

            embed = discord.Embed(title=f"⚖️ {c1.name} és {c2.name}", color=discord.Color.blurple())
            embed.add_field(name="GDP", value=f"{format_currency(c1.gdp, c1.currency_symbol)}\nvs\n{format_currency(c2.gdp, c2.currency_symbol)}")
            embed.add_field(name="Népesség", value=f"{format_population(c1.total_population)}\nvs\n{format_population(c2.total_population)}")
            embed.add_field(name="Technológia", value=f"{c1.technology_level:.1f}\nvs\n{c2.technology_level:.1f}")
            embed.add_field(name="Stabilitás", value=f"{c1.stability*100:.0f}%\nvs\n{c2.stability*100:.0f}%")
            embed.add_field(name="GDP-növekedés", value=f"{format_percentage(c1.gdp_growth_rate)}\nvs\n{format_percentage(c2.gdp_growth_rate)}")

            await interaction.followup.send(embed=embed)

    @app_commands.command(name="state_demographics", description="Egy régió népessége nemzetiségek szerint")
    async def state_demographics(self, interaction: discord.Interaction, state_name: str):
        """Shows demographic breakdown for a state."""
        await interaction.response.defer()
        async with get_session() as session:
            state = await session.scalar(
                select(State).options(selectinload(State.demographic_groups)).where(State.name.ilike(f"%{state_name}%"))
            )
            if not state:
                return await interaction.followup.send("❌ Nincs ilyen régió.", ephemeral=True)

            embed = discord.Embed(title=f"👥 {state.name} népessége", color=discord.Color.teal())
            embed.add_field(name="Népesség", value=format_population(state.current_population), inline=True)
            embed.add_field(name="Városiasodás", value=f"{state.urbanization*100:.1f}%", inline=True)
            embed.add_field(name="Fejlettség", value=f"{state.development_level:.1f}", inline=True)

            if state.demographic_groups:
                lines = []
                for d in state.demographic_groups[:10]:
                    group_pop = d.age_0_14 + d.age_15_24 + d.age_25_54 + d.age_55_64 + d.age_65_plus
                    lines.append(
                        f"**{d.ethnicity}** ({d.religion} / {d.language}): {format_population(group_pop)} "
                        f"| születés {d.birth_rate*100:.1f}%, halálozás {d.death_rate*100:.1f}%"
                    )
                embed.add_field(name="Népcsoportok", value="\n".join(lines), inline=False)
            else:
                embed.add_field(name="Népcsoportok", value="Nincs részletes adat.", inline=False)

            await interaction.followup.send(embed=embed)

class RankingCog(commands.Cog):
    """Cog for rankings."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="ranglista", description="Az első tíz ország egy szempont szerint")
    @app_commands.choices(category=[
        app_commands.Choice(name="GDP", value="gdp"),
        app_commands.Choice(name="Népesség", value="total_population"),
        app_commands.Choice(name="Technológia", value="technology_level"),
        app_commands.Choice(name="Stabilitás", value="stability"),
        app_commands.Choice(name="GDP-növekedés", value="gdp_growth_rate"),
    ])
    async def rankings(self, interaction: discord.Interaction, category: str):
        """Shows top 10 list based on category."""
        await interaction.response.defer()
        async with get_session() as session:
            col = getattr(Country, category)
            stmt = select(Country).where(Country.is_active == True).order_by(desc(col)).limit(10)
            result = await session.execute(stmt)
            countries = result.scalars().all()

            label_map = {
                "gdp": "GDP", "total_population": "népesség",
                "technology_level": "technológia", "stability": "stabilitás",
                "gdp_growth_rate": "GDP-növekedés"
            }
            embed = discord.Embed(title=f"🏆 Az első tíz: {label_map.get(category, category)}", color=discord.Color.dark_gold())

            if not countries:
                embed.description = "Nincs aktív ország."
            else:
                lines = []
                for i, c in enumerate(countries, 1):
                    val = getattr(c, category, 0)
                    if category == "gdp":
                        val_str = format_currency(val, c.currency_symbol)
                    elif category == "total_population":
                        val_str = format_population(int(val))
                    elif category in ("stability", "gdp_growth_rate"):
                        val_str = f"{val*100:.1f}%"
                    else:
                        val_str = f"{val:.1f}"
                    lines.append(f"**{i}.** {c.name} ({c.tag}) — {val_str}")
                embed.description = "\n".join(lines)

            await interaction.followup.send(embed=embed)

    @app_commands.command(name="world_overview", description="A világ összesített GDP-je és népessége")
    async def world_overview(self, interaction: discord.Interaction):
        """Shows global world GDP and population overview."""
        await interaction.response.defer()
        async with get_session() as session:
            countries = (await session.execute(select(Country))).scalars().all()
            total_gdp = sum(c.gdp or 0.0 for c in countries)
            total_pop = sum(c.total_population or 0 for c in countries)

            top_gdp = sorted(countries, key=lambda c: c.gdp or 0.0, reverse=True)[:5]
            top_pop = sorted(countries, key=lambda c: c.total_population or 0, reverse=True)[:5]

            embed = discord.Embed(title="🌐 A világ helyzete", color=discord.Color.gold())
            embed.add_field(name="Világ GDP", value=format_currency(total_gdp, "$"), inline=True)
            embed.add_field(name="Világnépesség", value=format_population(total_pop), inline=True)

            gdp_list = "\n".join([f"{i+1}. {c.name}: {format_currency(c.gdp, c.currency_symbol)}" for i, c in enumerate(top_gdp)])
            pop_list = "\n".join([f"{i+1}. {c.name}: {format_population(c.total_population)}" for i, c in enumerate(top_pop)])
            embed.add_field(name="Legnagyobb gazdaságok", value=gdp_list or "Nincs adat.", inline=False)
            embed.add_field(name="Legnépesebb országok", value=pop_list or "Nincs adat.", inline=False)

            await interaction.followup.send(embed=embed)
    @app_commands.command(name="ellenallas", description="[Ellenállás] Szabotázs vagy felszabadító felkelés indítása a megszálló ellen")
    @app_commands.choices(
        akcio=[
            app_commands.Choice(name="💥 Ipari és vasúti szabotázs (-15 erő, -$10,000)", value="sabotage"),
            app_commands.Choice(name="🕵️ Partizánsejtek toborzása (+12 erő, -$8,000)", value="recruit"),
            app_commands.Choice(name="🚩 Felszabadító felkelés kirobbantása (min. 60 erő, -$25,000)", value="uprising"),
        ]
    )
    async def resistance_action(self, interaction: discord.Interaction, akcio: app_commands.Choice[str]):
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            country = await session.scalar(
                select(Country).where(Country.discord_user_id == interaction.user.id)
            )
            if not country or getattr(country, "status", "active") != "resistance":
                return await interaction.followup.send(
                    "❌ Csak ellenállási / emigráns kormány státuszú országgal használható!",
                    ephemeral=True,
                )

            occupier = await session.get(Country, country.occupier_country_id) if country.occupier_country_id else None
            if not occupier:
                return await interaction.followup.send("❌ Nem található a megszálló ország.", ephemeral=True)

            res_str = float(getattr(country, "resistance_strength", 0.0) or 0.0)
            treasury = float(country.treasury or 0.0)
            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1

            if akcio.value == "recruit":
                if treasury < 8_000:
                    return await interaction.followup.send("❌ Legalább `$8,000` emigráns alap szükséges.", ephemeral=True)
                country.treasury -= 8_000
                country.resistance_strength = clamp(res_str + 12.0, 0.0, 100.0)
                msg = f"🕵️ Új partizánsejtek szerveződtek! Ellenállási erő: **{country.resistance_strength:.0f}/100**."

            elif akcio.value == "sabotage":
                if res_str < 15.0 or treasury < 10_000:
                    return await interaction.followup.send("❌ Legalább `15` ellenállási erő és `$10,000` szükséges.", ephemeral=True)
                country.resistance_strength = clamp(res_str - 15.0, 0.0, 100.0)
                country.treasury -= 10_000
                occupier.stability = clamp((nz(occupier.stability, 0.5)) - 0.025, 0.0, 0.95)
                msg = (
                    f"💥 Sikeres szabotázs **{occupier.name}** hátországában! "
                    f"A megszálló stabilitása `-2.5%`-kal csökkent (maradék erő: `{country.resistance_strength:.0f}/100`)."
                )

            else:  # uprising
                if res_str < 60.0 or treasury < 25_000:
                    return await interaction.followup.send(
                        "❌ A felszabadító felkeléshez legalább `60` ellenállási erő és `$25,000` szükséges!",
                        ephemeral=True,
                    )
                # Megkeressük a legutóbb elcsatolt régiót a RoundLog alapján, vagy a megszálló legkisebb régióját
                occ_states = (await session.scalars(select(State).where(State.country_id == occupier.id))).all()
                if not occ_states:
                    return await interaction.followup.send("❌ A megszállónak nincs visszafoglalható régiója.", ephemeral=True)

                target_state = sorted(occ_states, key=lambda s: int(s.current_population or s.base_population or 0))[0]
                from cogs.war import transfer_state_ownership
                info = await transfer_state_ownership(session, target_state, country, rnd, "Felszabadító partizánfelkelés")
                country.treasury -= 25_000
                country.resistance_strength = 15.0
                country.status = "active"
                country.occupier_country_id = None
                msg = (
                    f"🚩 Győzött a felkelés: **{country.name}** partizánjai felszabadították "
                    f"**{info['state_name']}** régiót és visszaállították az államiságot!"
                )

            session.add(RoundLog(round_number=rnd, country_id=country.id, event_type="RESISTANCE_OP", description=msg))

        await interaction.followup.send(msg, ephemeral=True)

    @app_commands.command(name="feladas", description="Jelenlegi országod vagy ellenállásod végleges megszüntetése, hogy újat kérhess")
    async def abandon_country(self, interaction: discord.Interaction):
        async with get_session() as session:
            country = await session.scalar(
                select(Country).where(Country.discord_user_id == interaction.user.id)
            )
            if not country:
                return await interaction.response.send_message(
                    "ℹ️ Jelenleg nincs hozzád rendelt ország — az `/orszag igenyles` paranccsal kérhetsz egyet.",
                    ephemeral=True,
                )
            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            cname, ctag = country.name, country.tag
            from cogs.war import finalize_country_dissolution
            await finalize_country_dissolution(session, country, rnd)

        await interaction.response.send_message(
            f"🏳️ **{cname} (`{ctag}`)** megszüntetve. Mostantól az `/orszag igenyles` paranccsal kérhetsz másik szabad országot!",
            ephemeral=True,
        )

    @app_commands.command(name="igenyles", description="Szabad NPC ország igénylése (ha jelenleg nincs saját országod)")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    async def claim_country(self, interaction: discord.Interaction, country_tag: str):
        await interaction.response.defer()
        async with get_session() as session:
            existing = await session.scalar(
                select(Country).where(Country.discord_user_id == interaction.user.id)
            )
            if existing:
                return await interaction.followup.send(
                    f"❌ Már van aktív országod: **{existing.name} (`{existing.tag}`)**! "
                    f"Előbb használd az `/orszag feladas` parancsot, ha újat szeretnél.",
                    ephemeral=True,
                )

            target = await session.scalar(select(Country).where(Country.tag == country_tag.upper()))
            if not target:
                return await interaction.followup.send("❌ Nem található ilyen ország.", ephemeral=True)
            if target.discord_user_id is not None:
                return await interaction.followup.send("❌ Ez az ország már egy másik játékos irányítása alatt áll!", ephemeral=True)
            if getattr(target, "status", "active") == "dissolved":
                return await interaction.followup.send("❌ Ez az ország korábban feloszlott és nem igényelhető újra.", ephemeral=True)

            target.discord_user_id = interaction.user.id
            target.status = "active"
            target.is_active = True
            from data.seed_data import CountryInitializer
            await CountryInitializer().initialize_country(target, session)
            cname, ctag = target.name, target.tag

        await interaction.followup.send(
            f"🏛️ {interaction.user.mention} átvette **{cname} (`{ctag}`)** irányítását! "
            f"(A Discord rangot és privát szobákat a GM a `/rp-gm assign` paranccsal tudja aktiválni, ha még nem léteznek.)"
        )

async def setup(bot: commands.Bot):
    await bot.add_cog(CountryCog(bot))
    await bot.add_cog(RankingCog(bot))

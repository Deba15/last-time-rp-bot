import os
import discord
from discord.ext import commands
from discord import app_commands
from sqlalchemy import select, func
from database.engine import get_session
from database.models import GameState, Country, State, Province, Sector
from data.hoi4_importer import HOI4Importer
from utils.permissions import admin_only
from cogs.help import build_gm_admin_help_embed


class AdminCog(commands.GroupCog, group_name="rp-admin"):
    """Cog for admin commands."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="setup", description="Admin: a térkép és az országok betöltése a CSV-ből (élő játékon NE!)")
    @admin_only()
    async def setup(self, interaction: discord.Interaction):
        """Setup the game database from HOI4 CSV (idempotent)."""
        await interaction.response.defer()

        try:
            async with get_session() as session:
                state = await session.scalar(select(GameState))
                if not state:
                    state = GameState(
                        current_round=0,
                        start_year=1921,
                        round_duration_days=7.0,
                        game_years_per_round=1.0,
                    )
                    session.add(state)

            csv_file = "kész.csv"
            if not os.path.exists(csv_file):
                csvs = [f for f in os.listdir(".") if f.lower().endswith(".csv")]
                if csvs:
                    csv_file = csvs[0]

            async with get_session() as session:
                importer = HOI4Importer(csv_file)
                await importer.import_all(session)

            async with get_session() as session:
                countries_count = await session.scalar(select(func.count(Country.id)))
                states_count = await session.scalar(select(func.count(State.id)))
                provinces_count = await session.scalar(select(func.count(Province.id)))
                sectors_count = await session.scalar(select(func.count(Sector.id)))

            embed = discord.Embed(title="✅ Betöltve a kezdőállapot", color=discord.Color.green())
            embed.add_field(name="Országok", value=str(countries_count))
            embed.add_field(name="Régiók", value=str(states_count))
            embed.add_field(name="Tartományok", value=str(provinces_count))
            embed.add_field(name="Gazdasági ágazatok", value=str(sectors_count))
            await interaction.followup.send(embed=embed)
        except Exception as e:
            await interaction.followup.send(f"❌ A betöltés elakadt: {e}", ephemeral=True)

    @app_commands.command(name="reset", description="Admin: MINDEN játékadat törlése")
    @admin_only()
    async def reset(self, interaction: discord.Interaction):
        """Reset the database."""
        class ConfirmView(discord.ui.View):
            def __init__(self):
                super().__init__(timeout=60)
                self.value = None

            @discord.ui.button(label="Igen, törlés", style=discord.ButtonStyle.danger)
            async def confirm(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                await btn_interaction.response.send_message("Törlöm az adatbázist…", ephemeral=True)
                self.value = True
                self.stop()

            @discord.ui.button(label="Mégse", style=discord.ButtonStyle.secondary)
            async def cancel(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                await btn_interaction.response.send_message("Rendben, nem törlök semmit.", ephemeral=True)
                self.value = False
                self.stop()

        view = ConfirmView()
        await interaction.response.send_message(
            "⚠️ Biztosan törlöd az összes táblát? Ezt nem lehet visszacsinálni.",
            view=view,
            ephemeral=True,
        )
        await view.wait()

        if view.value:
            from database.engine import Base, engine
            try:
                async with engine.begin() as conn:
                    await conn.run_sync(Base.metadata.drop_all)
                    await conn.run_sync(Base.metadata.create_all)
                await interaction.followup.send(
                    "Az adatbázis üres. Az országokat és ágazatokat a `/rp-admin setup` tölti be újra.",
                    ephemeral=True,
                )
            except Exception as e:
                await interaction.followup.send(f"❌ A törlés elakadt: {e}", ephemeral=True)

    config_group = app_commands.Group(name="config", description="Admin: játékbeállítások")

    @config_group.command(name="round_duration", description="Admin: hány valós nap egy kör")
    @admin_only()
    async def config_round_duration(self, interaction: discord.Interaction, days: float):
        async with get_session() as session:
            state = await session.scalar(select(GameState))
            if not state:
                return await interaction.response.send_message("❌ Még nincs elindított játék.", ephemeral=True)
            state.round_duration_days = days
        await interaction.response.send_message(f"✅ Egy kör mostantól {days:g} valós nap.")

    @config_group.command(name="game_years", description="Admin: hány játékév telik el egy kör alatt")
    @admin_only()
    async def config_game_years(self, interaction: discord.Interaction, years: float):
        async with get_session() as session:
            state = await session.scalar(select(GameState))
            if not state:
                return await interaction.response.send_message("❌ Még nincs elindított játék.", ephemeral=True)
            state.game_years_per_round = years
        await interaction.response.send_message(f"✅ Egy kör mostantól {years:g} játékév.")

    @config_group.command(name="start_year", description="Admin: a játék kezdőéve")
    @admin_only()
    async def config_start_year(self, interaction: discord.Interaction, year: int):
        async with get_session() as session:
            state = await session.scalar(select(GameState))
            if not state:
                return await interaction.response.send_message("❌ Még nincs elindított játék.", ephemeral=True)
            state.start_year = year
        await interaction.response.send_message(f"✅ A kezdőév mostantól {year}.")

    @app_commands.command(name="sugo", description="Admin & GM kézikönyv megjelenítése")
    @admin_only()
    async def admin_help(self, interaction: discord.Interaction):
        embed = build_gm_admin_help_embed(self.bot)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="sync", description="Slash parancsok azonnali szinkronizálása erre a szerverre")
    @admin_only()
    async def sync_commands(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        if interaction.guild:
            self.bot.tree.copy_global_to(guild=interaction.guild)
            synced = await self.bot.tree.sync(guild=interaction.guild)
        else:
            synced = await self.bot.tree.sync()
        await interaction.followup.send(
            f"✅ `{len(synced)}` parancscsoport szinkronizálva.",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(AdminCog(bot))

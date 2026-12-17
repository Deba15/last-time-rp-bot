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

    @app_commands.command(name="setup", description="Initialize or update the game data from CSV")
    @admin_only()
    async def setup(self, interaction: discord.Interaction):
        """Setup the game database from HOI4 CSV (idempotent)."""
        await interaction.response.defer()

        try:
            async with get_session() as session:
                state = await session.scalar(select(GameState))
                if not state:
                    state = GameState(
                        current_round=1,
                        start_year=1936,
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

            embed = discord.Embed(title="Game Setup Complete", color=discord.Color.green())
            embed.add_field(name="Countries", value=str(countries_count))
            embed.add_field(name="States", value=str(states_count))
            embed.add_field(name="Provinces", value=str(provinces_count))
            embed.add_field(name="Economic Sectors", value=str(sectors_count))
            await interaction.followup.send(embed=embed)
        except Exception as e:
            await interaction.followup.send(f"Error during setup: {e}", ephemeral=True)

    @app_commands.command(name="reset", description="Reset all game data")
    @admin_only()
    async def reset(self, interaction: discord.Interaction):
        """Reset the database."""
        class ConfirmView(discord.ui.View):
            def __init__(self):
                super().__init__(timeout=60)
                self.value = None

            @discord.ui.button(label="Confirm Reset", style=discord.ButtonStyle.danger)
            async def confirm(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                await btn_interaction.response.send_message("Resetting database...", ephemeral=True)
                self.value = True
                self.stop()

            @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
            async def cancel(self, btn_interaction: discord.Interaction, button: discord.ui.Button):
                await btn_interaction.response.send_message("Cancelled.", ephemeral=True)
                self.value = False
                self.stop()

        view = ConfirmView()
        await interaction.response.send_message(
            "Are you sure you want to drop and recreate all tables? This cannot be undone.",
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
                    "Database has been reset. Run `/rp-admin setup` to populate countries & sectors.",
                    ephemeral=True,
                )
            except Exception as e:
                await interaction.followup.send(f"Error resetting database: {e}", ephemeral=True)

    config_group = app_commands.Group(name="config", description="Configure game settings")

    @config_group.command(name="round_duration", description="Set real-world days per round")
    @admin_only()
    async def config_round_duration(self, interaction: discord.Interaction, days: float):
        async with get_session() as session:
            state = await session.scalar(select(GameState))
            if not state:
                return await interaction.response.send_message("Game state not initialized.", ephemeral=True)
            state.round_duration_days = days
        await interaction.response.send_message(f"Round duration set to {days} days.")

    @config_group.command(name="game_years", description="Set game years per round")
    @admin_only()
    async def config_game_years(self, interaction: discord.Interaction, years: float):
        async with get_session() as session:
            state = await session.scalar(select(GameState))
            if not state:
                return await interaction.response.send_message("Game state not initialized.", ephemeral=True)
            state.game_years_per_round = years
        await interaction.response.send_message(f"Game years per round set to {years}.")

    @config_group.command(name="start_year", description="Set start year")
    @admin_only()
    async def config_start_year(self, interaction: discord.Interaction, year: int):
        async with get_session() as session:
            state = await session.scalar(select(GameState))
            if not state:
                return await interaction.response.send_message("Game state not initialized.", ephemeral=True)
            state.start_year = year
        await interaction.response.send_message(f"Start year set to {year}.")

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

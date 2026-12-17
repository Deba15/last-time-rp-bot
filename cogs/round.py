import discord
from discord.ext import commands
from discord import app_commands
from database.engine import get_session
from database.models import GameState, Country, RoundLog
from simulation.round_manager import RoundManager
from utils.permissions import gm_only
from utils.audit import send_audit_log
from utils.formatters import format_currency, format_population
from sqlalchemy import select
from cogs.country import country_autocomplete
import json
import os
import shutil
from datetime import datetime

class RoundCog(commands.GroupCog, group_name="kor"):
    """Cog for round management commands."""
    
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="info", description="Show current round info")
    async def info(self, interaction: discord.Interaction):
        """Show current round details."""
        async with get_session() as session:
            state = await session.scalar(select(GameState))
            if not state:
                return await interaction.response.send_message("Game state not initialized.", ephemeral=True)
            
            current_year = state.start_year + (state.current_round * state.game_years_per_round)
            last_closed = state.last_round_close.strftime("%Y-%m-%d %H:%M:%S") if state.last_round_close else "Never"

            embed = discord.Embed(title="Current Round Information", color=discord.Color.blue())
            embed.add_field(name="Round Number", value=str(state.current_round))
            embed.add_field(name="Game Year", value=f"{current_year:.2f}")
            embed.add_field(name="Last Closed", value=last_closed)
            await interaction.response.send_message(embed=embed)

    @app_commands.command(name="close", description="Close the current round")
    @gm_only()
    async def close(self, interaction: discord.Interaction):
        """Process and close the current round."""
        await interaction.response.defer()
        try:
            async with get_session() as session:
                manager = RoundManager()
                # Create backup
                state = await session.scalar(select(GameState))
                if not state:
                    return await interaction.followup.send("Game state not initialized.", ephemeral=True)

                os.makedirs("backups", exist_ok=True)
                backup_data = {"round": state.current_round, "timestamp": datetime.utcnow().isoformat()}
                with open(f"backups/backup_round_{state.current_round}.json", "w", encoding="utf-8") as f:
                    json.dump(backup_data, f)
                if os.path.exists("game.db"):
                    shutil.copy2("game.db", f"backups/game_round_{state.current_round}.db")

                await manager.close_round(session)
                await session.commit()

            await send_audit_log(
                self.bot,
                "🔄 Körzárás végrehajtva",
                f"GM: {interaction.user.mention}\nLezárt kör: {state.current_round} -> Következő kör: {state.current_round + 1}",
                discord.Color.green(),
            )
                
            embed = discord.Embed(title=f"Round Closed Successfully", description=f"Advanced to the next round.", color=discord.Color.green())
            await interaction.followup.send(embed=embed)
        except Exception as e:
            await interaction.followup.send(f"Error closing round: {e}", ephemeral=True)

    @app_commands.command(name="history", description="Show round history for a country")
    @app_commands.autocomplete(country_tag=country_autocomplete)
    async def history(self, interaction: discord.Interaction, country_tag: str | None = None, rounds: int = 5):
        """Shows historical data for a country from RoundLog."""
        await interaction.response.defer()
        limit_n = max(1, min(rounds, 15))
        async with get_session() as session:
            if country_tag:
                stmt = select(Country).where(Country.tag == country_tag.upper())
            else:
                stmt = select(Country).where(Country.discord_user_id == interaction.user.id)
            country = await session.scalar(stmt)
            if not country:
                return await interaction.followup.send("Country not found.", ephemeral=True)

            logs = (await session.execute(
                select(RoundLog)
                .where(RoundLog.country_id == country.id)
                .order_by(RoundLog.round_number.desc(), RoundLog.id.desc())
                .limit(limit_n)
            )).scalars().all()

            embed = discord.Embed(
                title=f"📜 Körnapló: {country.name} ({country.tag})",
                color=discord.Color.blue(),
            )
            if not logs:
                embed.description = "Még nincs rögzített körnapló ehhez az országhoz."
                return await interaction.followup.send(embed=embed)

            for log in logs:
                details = [log.description]
                if isinstance(log.data, dict):
                    gdp_v = log.data.get("gdp")
                    pop_v = log.data.get("total_population")
                    stab_v = log.data.get("stability")
                    events_v = log.data.get("events") or []
                    stats_parts = []
                    if gdp_v is not None:
                        stats_parts.append(f"GDP: {format_currency(float(gdp_v), country.currency_symbol)}")
                    if pop_v is not None:
                        stats_parts.append(f"Népesség: {format_population(int(pop_v))}")
                    if stab_v is not None:
                        stats_parts.append(f"Stabilitás: {float(stab_v)*100:.0f}%")
                    if stats_parts:
                        details.append(" | ".join(stats_parts))
                    if events_v:
                        ev_text = ", ".join(e.get("message", str(e)) if isinstance(e, dict) else str(e) for e in events_v)
                        details.append(f"Események: {ev_text}")
                embed.add_field(
                    name=f"Kör #{log.round_number} ({log.event_type})",
                    value="\n".join(details)[:1024],
                    inline=False,
                )

            await interaction.followup.send(embed=embed)

async def setup(bot: commands.Bot):
    await bot.add_cog(RoundCog(bot))

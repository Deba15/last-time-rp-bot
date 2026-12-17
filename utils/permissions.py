import discord
from discord import app_commands
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from database.models import Country

from config import Config

def is_gm(interaction: discord.Interaction) -> bool:
    """Check if user has GM role."""
    if not isinstance(interaction.user, discord.Member):
        return False
    return any(role.name == Config.GM_ROLE_NAME for role in interaction.user.roles)

def is_admin(interaction: discord.Interaction) -> bool:
    """Check if user has Admin role or is server owner."""
    if not isinstance(interaction.user, discord.Member):
        return False
    if interaction.guild and interaction.user.id == interaction.guild.owner_id:
        return True
    if interaction.user.guild_permissions.administrator:
        return True
    return any(role.name == Config.ADMIN_ROLE_NAME for role in interaction.user.roles)

async def is_country_owner(interaction: discord.Interaction, country_id: int, session: AsyncSession) -> bool:
    """Check if user owns the country."""
    stmt = select(Country).where(Country.id == country_id)
    result = await session.execute(stmt)
    country = result.scalar_one_or_none()
    
    if not country:
        return False
        
    if country.discord_user_id is not None:
        return str(country.discord_user_id) == str(interaction.user.id)
    return False

def gm_only():
    """Decorator to require GM role."""
    def predicate(interaction: discord.Interaction) -> bool:
        return is_gm(interaction) or is_admin(interaction)
    return app_commands.check(predicate)

def admin_only():
    """Decorator to require Admin role."""
    def predicate(interaction: discord.Interaction) -> bool:
        return is_admin(interaction)
    return app_commands.check(predicate)

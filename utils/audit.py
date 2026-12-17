import discord
from discord.ext import commands
from config import Config


async def send_audit_log(
    bot: commands.Bot,
    title: str,
    description: str,
    color: discord.Color = discord.Color.blurple(),
) -> None:
    """Send an audit log embed to the configured GM_CHANNEL_ID if set and reachable."""
    channel_id = Config.GM_CHANNEL_ID
    if not channel_id or channel_id <= 0:
        return

    channel = bot.get_channel(channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(channel_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return

    if not isinstance(channel, discord.abc.Messageable):
        return

    embed = discord.Embed(title=title, description=description, color=color)
    try:
        await channel.send(embed=embed)
    except discord.HTTPException:
        pass

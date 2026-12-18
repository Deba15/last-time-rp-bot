import discord
from discord.ext import commands
import os
import logging
from config import Config
from database.engine import init_db

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

class GeopoliticsBot(commands.Bot):
    """Main bot entry point."""
    
    def __init__(self):
        intents = discord.Intents.default()
        # A belügy-szobába írt posztok szövegét olvassa (automatikus belügy-beküldés). A Developer
        # Portalon a „Message Content Intent” is legyen bekapcsolva, különben a bot nem indul el.
        intents.message_content = os.getenv("MESSAGE_CONTENT_INTENT", "1").strip() != "0"
        # A rangalapú körlevélhez kell (a rang tagjainak listája). CSAK akkor kapcsold be a .env-ben
        # (MEMBERS_INTENT=1), ha a Developer Portalon a „Server Members Intent” is be van kapcsolva,
        # különben a bot el sem indul.
        intents.members = os.getenv("MEMBERS_INTENT", "0").strip() == "1"
        intents.presences = False
        super().__init__(command_prefix=commands.when_mentioned_or("rp!"), intents=intents)

    async def setup_hook(self):
        """Initializes database and loads cogs on startup."""
        await init_db()
        logger.info("Database initialized.")
        for filename in sorted(os.listdir('./cogs')):  # minden rendszeren azonos sorrend
            if filename.endswith('.py') and not filename.startswith('__'):
                await self.load_extension(f'cogs.{filename[:-3]}')
        await self.tree.sync()
        logger.info("Cogs loaded and slash commands synced.")

    async def on_ready(self):
        """Called when the bot is fully ready."""
        logger.info(f"Bot connected as {self.user} (ID: {self.user.id})")

    async def on_app_command_error(self, interaction: discord.Interaction, error: discord.app_commands.AppCommandError):
        """Global error handler for app commands."""
        original = getattr(error, "original", error)
        if isinstance(original, discord.errors.NotFound) and getattr(original, "code", None) == 10062:
            logger.warning("Interaction expired (10062 Unknown interaction) before response.")
            return

        logger.error("App command error: %s", original, exc_info=original)
        error_msg = f"❌ Hiba történt a parancs futtatása közben: `{original}`"
        try:
            if interaction.response.is_done():
                await interaction.followup.send(error_msg, ephemeral=True)
            else:
                await interaction.response.send_message(error_msg, ephemeral=True)
        except (discord.errors.NotFound, discord.HTTPException):
            pass

if __name__ == "__main__":
    bot = GeopoliticsBot()
    bot.run(Config.BOT_TOKEN)


import os
from dotenv import load_dotenv

load_dotenv()

class Config:
    """Configuration class for the Discord Bot."""
    BOT_TOKEN = os.getenv("BOT_TOKEN")
    DATABASE_URL = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///game.db")
    GM_ROLE_NAME = os.getenv("GM_ROLE_NAME", "GM")
    ADMIN_ROLE_NAME = os.getenv("ADMIN_ROLE_NAME", "Admin")
    GM_CHANNEL_ID: int = int(os.getenv('GM_CHANNEL_ID', '0'))

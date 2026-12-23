"""Üzenet egy ország privát „parancsok-és-kémkedés” szobájába."""
from __future__ import annotations

import logging
from typing import Optional

import discord

logger = logging.getLogger(__name__)
GM_RANGOK = ("gm", "game master", "admin")


def _parancs_szoba(csatornak) -> Optional[discord.TextChannel]:
    return next((c for c in csatornak if "parancsok" in c.name.lower()), None)


async def parancs_szoba(client: discord.Client, orszag) -> Optional[discord.TextChannel]:
    """Az ország szobája a kategória neve alapján; ha az országot közben átnevezték, akkor a vezetője rangja alapján."""
    for guild in client.guilds:
        kat = discord.utils.find(lambda c: c.name.lower() == orszag.name.lower(), guild.categories)
        szoba = _parancs_szoba(kat.text_channels) if kat else None
        if szoba:
            return szoba
    for guild in client.guilds:
        try:
            tag = guild.get_member(orszag.discord_user_id) or await guild.fetch_member(orszag.discord_user_id)
        except discord.HTTPException:
            continue
        # a GM-rang minden szobát lát, az alaprang mindenkié: ezek nem mondják meg, melyik szoba az övé
        rangok = {r.id for r in tag.roles if r.name.lower() not in GM_RANGOK and r.id != guild.id}
        jo = [c for c in guild.text_channels if "parancsok" in c.name.lower()
              and any(getattr(k, "id", None) in rangok and v.read_messages for k, v in c.overwrites.items())]
        if len(jo) == 1:               # több találatnál inkább DM, nehogy más szobájába menjen
            return jo[0]
    return None


async def orszagnak_kuld(client: discord.Client, orszag, szoveg: str, kiveve: Optional[int] = None, **kw) -> bool:
    """A játékos szobájába ír (megjelöli), ha nincs szoba, akkor DM-ben. A kiveve csatornába nem küld újra.
    Hiba esetén sem dob kivételt: a csata eredménye nem múlhat egy üzeneten."""
    uid = orszag.discord_user_id
    if not uid:
        return False
    try:
        szoba = await parancs_szoba(client, orszag)
        if szoba:
            if szoba.id == kiveve:
                return False
            try:
                await szoba.send(f"<@{uid}> {szoveg}", **kw)
                return True
            except discord.HTTPException:
                logger.warning("Nem tudtam írni a(z) %s szobába, DM-ben küldöm.", szoba.name)
        user = client.get_user(uid) or await client.fetch_user(uid)
        await user.send(szoveg, **kw)
        return True
    except Exception:
        logger.warning("Nem sikerült értesíteni: %s", orszag.name, exc_info=True)
        return False

"""
Könyvelő: privát üzenetben szól a játékosnak, ha csődbe ment az országa (üres a kincstár), vagy rég / keveset RP-zett.
Alapból ki van kapcsolva; GM kapcsolja be: /konyvelo kapcsolo
"""
import asyncio
import logging
from typing import List, Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks
from sqlalchemy import delete, select

from database.engine import get_session
from database.models import Country, GameState, KonyveloAllapot
from utils.audit import send_audit_log
from utils.konyvelo import Jelzes, elkuldve, helyzet, szoveg, szovegek, teendok
from utils.permissions import gm_only

logger = logging.getLogger(__name__)

ELLENORZES_PERC = 15
MAX_EMBED = 8  # a Discord 6000 karakteres üzenetkorlátja miatt; a többi a következő ellenőrzéskor megy
SZINEK = {1: discord.Color.gold(), 2: discord.Color.orange(), 3: discord.Color.red()}


def _embed(j: Jelzes, cim: str, leiras: str) -> discord.Embed:
    return discord.Embed(title=cim, description=leiras or None, color=SZINEK[j.suly])


async def _jatekosok(session) -> List[Country]:
    return list((await session.scalars(select(Country).where(
        Country.discord_user_id.isnot(None), Country.status != "dissolved").order_by(Country.name))).all())


async def _rang_tagjai(bot: commands.Bot, rang: discord.Role) -> dict:
    """A rang tagjai (botok nélkül), discord id -> megjelenített név.

    REST-ből lapozva kérjük le a taglistát (GET /guilds/{id}/members, 1000-esével). Ehhez elég, ha a
    Developer Portalon be van kapcsolva a Server Members Intent: a gateway-intent (.env) nem kell,
    és a gyorsítótárra sem hagyatkozunk. Ha a portálon ki van kapcsolva, discord.Forbidden jön."""
    if bot.intents.members and rang.guild.chunked:
        return {m.id: m.display_name for m in rang.members if not m.bot}
    tagok, utana = {}, None
    while True:
        lap = await bot.http.get_members(rang.guild.id, 1000, utana)
        for m in lap:
            user = m.get("user") or {}
            if user.get("bot") or str(rang.id) not in (m.get("roles") or []):
                continue
            tagok[int(user["id"])] = m.get("nick") or user.get("global_name") or user.get("username") or user["id"]
        if len(lap) < 1000:
            return tagok
        utana = int(lap[-1]["user"]["id"])


@app_commands.guild_only()
class KonyveloCog(commands.GroupCog, group_name="konyvelo", description="Privát figyelmeztetés csőd és inaktivitás esetén"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        self.figyelo.start()

    async def cog_unload(self) -> None:
        self.figyelo.cancel()

    @tasks.loop(minutes=ELLENORZES_PERC)
    async def figyelo(self) -> None:
        try:
            await self.ellenorzes()
        except Exception:  # egy hiba ne állítsa le végleg a figyelőt
            logger.exception("A könyvelő ellenőrzése hibára futott")

    @figyelo.before_loop
    async def _varj(self) -> None:
        await self.bot.wait_until_ready()

    async def ellenorzes(self) -> None:
        async with get_session() as session:
            config = await session.scalar(select(GameState.config).limit(1))
            if not (config or {}).get("konyvelo_be"):
                return
            idk = [c.id for c in await _jatekosok(session)]

        osszes = szovegek()
        sikertelen = []
        for cid in idk:
            async with get_session() as session:
                c = await session.get(Country, cid)
                if not c or not c.discord_user_id:
                    continue
                uid, orszag, tag = int(c.discord_user_id), c.name, c.tag
                jelzesek = await teendok(session, c)

            kesz = [(j, t) for j in jelzesek if (t := szoveg(osszes, j, orszag))][:MAX_EMBED]
            if not kesz:
                continue
            try:
                user = self.bot.get_user(uid) or await self.bot.fetch_user(uid)
                await user.send(f"📒 **A könyvelőd jelenti – {orszag}**",
                                embeds=[_embed(j, *t) for j, t in kesz])
            except (discord.Forbidden, discord.NotFound):
                sikertelen.append(f"<@{uid}> – {orszag} ({tag})")  # rögzítjük, hogy ne próbálja negyedóránként
            except discord.HTTPException as exc:
                logger.warning("Könyvelő: %s üzenete nem ment ki, később újrapróbálom (%s)", tag, exc)
                continue
            async with get_session() as session:
                await elkuldve(session, cid, uid, [j for j, _ in kesz])

        if sikertelen:
            await send_audit_log(
                self.bot, "📒 Nem kézbesíthető könyvelői üzenet",
                ("Ezek a játékosok nem fogadnak privát üzenetet a bottól:\n" + "\n".join(sikertelen))[:4000],
                discord.Color.orange())

    @app_commands.command(name="kapcsolo", description="GM: a privát figyelmeztetések be- vagy kikapcsolása")
    @app_commands.describe(be="True: bekapcsolás, False: kikapcsolás")
    @gm_only()
    async def kapcsolo(self, interaction: discord.Interaction, be: bool):
        async with get_session() as session:
            gs = await session.scalar(select(GameState).limit(1))
            if not gs:
                return await interaction.response.send_message("❌ Nincs elindított játék.", ephemeral=True)
            volt = bool((gs.config or {}).get("konyvelo_be"))
            gs.config = {**(gs.config or {}), "konyvelo_be": be}
            if be and not volt:  # szünet után a kihagyott napokért ne szóljon
                await session.execute(delete(KonyveloAllapot))
            db = len(await _jatekosok(session))
        await interaction.response.send_message(
            f"📒 A könyvelő **bekapcsolva**. {db} országot figyel, {ELLENORZES_PERC} percenként ellenőriz."
            if be else "📒 A könyvelő **kikapcsolva**, nem küld több üzenetet.", ephemeral=True)

    @app_commands.command(name="allapot", description="GM: kinek milyen gondja van most (nem küld üzenetet)")
    @gm_only()
    async def allapot(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        sorok = []
        async with get_session() as session:
            gs = await session.scalar(select(GameState).limit(1))
            be = bool(((gs.config if gs else None) or {}).get("konyvelo_be"))
            for c in await _jatekosok(session):
                gondok = sorted(await helyzet(session, c, gs.current_round if gs else 0), key=lambda j: -j.suly)
                lista = ", ".join(f"`{j.kulcs}`" for j in gondok) or "nincs gond"
                sorok.append(f"**{c.name}** (<@{c.discord_user_id}>): {lista}")
        ures = [k for k, v in szovegek().items() if not v]
        szoveg_ = "\n".join(sorok) or "Még nincs játékoshoz rendelt ország."
        if len(szoveg_) > 3500:
            szoveg_ = szoveg_[:3500].rsplit("\n", 1)[0] + "\n…"
        if ures:
            szoveg_ += "\n\nNincs szövege, ezért nem megy ki: " + ", ".join(f"`{k}`" for k in ures)
        await interaction.followup.send(embed=discord.Embed(
            title=f"📒 Könyvelő: {'bekapcsolva' if be else 'kikapcsolva'}", description=szoveg_[:4096],
            color=discord.Color.blurple()), ephemeral=True)

    @app_commands.command(name="korlevel", description="GM: privát üzenet egy rang minden tagjának (vagy az országos játékosoknak)")
    @app_commands.describe(
        szoveg="Az üzenet szövege, változtatás nélkül megy ki",
        rang="Ennek a rangnak minden tagja megkapja (pl. Játékos). Ha üres: akiknek van országa",
    )
    @gm_only()
    async def korlevel(self, interaction: discord.Interaction, szoveg: str, rang: Optional[discord.Role] = None):
        await interaction.response.defer(ephemeral=True)
        cimzettek = {}  # discord id -> név a jelentéshez
        if rang is not None:
            try:
                cimzettek = await _rang_tagjai(self.bot, rang)
            except discord.Forbidden:
                return await interaction.followup.send(
                    "📨 Nem ment ki semmi: a Discord nem adja ki a botnak a szerver taglistáját.\n"
                    "Developer Portal → a bot → **Bot** fül → **Server Members Intent** bekapcsolása "
                    "és **Save Changes**. Újraindítás nem kell.\n"
                    "Addig rang nélkül használd: akkor azok kapják meg, akiknek van országa.", ephemeral=True)
            if not cimzettek:
                return await interaction.followup.send(
                    f"📨 Nem ment ki semmi: a {rang.mention} rangnak nincs tagja.", ephemeral=True)
        else:
            async with get_session() as session:
                for c in await _jatekosok(session):  # egy játékos több országgal is csak egyszer kapja meg
                    cimzettek.setdefault(int(c.discord_user_id), c.name)
            if not cimzettek:
                return await interaction.followup.send(
                    "📨 Nem ment ki semmi: ebben a játékban még egy országhoz sincs játékos rendelve. "
                    "Add meg a `rang` mezőt (pl. Játékos), vagy előbb oszd ki az országokat "
                    "(`/rp-gm assign`, a webes admin felület, vagy a játékos `/orszag igenyles`).", ephemeral=True)
        kezbesitve, sikertelen = 0, []
        for uid, orszag in cimzettek.items():
            try:
                user = self.bot.get_user(uid) or await self.bot.fetch_user(uid)
                await user.send(szoveg)
                kezbesitve += 1
            except discord.HTTPException:
                sikertelen.append(f"<@{uid}> – {orszag}")
            await asyncio.sleep(1)  # a Discord privátüzenet-korlátja miatt
        valasz = f"📨 Körlevél kiküldve: **{kezbesitve}/{len(cimzettek)}** címzettnek" + (f" ({rang.mention})." if rang else ".")
        if sikertelen:
            valasz += "\nNem fogad privát üzenetet a bottól:\n" + "\n".join(sikertelen)
        await interaction.followup.send(valasz[:2000], ephemeral=True)
        await send_audit_log(self.bot, "📨 Körlevél", f"{interaction.user.mention}: {szoveg}"[:4000],
                             discord.Color.blurple())

    @app_commands.command(name="proba", description="GM: egy szöveg kipróbálása, csak neked küldi el privátban")
    @app_commands.describe(helyzet="A helyzet neve a szövegfájlból")
    @gm_only()
    async def proba(self, interaction: discord.Interaction, helyzet: str):
        await interaction.response.defer(ephemeral=True)
        j = Jelzes("proba", helyzet, 1, ertek="42", nev="Példa")
        kesz = szoveg(szovegek(), j, "Példaország")
        if not kesz:
            return await interaction.followup.send("❌ Ehhez a helyzethez nincs szöveg.", ephemeral=True)
        try:
            await interaction.user.send("📒 **A könyvelőd jelenti – Példaország** (próba)", embed=_embed(j, *kesz))
        except discord.Forbidden:
            return await interaction.followup.send("❌ Nem fogadsz privát üzenetet a bottól.", ephemeral=True)
        await interaction.followup.send("✅ Elküldtem neked privátban.", ephemeral=True)

    @proba.autocomplete("helyzet")
    async def _helyzetek(self, interaction: discord.Interaction, current: str):
        return [app_commands.Choice(name=k, value=k) for k in szovegek() if current.lower() in k][:25]


async def setup(bot: commands.Bot):
    await bot.add_cog(KonyveloCog(bot))

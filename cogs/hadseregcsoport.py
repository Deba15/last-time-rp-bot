"""/hadseregcsoport parancsok: csoport létrehozása, alakulatok beosztása, kiküldés a frontra."""
import datetime
from typing import List, Optional

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import select

from cogs.country import country_autocomplete
from database.engine import get_session
from database.models import Country, GameState, Hadseregcsoport, HadseregcsoportEgyseg
from simulation import hadseregcsoport as hcs
from utils.formatters import format_number


async def _cel_orszag(session, interaction: discord.Interaction, orszag: Optional[str]) -> Optional[Country]:
    """GM bármelyik országot kezelheti, a játékos csak a sajátját."""
    from utils.permissions import is_gm, is_admin
    if orszag and (is_gm(interaction) or is_admin(interaction)):
        return await session.scalar(select(Country).where(Country.tag == orszag.upper()))
    sajat = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
    if orszag and sajat and sajat.tag != orszag.upper():
        return None
    return sajat


def _gm(interaction: discord.Interaction) -> bool:
    from utils.permissions import is_gm, is_admin
    return is_gm(interaction) or is_admin(interaction)


async def _sajat_orszag_ac(session, interaction) -> Optional[Country]:
    orszag = getattr(interaction.namespace, "orszag", None)
    return await _cel_orszag(session, interaction, orszag)


async def csoport_autocomplete(interaction: discord.Interaction, current: str) -> List[app_commands.Choice[str]]:
    async with get_session() as session:
        c = await _sajat_orszag_ac(session, interaction)
        if not c:
            return []
        return [app_commands.Choice(name=cs.nev[:100], value=cs.nev[:100])
                for cs in await hcs.csoportok(session, c.id) if current.lower() in cs.nev.lower()][:25]


async def egyseg_autocomplete(interaction: discord.Interaction, current: str) -> List[app_commands.Choice[str]]:
    """Beosztásnál a szabad aktív alakulatok, kivonásnál a csoportban lévők."""
    async with get_session() as session:
        c = await _sajat_orszag_ac(session, interaction)
        if not c:
            return []
        cs, eg, kesz = await hcs.igazit(session, c.id)
        if interaction.command and interaction.command.name == "kivon":
            nev = getattr(interaction.namespace, "csoport", None)
            csop = next((x for x in cs if x.nev == nev), None)
            sorok = eg.get(csop.id, []) if csop else []
            opciok = [(e.kulcs, f"{kesz.get(e.kulcs, {}).get('nev', e.kulcs)} — {e.darab} a csoportban") for e in sorok]
        else:
            foglalt = hcs.beosztva(eg)
            opciok = [(k, f"{v['nev']} — {v['aktiv'] - foglalt.get(k, 0)} szabad")
                      for k, v in kesz.items() if v["aktiv"] - foglalt.get(k, 0) > 0]
        return [app_commands.Choice(name=n[:100], value=k) for k, n in opciok if current.lower() in n.lower()][:25]


async def haboru_autocomplete(interaction: discord.Interaction, current: str) -> List[app_commands.Choice[int]]:
    from cogs.war import War, WarParticipant
    async with get_session() as session:
        c = await _sajat_orszag_ac(session, interaction)
        if not c:
            return []
        wars = (await session.scalars(
            select(War).join(WarParticipant, WarParticipant.war_id == War.id)
            .where(War.status == "active", WarParticipant.country_id == c.id)
        )).all()
        return [app_commands.Choice(name=f"#{w.id} — {w.name}"[:100], value=w.id)
                for w in wars if current.lower() in (w.name or "").lower()][:25]


class HadseregcsoportCog(commands.GroupCog, group_name="hadseregcsoport",
                         description="Hadseregcsoportok: a haderő felosztása és kiküldése a frontokra"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        super().__init__()

    async def _kor(self, session) -> int:
        gs = await session.scalar(select(GameState).limit(1))
        return gs.current_round if gs else 1

    async def _csoport(self, session, country: Country, nev: str) -> Optional[Hadseregcsoport]:
        return await session.scalar(select(Hadseregcsoport).where(
            Hadseregcsoport.country_id == country.id, Hadseregcsoport.nev == nev.strip()))

    # ------------------------------------------------------------------ létrehozás / feloszlatás
    @app_commands.command(name="letrehoz", description="Új hadseregcsoport létrehozása")
    @app_commands.describe(nev="A csoport neve, pl. Keleti Hadseregcsoport",
                           orszag="Csak játékvezetőnek: melyik ország")
    @app_commands.autocomplete(orszag=country_autocomplete)
    async def letrehoz(self, interaction: discord.Interaction, nev: str, orszag: Optional[str] = None):
        await interaction.response.defer(ephemeral=True)
        nev = nev.strip()[:60]
        async with get_session() as session:
            c = await _cel_orszag(session, interaction, orszag)
            if not c:
                return await interaction.followup.send("❌ Nincs országod, vagy más országát csak a játékvezető kezelheti.", ephemeral=True)
            if not nev:
                return await interaction.followup.send("❌ Adj nevet a csoportnak.", ephemeral=True)
            meglevo = await hcs.csoportok(session, c.id)
            if len(meglevo) >= hcs.MAX_CSOPORT:
                return await interaction.followup.send(f"❌ Legfeljebb {hcs.MAX_CSOPORT} hadseregcsoportod lehet.", ephemeral=True)
            if any(x.nev == nev for x in meglevo):
                return await interaction.followup.send("❌ Már van ilyen nevű hadseregcsoportod.", ephemeral=True)
            session.add(Hadseregcsoport(country_id=c.id, nev=nev))
        elso = "" if meglevo else (
            "\n\nEz az első csoportod. Mostantól háborúban csak a frontra kiküldött csoportjaid támadnak; "
            "a saját régióidat az otthon maradt erő is védi, fél erővel.")
        await interaction.followup.send(
            f"✅ Létrejött a(z) **{nev}** ({c.name}). Alakulatokat az `/attekintes` Hadsereg lapján, a Hadseregcsoportok gombbal (vagy a `/hadseregcsoport beoszt` paranccsal) tehetsz bele.{elso}",
            ephemeral=True)

    @app_commands.command(name="feloszlat", description="Hadseregcsoport feloszlatása (az alakulatai hazatérnek)")
    @app_commands.autocomplete(csoport=csoport_autocomplete, orszag=country_autocomplete)
    async def feloszlat(self, interaction: discord.Interaction, csoport: str, orszag: Optional[str] = None):
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            c = await _cel_orszag(session, interaction, orszag)
            cs = await self._csoport(session, c, csoport) if c else None
            if not cs:
                return await interaction.followup.send("❌ Nincs ilyen hadseregcsoportod.", ephemeral=True)
            maradt = len(await hcs.csoportok(session, c.id)) - 1
            for e in (await session.scalars(select(HadseregcsoportEgyseg).where(HadseregcsoportEgyseg.csoport_id == cs.id))).all():
                await session.delete(e)
            await session.delete(cs)
        tipp = "" if maradt > 0 else "\nTöbb csoportod nincs, így újra a teljes haderőd harcol minden háborúban."
        await interaction.followup.send(f"✅ A(z) **{csoport}** feloszlott, az alakulatai otthon állnak.{tipp}", ephemeral=True)

    @app_commands.command(name="atnevez", description="Hadseregcsoport átnevezése")
    @app_commands.autocomplete(csoport=csoport_autocomplete, orszag=country_autocomplete)
    async def atnevez(self, interaction: discord.Interaction, csoport: str, uj_nev: str, orszag: Optional[str] = None):
        await interaction.response.defer(ephemeral=True)
        uj_nev = uj_nev.strip()[:60]
        async with get_session() as session:
            c = await _cel_orszag(session, interaction, orszag)
            cs = await self._csoport(session, c, csoport) if c else None
            if not cs:
                return await interaction.followup.send("❌ Nincs ilyen hadseregcsoportod.", ephemeral=True)
            if not uj_nev or await self._csoport(session, c, uj_nev):
                return await interaction.followup.send("❌ Adj meg egy új, még nem használt nevet.", ephemeral=True)
            cs.nev = uj_nev
        await interaction.followup.send(f"✅ A(z) **{csoport}** új neve: **{uj_nev}**.", ephemeral=True)

    @app_commands.command(name="alapbeosztas", description="[GM] Az aktív haderő alapbeosztása hadseregcsoportokba (ahol még nincs csoport)")
    @app_commands.describe(orszag="Csak ez az ország (üresen: minden ország, amelynek még nincs csoportja)")
    @app_commands.autocomplete(orszag=country_autocomplete)
    async def alapbeosztas(self, interaction: discord.Interaction, orszag: Optional[str] = None):
        if not _gm(interaction):
            return await interaction.response.send_message("❌ Ezt csak a játékvezető futtathatja.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            if orszag:
                c = await session.scalar(select(Country).where(Country.tag == orszag.upper()))
                if not c:
                    return await interaction.followup.send("❌ Nincs ilyen ország.", ephemeral=True)
                db = await hcs.alap_beosztas(session, c)
            else:
                db = await hcs.alap_beosztas_mind(session)
        await interaction.followup.send(
            f"✅ {db} hadseregcsoport jött létre." if db else
            "ℹ️ Nem jött létre új csoport: ahol van aktív haderő, ott már vannak csoportok.", ephemeral=True)

    # ------------------------------------------------------------------ beosztás / kivonás
    @app_commands.command(name="beoszt", description="Aktív alakulatok beosztása egy hadseregcsoportba")
    @app_commands.describe(csoport="A hadseregcsoport", egyseg="Melyik alakulattípus",
                           darab="Hány alakulat (üresen: az összes szabad)", orszag="Csak játékvezetőnek")
    @app_commands.autocomplete(csoport=csoport_autocomplete, egyseg=egyseg_autocomplete, orszag=country_autocomplete)
    async def beoszt(self, interaction: discord.Interaction, csoport: str, egyseg: str,
                     darab: Optional[app_commands.Range[int, 1, 100000]] = None, orszag: Optional[str] = None):
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            c = await _cel_orszag(session, interaction, orszag)
            cs = await self._csoport(session, c, csoport) if c else None
            if not cs:
                return await interaction.followup.send("❌ Nincs ilyen hadseregcsoportod.", ephemeral=True)
            _, eg, kesz = await hcs.igazit(session, c.id)
            k = kesz.get(egyseg)
            if not k:
                return await interaction.followup.send("❌ Ilyen alakulatod nincs. Válassz a listából.", ephemeral=True)
            szabad = k["aktiv"] - hcs.beosztva(eg).get(egyseg, 0)
            if szabad <= 0:
                return await interaction.followup.send(
                    f"❌ Nincs szabad aktív **{k['nev']}**: mind be van osztva valahová, vagy tartalékban/kiképzésen van.", ephemeral=True)
            db = min(darab or szabad, szabad)
            sor = next((e for e in eg.get(cs.id, []) if e.kulcs == egyseg), None)
            if sor:
                sor.darab = (sor.darab or 0) + db
            else:
                session.add(HadseregcsoportEgyseg(csoport_id=cs.id, kulcs=egyseg, darab=db))
            hely = "a fronton van" if cs.war_id else "otthon áll"
        megj = f" (csak {db} volt szabad)" if darab and db < darab else ""
        await interaction.followup.send(
            f"✅ **{db}× {k['nev']}** bekerült a(z) **{csoport}** csoportba{megj}. A csoport {hely}.", ephemeral=True)

    @app_commands.command(name="kivon", description="Alakulatok kivonása egy hadseregcsoportból (hazatérnek)")
    @app_commands.describe(csoport="A hadseregcsoport", egyseg="Melyik alakulattípus",
                           darab="Hány alakulat (üresen: mind)", orszag="Csak játékvezetőnek")
    @app_commands.autocomplete(csoport=csoport_autocomplete, egyseg=egyseg_autocomplete, orszag=country_autocomplete)
    async def kivon(self, interaction: discord.Interaction, csoport: str, egyseg: str,
                    darab: Optional[app_commands.Range[int, 1, 100000]] = None, orszag: Optional[str] = None):
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            c = await _cel_orszag(session, interaction, orszag)
            cs = await self._csoport(session, c, csoport) if c else None
            if not cs:
                return await interaction.followup.send("❌ Nincs ilyen hadseregcsoportod.", ephemeral=True)
            _, eg, kesz = await hcs.igazit(session, c.id)
            sor = next((e for e in eg.get(cs.id, []) if e.kulcs == egyseg), None)
            if not sor:
                return await interaction.followup.send("❌ Ilyen alakulat nincs ebben a csoportban.", ephemeral=True)
            db = min(darab or sor.darab, sor.darab)
            sor.darab -= db
            if sor.darab <= 0:
                await session.delete(sor)
            nev = kesz.get(egyseg, {}).get("nev", egyseg)
        await interaction.followup.send(f"✅ **{db}× {nev}** kivonva a(z) **{csoport}** csoportból, otthon áll.", ephemeral=True)

    # ------------------------------------------------------------------ kiküldés / hazahívás
    @app_commands.command(name="kikuld", description="Hadseregcsoport kiküldése egy háború frontjára")
    @app_commands.describe(csoport="A hadseregcsoport", haboru="Melyik háború frontjára", orszag="Csak játékvezetőnek")
    @app_commands.autocomplete(csoport=csoport_autocomplete, haboru=haboru_autocomplete, orszag=country_autocomplete)
    async def kikuld(self, interaction: discord.Interaction, csoport: str, haboru: int, orszag: Optional[str] = None):
        from cogs.war import War, WarParticipant
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            c = await _cel_orszag(session, interaction, orszag)
            cs = await self._csoport(session, c, csoport) if c else None
            if not cs:
                return await interaction.followup.send("❌ Nincs ilyen hadseregcsoportod.", ephemeral=True)
            w = await session.get(War, haboru)
            resztvevo = await session.scalar(select(WarParticipant).where(
                WarParticipant.war_id == haboru, WarParticipant.country_id == c.id))
            if not w or w.status != "active" or not resztvevo:
                return await interaction.followup.send("❌ Csak olyan aktív háborúba küldhetsz csapatot, amelyben részt veszel.", ephemeral=True)
            if cs.war_id == haboru:
                return await interaction.followup.send(f"ℹ️ A(z) **{csoport}** már ezen a fronton van.", ephemeral=True)
            kor = await self._kor(session)
            perc = await hcs.masik_front_varakozas(session, cs, haboru)
            if perc and not _gm(interaction):
                ido = f"{perc // 60} óra {perc % 60} perc" if perc >= 60 else f"{perc} perc"
                return await interaction.followup.send(
                    f"⏳ A(z) **{csoport}** nemrég ment ki egy másik frontra. Ide még **{ido}** múlva küldheted. "
                    "Addig küldhetsz másik csoportot.", ephemeral=True)
            _, eg, kesz = await hcs.igazit(session, c.id)
            if not eg.get(cs.id):
                return await interaction.followup.send("❌ A csoport üres. Előbb ossz be alakulatokat (`/hadseregcsoport beoszt`).", ephemeral=True)
            cs.war_id = haboru
            cs.kikuldve_kor, cs.kikuldve_ido, cs.kikuldve_haboru = kor, datetime.datetime.utcnow(), haboru
            ossz = sum(e.darab for e in eg[cs.id])
        await interaction.followup.send(
            f"🚂 A(z) **{csoport}** ({ossz} alakulat) kiérkezett a(z) **{w.name}** frontjára. Innen indíthatsz támadást (`/war attack`).",
            ephemeral=False)

    @app_commands.command(name="hazahiv", description="Hadseregcsoport hazahívása a frontról")
    @app_commands.autocomplete(csoport=csoport_autocomplete, orszag=country_autocomplete)
    async def hazahiv(self, interaction: discord.Interaction, csoport: str, orszag: Optional[str] = None):
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            c = await _cel_orszag(session, interaction, orszag)
            cs = await self._csoport(session, c, csoport) if c else None
            if not cs:
                return await interaction.followup.send("❌ Nincs ilyen hadseregcsoportod.", ephemeral=True)
            if cs.war_id is None:
                return await interaction.followup.send(f"ℹ️ A(z) **{csoport}** már otthon van.", ephemeral=True)
            cs.war_id = None
        await interaction.followup.send(f"🏠 A(z) **{csoport}** hazatért, mostantól az otthoni védelmet erősíti.", ephemeral=True)

    # ------------------------------------------------------------------ áttekintés
    @app_commands.command(name="lista", description="Hadseregcsoportjaid, összetételük és hogy melyik fronton állnak")
    @app_commands.autocomplete(orszag=country_autocomplete)
    async def lista(self, interaction: discord.Interaction, orszag: Optional[str] = None):
        from cogs.war import War
        from cogs.military import calculate_military_summary
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            c = await _cel_orszag(session, interaction, orszag)
            if not c:
                return await interaction.followup.send("❌ Nincs országod, vagy más országát csak a játékvezető nézheti meg.", ephemeral=True)
            cs, eg, kesz = await hcs.igazit(session, c.id)
            emb = discord.Embed(title=f"🎖️ {c.name} hadseregcsoportjai", color=discord.Color.dark_green())
            if not cs:
                emb.description = ("Még nincs hadseregcsoportod, ezért a teljes haderőd harcol minden háborúban.\n"
                                   "Hozz létre egyet: `/hadseregcsoport letrehoz`.")
                return await interaction.followup.send(embed=emb, ephemeral=True)
            haboruk = {w.id: w.name for w in (await session.scalars(select(War).where(War.status.in_(("active", "conference"))))).all()}
            for x in cs:
                sorok = eg.get(x.id, [])
                kiv = {e.kulcs: e.darab for e in sorok}
                ero = (await calculate_military_summary(session, c, kiv))["effective_power"] if kiv else 0
                hely = f"⚔️ Front: {haboruk.get(x.war_id, '?')}" if x.war_id else "🏠 Otthon"
                tartalom = "\n".join(f"{e.darab}× {kesz.get(e.kulcs, {}).get('nev', e.kulcs)}" for e in sorok) or "*üres*"
                emb.add_field(name=f"{x.nev} · harcérték {format_number(ero)}",
                              value=f"{hely}\n{tartalom}"[:1024], inline=False)
            foglalt = hcs.beosztva(eg)
            szabad = [f"{v['aktiv'] - foglalt.get(k, 0)}× {v['nev']}" for k, v in kesz.items() if v["aktiv"] - foglalt.get(k, 0) > 0]
            emb.add_field(name="Be nem osztott aktív alakulatok (otthon)", value=("\n".join(szabad) or "nincs")[:1024], inline=False)
            emb.set_footer(text=f"Kiküldeni és hazahívni bármikor lehet. Két különböző front között {hcs.MASIK_FRONT_ORA} óra kell.")
        await interaction.followup.send(embed=emb, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(HadseregcsoportCog(bot))

"""Népszövetség: parancsok és szavazógombok. A szabályok a simulation/nepszovetseg.py-ban vannak."""
import logging
from typing import List, Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks
from sqlalchemy import select

from cogs.country import country_autocomplete
from database.engine import get_session
from database.models import BekesMegszallas, Country, GameState, NszKolcson, NszUgy, RoundLog, State
from simulation import nepszovetseg as N
from utils.audit import send_audit_log
from utils.formatters import format_currency
from utils.permissions import gm_only

logger = logging.getLogger(__name__)

SZAVAZAT = {"i": "✅ Igen", "n": "❌ Nem", "t": "⚪ Tartózkodom"}
NINCS = "❌ A Népszövetség még nem alakult meg. A GM hozza létre: `/nepszovetseg gm_letrehoz`."


async def _kor(session) -> int:
    gs = await session.scalar(select(GameState).limit(1))
    return gs.current_round if gs else 0


async def _orszag(session, tag: str) -> Optional[Country]:
    return await session.scalar(select(Country).where(Country.tag == (tag or "").strip().upper()))


async def rang_szinkron(guild: Optional[discord.Guild], tagok: List[int], nem_tagok: List[int]) -> int:
    """Kiosztja vagy elveszi a rangot. Azt adja vissza, hány embernél nem sikerült."""
    rang = guild.get_role(N.RANG_ID) if guild else None
    if not rang:
        return len(tagok)
    hiba = 0
    for uid, kell in [(u, True) for u in tagok] + [(u, False) for u in nem_tagok]:
        try:
            ember = guild.get_member(uid) or await guild.fetch_member(uid)
            if kell and rang not in ember.roles:
                await ember.add_roles(rang, reason="Népszövetségi tagság")
            elif not kell and rang in ember.roles:
                await ember.remove_roles(rang, reason="Megszűnt népszövetségi tagság")
        except discord.HTTPException:
            hiba += kell
    return hiba


class SzavazoGomb(discord.ui.DynamicItem[discord.ui.Button], template=r"nsz:(?P<id>\d+):(?P<v>[int])"):
    """Az ügy és a szavazat az azonosítóban van, ezért a gomb a bot újraindítása után is működik."""

    def __init__(self, ugy_id: int, v: str):
        stilus = {"i": discord.ButtonStyle.success, "n": discord.ButtonStyle.danger}.get(v, discord.ButtonStyle.secondary)
        super().__init__(discord.ui.Button(label=SZAVAZAT[v], style=stilus, custom_id=f"nsz:{ugy_id}:{v}"))
        self.ugy_id, self.v = ugy_id, v

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]), match["v"])

    async def callback(self, interaction: discord.Interaction):
        async with get_session() as session:
            ugy = await session.get(NszUgy, self.ugy_id)
            if not ugy or ugy.statusz != "szavazas":
                return await interaction.response.send_message("Ez a szavazás már lezárult.", ephemeral=True)
            jog = {c.id: c for c in await N.jogosultak(session, ugy)}
            en = next((c for c in jog.values() if c.discord_user_id == interaction.user.id), None)
            if not en:
                return await interaction.response.send_message(
                    f"❌ Ebben az ügyben nem szavazhatsz. A {N.TESTULET[ugy.testulet]} játékos vezette tagjai szavaznak, "
                    "a vitában érintett felek nem.", ephemeral=True)
            ugy.szavazatok = {**(ugy.szavazatok or {}), str(en.id): self.v}
            szoveg = None
            if all(str(i) in ugy.szavazatok for i in jog):
                szoveg = await N.lezar(session, ugy, *N.eredmeny(ugy, set(jog)), await _kor(session))
            embed = await ugy_embed(session, ugy)
            await session.commit()
            tipus, cel_id, fut = ugy.tipus, ugy.cel_id, ugy.statusz == "szavazas"
            statusz = ugy.statusz
        await interaction.response.edit_message(embed=embed, view=_gombok(self.ugy_id) if fut else None)
        if szoveg:
            await interaction.followup.send(f"🕊️ {szoveg}")
            await dekretum(interaction.client, self.ugy_id, statusz, szoveg)
            await send_audit_log(interaction.client, "🕊️ Népszövetség", szoveg, discord.Color.blue())
            await _tagsag_rang(interaction.guild, tipus, cel_id)


async def dekretum(bot, ugy_id: int, statusz: str, szoveg: str) -> None:
    """Az elfogadott határozat és a mulasztás miatti szankció a dekrétumok csatornájába is kikerül."""
    if statusz not in ("elfogadva", "felszolitva", "nem_teljesult"):
        return
    csatorna = bot.get_channel(N.DEKRETUM_ID)
    if not csatorna:
        return logger.warning("A dekrétumok csatornája nem érhető el (%s)", N.DEKRETUM_ID)
    try:
        await csatorna.send(embed=discord.Embed(title=f"📜 Népszövetségi határozat #{ugy_id}", description=szoveg[:4000],
                                                color=discord.Color.gold()))
    except discord.HTTPException:
        logger.warning("A dekrétum nem ment ki (#%s)", ugy_id)


def _gombok(ugy_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for v in SZAVAZAT:
        view.add_item(SzavazoGomb(ugy_id, v))
    return view


async def _tagsag_rang(guild, tipus: str, cel_id: Optional[int]) -> None:
    if tipus not in ("felvetel", "kizaras") or not cel_id:
        return
    async with get_session() as session:
        c = await session.get(Country, cel_id)
        tag = cel_id in await N.tagsagok(session)
    if c and c.discord_user_id:
        await rang_szinkron(guild, [c.discord_user_id] if tag else [], [] if tag else [c.discord_user_id])


async def ugy_embed(session, ugy: NszUgy) -> discord.Embed:
    nev, _ = N.TIPUSOK[ugy.tipus]
    szin = {"szavazas": discord.Color.blue(), "elutasitva": discord.Color.dark_grey(), "nem_teljesult": discord.Color.red(),
            "felszolitva": discord.Color.orange()}.get(ugy.statusz, discord.Color.green())
    e = discord.Embed(title=f"🕊️ Népszövetség #{ugy.id}: {nev}", description=f"**{ugy.cim}**\n{ugy.indoklas or ''}"[:3500], color=szin)
    if ugy.eloterjeszto_id:
        e.add_field(name="Előterjesztő", value=(await session.get(Country, ugy.eloterjeszto_id)).name)
    e.add_field(name="Dönt", value=f"{N.TESTULET[ugy.testulet]} "
                + ("(egyhangúan)" if ugy.testulet == "tanacs" else "(kétharmaddal)" if ugy.tipus == "felvetel" else "(többséggel)"))
    allapot = N.STATUSZ[ugy.statusz]
    if ugy.statusz == "felszolitva":
        allapot += f" ({ugy.hatarido_kor}. kör zárásáig)"
    e.add_field(name="Állapot", value=allapot)
    sz = ugy.szavazatok or {}
    if ugy.statusz == "szavazas":
        jog = await N.jogosultak(session, ugy)
        sorok = [f"{SZAVAZAT[sz[str(c.id)]].split()[0] if str(c.id) in sz else '…'} {c.name}" for c in jog]
        e.add_field(name=f"Szavazók ({len(jog)})", value="\n".join(sorok)[:1000], inline=False)
        e.set_footer(text=f"Lezárul, ha mindenki szavazott, vagy körzáráskor, ha már {N.SZAVAZASI_IDO} órája nyitva van. "
                          "Kvórum: a szavazók fele.")
    elif sz:
        nevek = {str(c.id): c.name for c in (await session.scalars(select(Country).where(Country.id.in_([int(i) for i in sz])))).all()}
        e.add_field(name="Szavazatok", value="\n".join(f"{SZAVAZAT[v].split()[0]} {nevek.get(i, '?')}" for i, v in sz.items())[:1000], inline=False)
    return e


async def _kozgyules_csatorna(interaction: discord.Interaction):
    """A Közgyűlés csatornája. None, ha nincs meg vagy a bot nem írhat bele: akkor az ügy a parancs helyén jelenik meg."""
    if interaction.channel_id == N.CSATORNA_ID or not interaction.guild:
        return None
    csatorna = interaction.guild.get_channel(N.CSATORNA_ID)
    jog = csatorna.permissions_for(interaction.guild.me) if csatorna else None
    if jog and jog.view_channel and jog.send_messages and jog.embed_links:
        return csatorna
    logger.warning("A Közgyűlés csatornája nem érhető el (%s)", N.CSATORNA_ID)
    return None


async def kihirdet_ugyet(interaction: discord.Interaction, ugy_id: int) -> None:
    """Kiteszi az ügyet a Közgyűlés csatornájába, és megemlíti azokat, akiknek szavazniuk kell."""
    async with get_session() as session:
        ugy = await session.get(NszUgy, ugy_id)
        embed = await ugy_embed(session, ugy)
        emlites = " ".join(f"<@{c.discord_user_id}>" for c in await N.jogosultak(session, ugy))[:1500]
        fut, testulet = ugy.statusz == "szavazas", ugy.testulet
    if not fut:
        szoveg = f"Nincs szavazásra jogosult játékos, ezért a GM dönt: `/nepszovetseg gm_dontes ugy:{ugy_id}`."
    elif testulet == "kozgyules":
        szoveg = f"<@&{N.RANG_ID}> szavazás a Közgyűlésben."
    else:
        szoveg = f"{emlites} szavazás a Tanácsban."
    parok = dict(content=szoveg, embed=embed, allowed_mentions=discord.AllowedMentions(users=True, roles=True))
    if fut:
        parok["view"] = _gombok(ugy_id)
    csatorna = await _kozgyules_csatorna(interaction)
    if csatorna:
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=True)
        uzenet = await csatorna.send(**parok)
        await interaction.followup.send(f"🕊️ Az ügy a Népszövetség elé került: {uzenet.jump_url}")
    elif interaction.response.is_done():
        uzenet = await interaction.followup.send(**parok, wait=True)
    else:
        await interaction.response.send_message(**parok)
        uzenet = await interaction.original_response()
    async with get_session() as session:
        ugy = await session.get(NszUgy, ugy_id)
        ugy.csatorna_id, ugy.uzenet_id = csatorna.id if csatorna else interaction.channel_id, getattr(uzenet, "id", None)
        await session.commit()


async def _regio_ac(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    async with get_session() as session:
        q = (select(State.id, State.name, Country.tag).join(Country, Country.id == State.country_id)
             .where(State.name.ilike(f"%{current}%")).order_by(State.name).limit(25))
        return [app_commands.Choice(name=f"{n} ({t})"[:100], value=str(i)) for i, n, t in (await session.execute(q)).all()]


async def _ugy_ac(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[int]]:
    async with get_session() as session:
        return [app_commands.Choice(name=f"#{u.id} {u.cim} ({N.STATUSZ[u.statusz]})"[:100], value=u.id)
                for u in await N.nyitott_ugyek(session) if current.lower() in f"#{u.id} {u.cim}".lower()][:25]


async def _tag_ac(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    async with get_session() as session:
        idk = list(await N.tagsagok(session))
        orszagok = (await session.scalars(select(Country).where(Country.id.in_(idk)).order_by(Country.name))).all()
    return [app_commands.Choice(name=f"{c.name} ({c.tag})", value=c.tag) for c in orszagok
            if current.lower() in f"{c.name} {c.tag}".lower()][:25]


class NepszovetsegCog(commands.GroupCog, group_name="nepszovetseg", description="Népszövetség: Tanács, Közgyűlés, panaszok, szankciók"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(SzavazoGomb)
        self.hirek.start()

    async def cog_unload(self) -> None:
        self.hirek.cancel()

    @tasks.loop(minutes=3)
    async def hirek(self):
        """A körzáráskor lezárult ügyek híre oda megy, ahol a szavazás volt."""
        async with get_session() as session:
            ugyek = (await session.scalars(select(NszUgy).where(NszUgy.ertesites.isnot(None)))).all()
            kuldendo = [(u.csatorna_id, u.uzenet_id, u.ertesites, u.tipus, u.cel_id, await ugy_embed(session, u), u.id, u.statusz) for u in ugyek]
            for u in ugyek:
                u.ertesites = None
            if ugyek:
                await session.commit()
        for csat, uz, szoveg, tipus, cel_id, embed, uid, statusz in kuldendo:
            await dekretum(self.bot, uid, statusz, szoveg)
            csatorna = self.bot.get_channel(csat) if csat else None
            if not csatorna:
                continue
            try:
                if uz:
                    await csatorna.get_partial_message(uz).edit(embed=embed, view=None)
            except discord.HTTPException:
                pass
            try:
                await csatorna.send(f"🕊️ {szoveg}")
            except discord.HTTPException:
                logger.warning("A népszövetségi hír nem ment ki (%s)", csat)
            await _tagsag_rang(getattr(csatorna, "guild", None), tipus, cel_id)

    @hirek.before_loop
    async def _var(self):
        await self.bot.wait_until_ready()

    @hirek.error
    async def _hiba(self, hiba: BaseException):
        logger.error("Népszövetségi hírek: %s", hiba, exc_info=hiba)

    # ------------------------------------------------------------ segédek
    async def _en(self, interaction, session, tag_kell: bool = True):
        """(ország, hibaüzenet)"""
        if not await N.szervezet(session):
            return None, NINCS
        en = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
        if not en:
            return None, "❌ Nincs hozzád rendelt ország."
        if tag_kell and en.id not in await N.tagsagok(session):
            return None, "❌ Az országod nem tagja a Népszövetségnek. Kérheted a felvételt: `/nepszovetseg felvetel`."
        return en, None

    async def _van_ilyen(self, session, tipus: str, eloterjeszto: Country, cel: Optional[Country]) -> bool:
        return bool(await session.scalar(select(NszUgy.id).where(
            NszUgy.tipus == tipus, NszUgy.eloterjeszto_id == eloterjeszto.id, NszUgy.cel_id == (cel.id if cel else None),
            NszUgy.statusz.in_(("szavazas", "gm", "felszolitva", "nem_teljesult", "gm_var"))).limit(1)))

    @staticmethod
    async def _nem(interaction, szoveg: str):
        await interaction.response.send_message(szoveg, ephemeral=True)

    # ------------------------------------------------------------ nézetek
    @app_commands.command(name="info", description="A Népszövetség tagjai, a Tanács, a szankciók és a kölcsönök")
    async def info(self, interaction: discord.Interaction):
        async with get_session() as session:
            org = await N.szervezet(session)
            if not org:
                return await self._nem(interaction, NINCS)
            tagok = await N.tagsagok(session)
            orsz = {c.id: c for c in (await session.scalars(select(Country))).all()}
            nev = lambda i: orsz[i].name + (" 👤" if orsz[i].discord_user_id else "")
            e = discord.Embed(title="🕊️ Népszövetség", description=org.description, color=discord.Color.blue())
            e.add_field(name="Tanács, állandó tagok", value="\n".join(nev(i) for i, m in tagok.items() if m.role == "allando") or "nincs")
            e.add_field(name="Tanács, választott tagok", value="\n".join(nev(i) for i, m in tagok.items() if m.role == "valasztott") or "nincs")
            e.add_field(name=f"Tagállamok ({len(tagok)})", value=", ".join(sorted(nev(i) for i in tagok))[:1020] or "nincs", inline=False)
            sz = await N.szankciok(session)
            e.add_field(name="Szankciók", value="\n".join(f"{orsz[i].name}: {N.SZINTEK[s.szint]} ({s.kezdet_kor}. kör óta)"
                                                         for i, s in sz.items())[:1020] or "nincs", inline=False)
            kolcs = (await session.scalars(select(NszKolcson).where(NszKolcson.hatralek > 0))).all()
            if kolcs:
                e.add_field(name="Kölcsönök", value="\n".join(
                    f"{orsz[k.country_id].name}: {format_currency(k.hatralek, orsz[k.country_id].currency_symbol)} van hátra" for k in kolcs)[:1020], inline=False)
            mand = [c for c in orsz.values() if c.tag in N.MANDATUMOK and c.overlord_id in orsz and c.status != "dissolved"]
            if mand:
                e.add_field(name="Mandátumok", value=", ".join(f"{c.name} ({orsz[c.overlord_id].tag})" for c in mand)[:1020], inline=False)
            e.set_footer(text=f"👤: játékos vezeti, szavazhat. Tagdíj: a GDP {float(org.dues_rate or 0) * 100:.2f}%-a körönként.")
        await interaction.response.send_message(embed=e)

    @app_commands.command(name="ugyek", description="A Népszövetség folyó ügyei")
    async def ugyek(self, interaction: discord.Interaction):
        async with get_session() as session:
            if not await N.szervezet(session):
                return await self._nem(interaction, NINCS)
            sorok = [f"**#{u.id}** {u.cim}\n└ {N.TESTULET[u.testulet]}, {N.STATUSZ[u.statusz]}"
                     + (f" ({u.hatarido_kor}. kör zárásáig)" if u.statusz == "felszolitva" else "") for u in await N.nyitott_ugyek(session)]
        await interaction.response.send_message(embed=discord.Embed(
            title="🕊️ Folyó ügyek", description="\n".join(sorok)[:4000] or "Most nincs nyitott ügy.", color=discord.Color.blue()))

    # ------------------------------------------------------------ ügyek
    @app_commands.command(name="panasz", description="Panasz egy ország ellen a Tanácsnál: felszólítás, majd szankció")
    @app_commands.describe(orszag="Aki ellen a panasz szól", koveteles="Mit tegyen? pl. Vonuljon ki a Ruhr-vidékről",
                           indoklas="Miért", regio="Ha megszállásról van szó: melyik régió")
    @app_commands.autocomplete(orszag=country_autocomplete, regio=_regio_ac)
    async def panasz(self, interaction: discord.Interaction, orszag: str, koveteles: app_commands.Range[str, 5, 150],
                     indoklas: app_commands.Range[str, 0, 1000] = "", regio: Optional[str] = None):
        async with get_session() as session:
            en, hiba = await self._en(interaction, session, tag_kell=False)  # nem tag is fordulhat a Tanácshoz
            cel = await _orszag(session, orszag)
            if hiba or not cel or cel.id == en.id:
                return await self._nem(interaction, hiba or "❌ Érvénytelen célország.")
            if await self._van_ilyen(session, "panasz", en, cel):
                return await self._nem(interaction, "❌ Már van folyó panaszod ez ellen az ország ellen.")
            m = None
            if regio:
                m = (await session.scalars(select(BekesMegszallas).where(
                    BekesMegszallas.state_id == (int(regio) if regio.isdigit() else -1), BekesMegszallas.occupier_id == cel.id,
                    BekesMegszallas.vege_kor.is_(None)))).first()
                if not m:
                    return await self._nem(interaction, f"❌ {cel.name} ezt a régiót most nem tartja (béke idején) megszállva. Hagyd üresen a régiót.")
            ugy = await N.ugy_nyit(session, "panasz", await _kor(session), f"{en.name} panasza, {cel.name}: {koveteles}", en, cel,
                                   [en.id, cel.id, m.owner_id if m else None], indoklas=indoklas, megszallas_id=m.id if m else None)
            uid = ugy.id
            await session.commit()
        await kihirdet_ugyet(interaction, uid)

    @app_commands.command(name="szankcio", description="Szankció kivetése, szigorítása vagy feloldása (a Tanács dönt)")
    @app_commands.describe(orszag="Kit érint", fokozat="Milyen szankció legyen érvényben", indoklas="Miért")
    @app_commands.choices(fokozat=[
        app_commands.Choice(name="Feloldás", value=0),
        app_commands.Choice(name="1. Elítélés: évi −1% stabilitás", value=1),
        app_commands.Choice(name="2. Embargó: nincs kereskedelem a tagokkal, −1% növekedés, −2% stabilitás", value=2),
        app_commands.Choice(name="3. Blokád: semmilyen kereskedelem, −2,5% növekedés, −3% stabilitás", value=3)])
    @app_commands.autocomplete(orszag=country_autocomplete)
    async def szankcio(self, interaction: discord.Interaction, orszag: str, fokozat: app_commands.Choice[int],
                       indoklas: app_commands.Range[str, 0, 1000] = ""):
        async with get_session() as session:
            en, hiba = await self._en(interaction, session)
            cel = await _orszag(session, orszag)
            if hiba or not cel or cel.id == en.id:
                return await self._nem(interaction, hiba or "❌ Érvénytelen célország.")
            sz = (await N.szankciok(session)).get(cel.id)
            if fokozat.value == (sz.szint if sz else 0):
                return await self._nem(interaction, f"❌ {cel.name} esetében most is ez van érvényben.")
            if await self._van_ilyen(session, "szankcio", en, cel):
                return await self._nem(interaction, "❌ Már van folyó javaslatod erről az országról.")
            kizart = [cel.id]
            if sz and sz.ugy_id:   # akinek a panaszából a szankció lett, az is érintett fél
                kizart += list((await session.get(NszUgy, sz.ugy_id)).kizartak or [])
            ugy = await N.ugy_nyit(session, "szankcio", await _kor(session), f"{cel.name}: {N.SZINTEK[fokozat.value]}", en, cel,
                                   kizart, ertek=fokozat.value, indoklas=indoklas)
            uid = ugy.id
            await session.commit()
        await kihirdet_ugyet(interaction, uid)

    @app_commands.command(name="kolcson", description="Népszövetségi kölcsön kérése (a Közgyűlés dönt); csak üres kincstárnál")
    @app_commands.describe(osszeg_millio="Mennyit kérsz, millióban (legfeljebb a GDP 10%-a)", indoklas="Mire kell")
    async def kolcson(self, interaction: discord.Interaction, osszeg_millio: app_commands.Range[float, 1, 1000000],
                      indoklas: app_commands.Range[str, 0, 1000] = ""):
        osszeg = osszeg_millio * 1_000_000
        async with get_session() as session:
            en, hiba = await self._en(interaction, session)
            if hiba:
                return await self._nem(interaction, hiba)
            gdp = float(en.gdp or 0.0)
            if await N.kolcson(session, en.id) or await self._van_ilyen(session, "kolcson", en, en):
                return await self._nem(interaction, "❌ Már van népszövetségi kölcsönöd vagy folyó kérelmed.")
            if float(en.treasury or 0.0) > gdp * N.KOLCSON_KINCSTAR:
                return await self._nem(interaction, f"❌ Kölcsön csak akkor jár, ha a kincstár a GDP {N.KOLCSON_KINCSTAR * 100:.0f}%-a alatt van. "
                                       f"Nálad most {format_currency(en.treasury, en.currency_symbol)}.")
            if osszeg > gdp * N.KOLCSON_MAX:
                return await self._nem(interaction, f"❌ Legfeljebb {format_currency(gdp * N.KOLCSON_MAX, en.currency_symbol)} kérhető.")
            ugy = await N.ugy_nyit(
                session, "kolcson", await _kor(session), f"{en.name} kölcsönt kér: {format_currency(osszeg, en.currency_symbol)}", en, en,
                [en.id], ertek=osszeg, indoklas=(f"{indoklas}\n" if indoklas else "") + f"*{N.KOLCSON_EVEK} évre, évi {N.KOLCSON_KAMAT * 100:.0f}% kamat. "
                f"Az ellenőr legfeljebb a GDP {N.KOLCSON_HADUGY * 100:.0f}%-át engedi hadügyre, és a törlesztésig nincs hadüzenet.*")
            uid = ugy.id
            await session.commit()
        await kihirdet_ugyet(interaction, uid)

    @app_commands.command(name="felvetel", description="Felvételi kérelem: a Közgyűlés kétharmaddal dönt")
    @app_commands.describe(orszag="Tag más országot is javasolhat (üresen: a sajátod)", indoklas="Miért")
    @app_commands.autocomplete(orszag=country_autocomplete)
    async def felvetel(self, interaction: discord.Interaction, orszag: Optional[str] = None,
                       indoklas: app_commands.Range[str, 0, 1000] = ""):
        async with get_session() as session:
            en, hiba = await self._en(interaction, session, tag_kell=False)
            if hiba:
                return await self._nem(interaction, hiba)
            tagok = await N.tagsagok(session)
            cel = await _orszag(session, orszag) if orszag else en
            if not cel or cel.id in tagok:
                return await self._nem(interaction, "❌ Nincs ilyen ország, vagy már tag.")
            if cel.id != en.id and en.id not in tagok:
                return await self._nem(interaction, "❌ Más ország felvételét csak tag javasolhatja.")
            if await self._van_ilyen(session, "felvetel", en, cel):
                return await self._nem(interaction, "❌ Erről már folyik a szavazás.")
            uid = (await N.ugy_nyit(session, "felvetel", await _kor(session), f"{cel.name} felvétele", en, cel, [cel.id], indoklas=indoklas)).id
            await session.commit()
        await kihirdet_ugyet(interaction, uid)

    @app_commands.command(name="kizaras", description="Tagállam kizárása (a Tanács dönt)")
    @app_commands.autocomplete(orszag=_tag_ac)
    async def kizaras(self, interaction: discord.Interaction, orszag: str, indoklas: app_commands.Range[str, 0, 1000] = ""):
        async with get_session() as session:
            en, hiba = await self._en(interaction, session)
            cel = await _orszag(session, orszag)
            if hiba or not cel or cel.id == en.id or cel.id not in await N.tagsagok(session):
                return await self._nem(interaction, hiba or "❌ Válassz egy másik tagállamot.")
            if await self._van_ilyen(session, "kizaras", en, cel):
                return await self._nem(interaction, "❌ Erről már folyik a szavazás.")
            uid = (await N.ugy_nyit(session, "kizaras", await _kor(session), f"{cel.name} kizárása", en, cel, [cel.id], indoklas=indoklas)).id
            await session.commit()
        await kihirdet_ugyet(interaction, uid)

    @app_commands.command(name="tanacstag", description="Választott tanácstag jelölése (a Közgyűlés dönt)")
    @app_commands.describe(orszag="Az új tanácstag", helyett="Ha mind a 4 hely foglalt: kit váltson le")
    @app_commands.autocomplete(orszag=_tag_ac, helyett=_tag_ac)
    async def tanacstag(self, interaction: discord.Interaction, orszag: str, helyett: Optional[str] = None):
        async with get_session() as session:
            en, hiba = await self._en(interaction, session)
            cel = await _orszag(session, orszag)
            tagok = await N.tagsagok(session)
            if hiba or not cel or cel.id not in tagok or tagok[cel.id].role in ("allando", "valasztott"):
                return await self._nem(interaction, hiba or "❌ Olyan tagállamot válassz, amelyik még nem ül a Tanácsban.")
            regi = await _orszag(session, helyett) if helyett else None
            if helyett and (not regi or regi.id not in tagok or tagok[regi.id].role != "valasztott"):
                return await self._nem(interaction, "❌ Leváltani csak választott tanácstagot lehet.")
            if not regi and sum(m.role == "valasztott" for m in tagok.values()) >= N.VALASZTOTT_HELYEK:
                return await self._nem(interaction, "❌ Mind a 4 választott hely foglalt. A `helyett` mezőben add meg, kit váltson.")
            if await self._van_ilyen(session, "tanacstag", en, cel):
                return await self._nem(interaction, "❌ Erről már folyik a szavazás.")
            uid = (await N.ugy_nyit(session, "tanacstag", await _kor(session), f"{cel.name} a Tanácsba" + (f", {regi.name} helyett" if regi else ""),
                                    en, cel, [], ertek=regi.id if regi else None)).id
            await session.commit()
        await kihirdet_ugyet(interaction, uid)

    @app_commands.command(name="nepszavazas", description="Népszavazás kérése egy régióban arról, hogy hozzád tartozzon-e (a Tanács dönt)")
    @app_commands.describe(regio="A vitás régió", indoklas="Miért tartana hozzád")
    @app_commands.autocomplete(regio=_regio_ac)
    async def nepszavazas(self, interaction: discord.Interaction, regio: str, indoklas: app_commands.Range[str, 0, 1000] = ""):
        async with get_session() as session:
            en, hiba = await self._en(interaction, session)
            st = await session.get(State, int(regio)) if regio.isdigit() else None
            if hiba or not st or not st.country_id or st.country_id == en.id:
                return await self._nem(interaction, hiba or "❌ Válassz a listából egy olyan régiót, ami nem a tiéd.")
            cel = await session.get(Country, st.country_id)
            if await self._van_ilyen(session, "nepszavazas", en, cel):
                return await self._nem(interaction, f"❌ Már van folyó népszavazási kérelmed {cel.name} területéről.")
            uid = (await N.ugy_nyit(session, "nepszavazas", await _kor(session), f"Népszavazás: {st.name} ({cel.name}) {en.name} része legyen-e",
                                    en, cel, [en.id, cel.id], state_id=st.id, indoklas=indoklas)).id
            await session.commit()
        await kihirdet_ugyet(interaction, uid)

    @app_commands.command(name="mandatum", description="Hozzájárulás kérése egy mandátumterületed bekebelezéséhez (a Tanács dönt)")
    @app_commands.autocomplete(orszag=country_autocomplete)
    async def mandatum(self, interaction: discord.Interaction, orszag: str, indoklas: app_commands.Range[str, 0, 1000] = ""):
        async with get_session() as session:
            en, hiba = await self._en(interaction, session)
            cel = await _orszag(session, orszag)
            if hiba or not cel or cel.tag not in N.MANDATUMOK or cel.overlord_id != en.id:
                return await self._nem(interaction, hiba or "❌ Ez nem a te mandátumterületed.")
            if await self._van_ilyen(session, "mandatum", en, cel) or not await N.mandatum_tiltja(session, cel, en):
                return await self._nem(interaction, "❌ Erről már folyik a szavazás, vagy a hozzájárulás már megvan.")
            uid = (await N.ugy_nyit(session, "mandatum", await _kor(session), f"{en.name} bekebelezné: {cel.name}", en, cel, [en.id, cel.id],
                                    indoklas=indoklas)).id
            await session.commit()
        await kihirdet_ugyet(interaction, uid)

    @app_commands.command(name="hatarozat", description="Egyéb határozat a Közgyűlés elé (játékbeli hatása nincs)")
    async def hatarozat(self, interaction: discord.Interaction, cim: app_commands.Range[str, 5, 150], szoveg: app_commands.Range[str, 0, 1500] = ""):
        async with get_session() as session:
            en, hiba = await self._en(interaction, session)
            if hiba:
                return await self._nem(interaction, hiba)
            uid = (await N.ugy_nyit(session, "egyeb", await _kor(session), cim, en, None, [], indoklas=szoveg)).id
            await session.commit()
        await kihirdet_ugyet(interaction, uid)

    @app_commands.command(name="teljesult", description="A panasztevő (vagy a GM) jelzi, hogy a másik fél teljesítette a felszólítást")
    @app_commands.autocomplete(ugy=_ugy_ac)
    async def teljesult(self, interaction: discord.Interaction, ugy: int):
        from utils.permissions import is_admin, is_gm
        async with get_session() as session:
            u = await session.get(NszUgy, ugy)
            en = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
            if not u or u.statusz not in ("felszolitva", "nem_teljesult"):
                return await self._nem(interaction, "❌ Ebben az ügyben nincs élő felszólítás.")
            if not (is_gm(interaction) or is_admin(interaction) or (en and en.id == u.eloterjeszto_id)):
                return await self._nem(interaction, "❌ Ezt csak a panasztevő vagy a GM jelezheti.")
            szoveg = await N.ugy_teljesult(session, u, await _kor(session))
            await session.commit()
        await interaction.response.send_message(szoveg)

    @app_commands.command(name="kilep", description="Kilépés a Népszövetségből (−3% stabilitás)")
    async def kilep(self, interaction: discord.Interaction):
        async with get_session() as session:
            en, hiba = await self._en(interaction, session)
            if hiba:
                return await self._nem(interaction, hiba)
            await session.delete((await N.tagsagok(session))[en.id])
            en.stability = max(0.0, float(en.stability or 0.5) - N.KILEPES_STABILITAS)
            session.add(RoundLog(round_number=await _kor(session), country_id=en.id, event_type="LEAGUE",
                                 description=f"{en.name} kilépett a Népszövetségből."))
            nev = en.name
            await session.commit()
        await interaction.response.send_message(f"🕊️ **{nev}** kilépett a Népszövetségből. Az érvényes szankciók és kölcsönök megmaradnak.")
        await rang_szinkron(interaction.guild, [], [interaction.user.id])

    # ------------------------------------------------------------ játékvezető
    @app_commands.command(name="gm_letrehoz", description="[GM] A Népszövetség megalakítása a történelmi tagokkal")
    @gm_only()
    async def gm_letrehoz(self, interaction: discord.Interaction):
        from simulation.elections import game_year
        await interaction.response.defer()
        async with get_session() as session:
            _, ujak = await N.letrehoz(session, await game_year(session), await _kor(session))
            tagok = await N.tagsagok(session)
            uidk = [u for u in (await session.scalars(select(Country.discord_user_id).where(Country.id.in_(list(tagok))))).all() if u]
            await session.commit()
        hiba = await rang_szinkron(interaction.guild, uidk, [])
        await interaction.followup.send(
            f"🕊️ **Megalakult a Népszövetség**, {len(tagok)} taggal ({len(ujak)} most lépett be). Tagok és a Tanács: `/nepszovetseg info`."
            + (f"\n⚠️ {hiba} játékosnak nem tudtam rangot adni. A bot rangja legyen a Népszövetség rangja fölött, „Rangok kezelése” joggal, "
               "utána: `/nepszovetseg gm_rang`." if hiba else ""))

    @app_commands.command(name="gm_rang", description="[GM] A Népszövetség rangjának kiosztása a tagállamok játékosainak")
    @gm_only()
    async def gm_rang(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        async with get_session() as session:
            tagok = await N.tagsagok(session)
            jatekosok = [(c.id, c.discord_user_id) for c in (await session.scalars(select(Country).where(Country.discord_user_id.isnot(None)))).all()]
        be = [u for i, u in jatekosok if i in tagok]
        hiba = await rang_szinkron(interaction.guild, be, [u for i, u in jatekosok if i not in tagok and u not in be])
        await interaction.followup.send(f"✅ {len(be) - hiba} tagállam játékosánál rendben a rang." + (f" ⚠️ {hiba} embernél nem sikerült." if hiba else ""), ephemeral=True)

    @app_commands.command(name="gm_dontes", description="[GM] Folyó szavazás lezárása a GM döntésével")
    @app_commands.autocomplete(ugy=_ugy_ac)
    @gm_only()
    async def gm_dontes(self, interaction: discord.Interaction, ugy: int, elfogadva: bool):
        await interaction.response.defer()
        async with get_session() as session:
            u = await session.get(NszUgy, ugy)
            if not u or u.statusz not in ("szavazas", "gm"):
                return await interaction.followup.send("❌ Ebben az ügyben most nincs mit eldönteni.")
            szoveg = await N.lezar(session, u, elfogadva, "GM-döntés", await _kor(session))
            tipus, cel_id, statusz = u.tipus, u.cel_id, u.statusz
            await session.commit()
        await interaction.followup.send(f"🕊️ {szoveg}")
        await dekretum(self.bot, ugy, statusz, szoveg)
        await send_audit_log(self.bot, "🕊️ Népszövetség: GM-döntés", f"GM: {interaction.user.mention}\n{szoveg}", discord.Color.blue())
        await _tagsag_rang(interaction.guild, tipus, cel_id)

    @app_commands.command(name="gm_nepszavazas", description="[GM] A népszavazás eredményének végrehajtása")
    @app_commands.describe(ugy="A népszavazás ügye", eredmeny="Az igénylőre leadott szavazatok %-a (üresen: a kiszámolt eredmény)")
    @app_commands.autocomplete(ugy=_ugy_ac)
    @gm_only()
    async def gm_nepszavazas(self, interaction: discord.Interaction, ugy: int, eredmeny: app_commands.Range[float, 0, 100] | None = None):
        from cogs.war import transfer_state_ownership
        await interaction.response.defer()
        async with get_session() as session:
            u = await session.get(NszUgy, ugy)
            if not u or u.statusz != "gm_var":
                return await interaction.followup.send("❌ Ez nem végrehajtásra váró népszavazás.")
            st, uj = await session.get(State, u.state_id), await session.get(Country, u.eloterjeszto_id)
            regi = await session.get(Country, st.country_id)
            if regi.id != u.cel_id:
                u.statusz = "elutasitva"
                await session.commit()
                return await interaction.followup.send("❌ A régió közben gazdát cserélt, a népszavazás tárgytalan.")
            if eredmeny is not None:
                u.ertek = eredmeny
            u.statusz = "elfogadva"
            if u.ertek > 50:
                await transfer_state_ownership(session, st, uj, await _kor(session), "népszövetségi népszavazás")
                szoveg = f"🗳️ **{st.name}** népe {u.ertek:.1f}%-kal **{uj.name}** mellett döntött. A régió átkerült."
            else:
                szoveg = f"🗳️ **{st.name}** marad **{regi.name}** része: {uj.name} csak {u.ertek:.1f}%-ot kapott."
            await session.commit()
        await interaction.followup.send(szoveg)
        await dekretum(self.bot, ugy, "elfogadva", szoveg)
        await send_audit_log(self.bot, "🕊️ Népszavazás", f"GM: {interaction.user.mention}\n{szoveg}", discord.Color.blue())


async def setup(bot: commands.Bot):
    await bot.add_cog(NepszovetsegCog(bot))

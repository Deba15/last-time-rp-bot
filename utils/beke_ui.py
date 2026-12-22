"""A békekonferencia és a békeajánlat Discord-felülete. A gombok a bot újraindítása után is élnek."""
from __future__ import annotations

import asyncio
import datetime
import logging
from typing import List, Optional

import discord

from database.engine import get_session
from database.models import Country
from simulation import bekekonferencia as bk

logger = logging.getLogger(__name__)
ZAR = asyncio.Lock()          # egyszerre egy művelet, hogy ugyanazt a régiót ne kapja meg két ország
LAP = 25
AJANLAT_ORA = 48
FELTETEL = {
    "white_peace": "Fehér béke: minden elfoglalt régió visszakerül",
    "annex_occupied": "Mindenki megtartja, amit elfoglalt",
    "reparations_and_occupied": "Mindenki megtartja, amit elfoglalt, és a vesztes jóvátételt fizet (a GDP 30%-a, 8 kör alatt)",
    "surrender": "Megadás: békekonferencia nyílik, ahol a győztesek a háborús pontszámukból követelhetnek",
}


async def dm(bot, uid: Optional[int], szoveg: str, **kw) -> None:
    if not uid:
        return
    try:
        user = bot.get_user(uid) or await bot.fetch_user(uid)
        await user.send(szoveg, **kw)
    except (discord.HTTPException, AttributeError):
        pass


async def konferencia_embed(session, k: bk.Bekekonferencia) -> discord.Embed:
    from cogs.war import War
    war = await session.get(War, k.war_id)
    vesztes = await session.get(Country, k.vesztes_id)
    lista, tetelek, pontok, kesz = (k.olvas(x) for x in ("kovetelesek", "tetelek", "pontok", "kesz"))
    nyitott = k.status == "nyitott"
    e = discord.Embed(
        title=f"🕊️ Békekonferencia: {war.name}"[:256],
        description=(f"Vesztes: **{vesztes.name}** ({k.ok}). A győztesek felváltva követelnek, lépésenként legfeljebb "
                     f"{bk.LEPESENKENT} tételt.\n1 pont a vesztes ország értékének 1%-a. Amit senki nem kér, visszakerül az eredeti tulajdonosához."
                     if nyitott else f"Vesztes: **{vesztes.name}**. A konferencia {'lezárult' if k.status == 'lezart' else 'megszakadt'}."),
        color=discord.Color.gold())
    for cid in k.olvas("sorrend"):
        c = await session.get(Country, cid)
        jel = "👉 " if cid == k.soros else "✅ " if cid in kesz else ""
        ker = [f"{tetelek[x['k']]['nev']} ({x['ar']:g})" for x in lista if x["ki"] == cid]
        szoveg = ", ".join(ker) or "még nem kért semmit"
        e.add_field(name=f"{jel}{c.name}: {pontok[str(cid)]:g} pont maradt", value=szoveg if len(szoveg) <= 900 else szoveg[:900] + "…", inline=False)
    return e


def panel(kid: int) -> discord.ui.View:
    v = discord.ui.View(timeout=None)
    for m in ("k", "s"):
        v.add_item(KonferenciaGomb(kid, m))
    return v


async def kihirdet(interaction: discord.Interaction, kid: int, elozmeny: str = "") -> None:
    """Az AI-országok léptetése, majd a soron következő értesítése vagy a szerződés kihirdetése. Előtte commit kell."""
    from cogs.war import CapitulationFateView, WarParticipant
    from sqlalchemy import select
    async with get_session() as session:
        k = await session.get(bk.Bekekonferencia, kid)
        vege = await bk.ai_kor(session, k)
        eredmeny = await bk.vegrehajt(session, k) if vege else None
        e = await konferencia_embed(session, k)
        soros = await session.get(Country, k.soros) if k.soros else None
        uid, nev = (soros.discord_user_id, soros.name) if soros else (None, "")
        erintett = {c.discord_user_id for c in (await session.scalars(
            select(Country).join(WarParticipant, WarParticipant.country_id == Country.id)
            .where(WarParticipant.war_id == k.war_id))).all() if c.discord_user_id}
        elso = k.lepes == 1
        await session.commit()
    if eredmeny is None:
        szoveg = f"{elozmeny}\n🕊️ <@{uid}>, **{nev}** következik a békekonferencián.".strip()
        await interaction.followup.send(szoveg, embed=e, view=panel(kid))
        await dm(interaction.client, uid, "🕊️ Te következel a békekonferencián. Egy napod van, utána átugorhatnak.", embed=e, view=panel(kid))
        if elso:
            for u in erintett - {uid}:
                await dm(interaction.client, u, "🕊️ Békekonferencia nyílt a háborútok végén.", embed=e)
        return
    e.add_field(name="📜 A békeszerződés", value="\n".join(eredmeny["sorok"])[:1024], inline=False)
    fate = None
    if eredmeny["megszunt"] and eredmeny["uid"]:
        fate = CapitulationFateView(eredmeny["vesztes_id"], eredmeny["uj_ur"], eredmeny["uid"], 0.0)
    szoveg = f"{elozmeny}\n🕊️ Aláírták a békét, a **{eredmeny['war']}** véget ért.".strip()
    if fate:
        await interaction.followup.send(szoveg + f"\n<@{eredmeny['uid']}>, az országod elveszett. Döntsd el, hogyan tovább:", embed=e, view=fate)
    else:
        await interaction.followup.send(szoveg, embed=e)
    for u in erintett:
        await dm(interaction.client, u, "🕊️ Lezárult a békekonferencia.", embed=e)


async def kapitulacio_utan(interaction: discord.Interaction, kid: Optional[int]) -> None:
    """Csata után: ha az ország kapitulált, megnyitja a konferenciát. Hiba esetén a csata eredménye megmarad."""
    if kid is None:
        return
    try:
        async with ZAR:
            await kihirdet(interaction, kid, "🏳️ Az egyik fél elvesztette területe nagy részét és **kapitulált**.")
    except Exception:
        logger.exception("A békekonferencia kihirdetése nem sikerült (%s)", kid)
        await interaction.followup.send("⚠️ Békekonferencia nyílt, de a kiírása nem sikerült. Nyisd meg a `/war conference` paranccsal.")


class KonferenciaGomb(discord.ui.DynamicItem[discord.ui.Button], template=r"bekek:(?P<kid>\d+):(?P<m>[ks])"):
    def __init__(self, kid: int, m: str):
        super().__init__(discord.ui.Button(
            label="Követelések" if m == "k" else "Késlekedő átugrása", emoji="📜" if m == "k" else "⏭️",
            style=discord.ButtonStyle.primary if m == "k" else discord.ButtonStyle.secondary, custom_id=f"bekek:{kid}:{m}"))
        self.kid, self.m = kid, m

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["kid"]), match["m"])

    async def callback(self, interaction: discord.Interaction):
        from cogs.war import _has_gm_role
        if self.m == "k":
            return await kovetelesek_megnyitasa(interaction, self.kid)
        async with ZAR:
            async with get_session() as session:
                k = await session.get(bk.Bekekonferencia, self.kid)
                if not k or k.status != "nyitott":
                    return await interaction.response.send_message("Ez a konferencia már lezárult.", ephemeral=True)
                tagok = [await session.get(Country, c) for c in k.olvas("sorrend")]
                gm = _has_gm_role(interaction)
                if not gm and interaction.user.id not in {c.discord_user_id for c in tagok}:
                    return await interaction.response.send_message("❌ Csak a győztesek és a GM ugorhatja át a késlekedőt.", ephemeral=True)
                eltelt = (datetime.datetime.utcnow() - k.lepes_kezdet).total_seconds() / 3600
                if not gm and eltelt < bk.LEPES_ORA:
                    return await interaction.response.send_message(
                        f"⏳ Még {bk.LEPES_ORA - eltelt:.0f} órája van dönteni. Addig csak GM ugorhatja át.", ephemeral=True)
                await interaction.response.defer()
                nev = (await session.get(Country, k.soros)).name
                bk.lepes_vege(k, True)
                await session.commit()
            await kihirdet(interaction, self.kid, f"⏭️ **{nev}** köre kimaradt.")


async def kovetelesek_megnyitasa(interaction: discord.Interaction, kid: int) -> None:
    async with get_session() as session:
        k = await session.get(bk.Bekekonferencia, kid)
        c = await session.get(Country, k.soros) if k and k.soros else None
        if not c:
            return await interaction.response.send_message("Ez a konferencia már lezárult.", ephemeral=True)
        if c.discord_user_id != interaction.user.id:
            return await interaction.response.send_message(f"Most **{c.name}** következik.", ephemeral=True)
        v = KovetelesView(k, c.id)
        szoveg = v.szoveg(k)
    await interaction.response.send_message(szoveg, view=v, ephemeral=True)


class KovetelesView(discord.ui.View):
    """Csak a soron lévő játékos látja."""

    def __init__(self, k: bk.Bekekonferencia, cid: int, lap: int = 0):
        super().__init__(timeout=900)
        self.kid, self.cid, self.lep = k.id, cid, k.lepes
        self.biztos = False
        tetelek, pont, maradek = k.olvas("tetelek"), k.olvas("pontok")[str(cid)], bk.lepes_maradek(k)
        szabad = bk.szabad(k)
        regiok = [x for x in szabad if x.startswith("r:")]
        egyeb = [x for x in szabad if not x.startswith("r:")]
        self.lapok = max(1, -(-len(regiok) // LAP))
        self.lap = min(lap, self.lapok - 1)

        def opcio(x: str) -> discord.SelectOption:
            t, a = tetelek[x], bk.ar(k, cid, x)
            hol = ("te foglaltad el" if t["tart"] == cid else "szövetséges foglalta el" if t["tart"] else "nem foglaltátok el") if x[:2] == "r:" else ""
            return discord.SelectOption(label=t["nev"][:100], value=x, description=f"{a:g} pont{', ' + hol if hol else ''}{' (nem telik rá)' if a > pont else ''}"[:100])

        if maradek > 0:
            for cim, lista in ((f"Régiók ({self.lap + 1}/{self.lapok}. lap)", regiok[self.lap * LAP:(self.lap + 1) * LAP]),
                               ("Bábállam, jóvátétel és más feltételek", egyeb[:LAP])):
                if lista:
                    s = discord.ui.Select(placeholder=cim, options=[opcio(x) for x in lista], min_values=1, max_values=min(maradek, len(lista)))
                    s.callback = self._valaszt(s)
                    self.add_item(s)
        for felirat, stilus, fn, tilt in (
                ("◀", discord.ButtonStyle.secondary, self._lapoz(-1), self.lap == 0),
                ("▶", discord.ButtonStyle.secondary, self._lapoz(1), self.lap >= self.lapok - 1),
                ("Visszavonás", discord.ButtonStyle.secondary, self._vissza, False),
                ("Lépés vége", discord.ButtonStyle.primary, self._vege(False), False),
                ("Végeztem, nem kérek többet", discord.ButtonStyle.danger, self._vege(True), False)):
            b = discord.ui.Button(label=felirat, style=stilus, disabled=tilt, row=3)
            b.callback = fn
            self.add_item(b)

    def _kimarad(self, k: bk.Bekekonferencia, vegleg: bool) -> List[str]:
        """Ha ez a játékos utolsó lépése: a megfizethető, általa elfoglalt, de nem követelt régiók."""
        kert = any(x["ki"] == self.cid and x["lepes"] == k.lepes for x in k.olvas("kovetelesek"))
        if not (vegleg or not kert or len(k.olvas("sorrend")) == 1):
            return []
        tetelek, pont = k.olvas("tetelek"), k.olvas("pontok")[str(self.cid)]
        return [tetelek[x]["nev"] for x in bk.szabad(k) if tetelek[x].get("tart") == self.cid and bk.ar(k, self.cid, x) <= pont]

    def szoveg(self, k: bk.Bekekonferencia, hiba: str = "") -> str:
        tetelek = k.olvas("tetelek")
        most = [f"• {tetelek[x['k']]['nev']}: {x['ar']:g} pont" for x in k.olvas("kovetelesek") if x["ki"] == self.cid and x["lepes"] == k.lepes]
        lista = "\n".join(most[:20]) + (f"\n… és még {len(most) - 20}" if len(most) > 20 else "")
        return ((f"❌ {hiba}\n" if hiba else "") + f"**Maradt {k.olvas('pontok')[str(self.cid)]:g} pontod**, ebben a lépésben még "
                f"{bk.lepes_maradek(k)} követelést tehetsz.\nAz általad elfoglalt régió a legolcsóbb, amit senki nem foglalt el, az másfélszeres áru. Amit senki nem követel, visszakerül az eredeti tulajdonosához.\n"
                + (f"**Mostani követeléseid:**\n{lista}" if most else "Válassz a listából."))

    async def _muvelet(self, interaction: discord.Interaction, mit, lap: Optional[int] = None) -> None:
        async with ZAR, get_session() as session:
            k = await session.get(bk.Bekekonferencia, self.kid)
            c = await session.get(Country, self.cid)
            if k.status != "nyitott" or k.soros != self.cid or k.lepes != self.lep or c.discord_user_id != interaction.user.id:
                return await interaction.response.edit_message(content="Ez a lépés már lezárult.", view=None)
            hiba = mit(k) if mit else None
            await session.commit()
            v = KovetelesView(k, self.cid, self.lap if lap is None else lap)
            szoveg = v.szoveg(k, hiba if isinstance(hiba, str) else "")
            await interaction.response.edit_message(content=szoveg, view=v)

    def _valaszt(self, s: discord.ui.Select):
        async def cb(interaction: discord.Interaction):
            await self._muvelet(interaction, lambda k: bk.kovetel(k, self.cid, list(s.values)))
        return cb

    def _lapoz(self, d: int):
        async def cb(interaction: discord.Interaction):
            await self._muvelet(interaction, None, max(0, self.lap + d))
        return cb

    async def _vissza(self, interaction: discord.Interaction):
        await self._muvelet(interaction, lambda k: bk.visszavon(k, self.cid))

    def _vege(self, vegleg: bool):
        async def cb(interaction: discord.Interaction):
            async with ZAR:
                async with get_session() as session:
                    k = await session.get(bk.Bekekonferencia, self.kid)
                    c = await session.get(Country, self.cid)
                    if k.status != "nyitott" or k.soros != self.cid or k.lepes != self.lep or c.discord_user_id != interaction.user.id:
                        return await interaction.response.edit_message(content="Ez a lépés már lezárult.", view=None)
                    kimarad = self._kimarad(k, vegleg)
                    if kimarad and not self.biztos:
                        self.biztos = True
                        return await interaction.response.edit_message(
                            content=f"⚠️ Ezzel végleg befejezed, pedig **{len(kimarad)}** általad elfoglalt régió még nincs követelve: "
                                    f"{', '.join(kimarad[:15])}. Ha más sem kéri, **visszakerülnek**. Ha így jó, nyomd meg még egyszer.", view=self)
                    await interaction.response.edit_message(content="✅ Lezártad a lépésedet.", view=None)
                    bk.lepes_vege(k, vegleg)
                    await session.commit()
                await kihirdet(interaction, self.kid)
        return cb


# ---------------------------------------------------------------------------
# Békeajánlat
# ---------------------------------------------------------------------------

def ajanlat_view(war_id: int, ajanlo: int, feltetel: str) -> discord.ui.View:
    v = discord.ui.View(timeout=None)
    for d in ("i", "n"):
        v.add_item(BekeAjanlatGomb(war_id, ajanlo, feltetel, d))
    return v


async def bekekotes(session, war, ajanlo_id: int, feltetel: str) -> dict:
    """Az elfogadott ajánlat életbe lép. {'szoveg'} vagy megadásnál {'kid'}. A hívó commitol."""
    from simulation.crisis import impose_war_reparation
    from utils.formatters import format_currency
    kor = await bk._kor(session)
    ap, vp = float(war.attacker_war_score or 0), float(war.defender_war_score or 0)
    if feltetel == "surrender":          # az ajánló a győztes
        oldal = "attacker" if ajanlo_id == war.attacker_id else "defender"
        k = await bk.megnyit(session, war, oldal, max(25.0, ap if oldal == "attacker" else vp), "megadta magát")
        return {"kid": k.id} if k else {"szoveg": "⛓️ A függetlenségi háború elbukott, az alattvaló az ura kezén marad."}
    if ap != vp:
        nyertes_id, vesztes_id = (war.attacker_id, war.defender_id) if ap > vp else (war.defender_id, war.attacker_id)
    else:
        vesztes_id, nyertes_id = ajanlo_id, war.defender_id if ajanlo_id == war.attacker_id else war.attacker_id
    nyertes, vesztes = await session.get(Country, nyertes_id), await session.get(Country, vesztes_id)
    szoveg = await bk.fuggetlensegi(session, war, nyertes, vesztes)
    if feltetel == "white_peace":
        szoveg += f"\n↩️ {await bk.visszaad(session, war, kor)} elfoglalt régió visszakerült."
    elif feltetel == "reparations_and_occupied":
        rep = await impose_war_reparation(session, vesztes_id, nyertes_id, max(50_000.0, float(vesztes.gdp or 0) * 0.30), 8,
                                          f"{war.name}, jóvátétel", kor)
        szoveg += f"\n💸 **{vesztes.name}** {rep.remaining_rounds} körön át körönként {format_currency(rep.per_round_amount)} jóvátételt fizet **{nyertes.name}** részére."
    await bk.lezar(session, war, kor, FELTETEL[feltetel].split(":")[0])
    return {"szoveg": f"🕊️ Békét kötöttek, a **{war.name}** véget ért.\n**{FELTETEL[feltetel]}.**{szoveg}"}


class BekeAjanlatGomb(discord.ui.DynamicItem[discord.ui.Button], template=r"bekea:(?P<w>\d+):(?P<a>\d+):(?P<f>[a-z_]+):(?P<d>[in])"):
    def __init__(self, war_id: int, ajanlo: int, feltetel: str, d: str):
        super().__init__(discord.ui.Button(
            label="Aláírás" if d == "i" else "Elutasítás", emoji="🕊️" if d == "i" else "❌",
            style=discord.ButtonStyle.success if d == "i" else discord.ButtonStyle.danger, custom_id=f"bekea:{war_id}:{ajanlo}:{feltetel}:{d}"))
        self.war_id, self.ajanlo, self.feltetel, self.d = war_id, ajanlo, feltetel, d

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["w"]), int(match["a"]), match["f"], match["d"])

    async def callback(self, interaction: discord.Interaction):
        from cogs.war import War, _TAMADAS_ZAR
        async with _TAMADAS_ZAR.setdefault(self.war_id, asyncio.Lock()), ZAR:
            async with get_session() as session:
                war = await session.get(War, self.war_id)
                if not war or war.status != "active":
                    return await interaction.response.edit_message(content="Ez a háború már lezárult.", view=None)
                ajanlo = await session.get(Country, self.ajanlo)
                masik = await session.get(Country, war.defender_id if self.ajanlo == war.attacker_id else war.attacker_id)
                en = interaction.user.id
                if self.d == "n" and en == ajanlo.discord_user_id:
                    return await interaction.response.edit_message(content=f"🚫 **{ajanlo.name}** visszavonta a békeajánlatát.", view=None)
                if en != masik.discord_user_id:
                    return await interaction.response.send_message(f"❌ Erről csak **{masik.name}** vezetője dönthet.", ephemeral=True)
                if self.d == "n":
                    await interaction.response.edit_message(content=f"⚔️ **{masik.name}** elutasította a békét, a harc folytatódik.", view=None)
                    return await dm(interaction.client, ajanlo.discord_user_id, f"⚔️ **{masik.name}** elutasította a békeajánlatodat.")
                if (discord.utils.utcnow() - interaction.message.created_at).total_seconds() > AJANLAT_ORA * 3600:
                    return await interaction.response.edit_message(content="⌛ Ez a békeajánlat lejárt.", view=None)
                r = await bekekotes(session, war, self.ajanlo, self.feltetel)
                uid, nev = ajanlo.discord_user_id, masik.name
                await session.commit()
            if "kid" in r:
                await interaction.response.edit_message(content=f"🏳️ **{nev}** megadta magát.", view=None)
                return await kihirdet(interaction, r["kid"], f"🏳️ **{nev}** megadta magát.")
            await interaction.response.edit_message(content=r["szoveg"], view=None)
        await dm(interaction.client, uid, r["szoveg"])


class MegadasView(discord.ui.View):
    """Megerősítés a /war surrender előtt."""

    def __init__(self, war_id: int, cid: int, uid: int):
        super().__init__(timeout=300)
        self.war_id, self.cid, self.uid = war_id, cid, uid

    @discord.ui.button(label="Megadom magam", emoji="🏳️", style=discord.ButtonStyle.danger)
    async def igen(self, interaction: discord.Interaction, button: discord.ui.Button):
        from cogs.war import War, _TAMADAS_ZAR
        if interaction.user.id != self.uid:
            return await interaction.response.send_message("Ez nem a te döntésed.", ephemeral=True)
        async with _TAMADAS_ZAR.setdefault(self.war_id, asyncio.Lock()), ZAR:
            async with get_session() as session:
                war = await session.get(War, self.war_id)
                if not war or war.status != "active":
                    return await interaction.response.edit_message(content="Ez a háború már lezárult.", view=None)
                nev = (await session.get(Country, self.cid)).name
                r = await bekekotes(session, war, war.defender_id if self.cid == war.attacker_id else war.attacker_id, "surrender")
                await session.commit()
            await interaction.response.edit_message(content="🏳️ Megadtad magad.", view=None)
            if "kid" in r:
                return await kihirdet(interaction, r["kid"], f"🏳️ **{nev}** megadta magát.")
            await interaction.followup.send(r["szoveg"])

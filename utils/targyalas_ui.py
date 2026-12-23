"""Közös megegyezéses békekonferencia: a két fél csomagokat küld egymásnak, amíg az egyik alá nem írja."""
from __future__ import annotations

import datetime
from typing import List, Optional

import discord
from sqlalchemy import select

from database.engine import get_session
from database.models import Country
from simulation import bekekonferencia as bk

LAP = 25


async def targyalas_embed(session, k: bk.Bekekonferencia) -> discord.Embed:
    from cogs.war import War
    war = await session.get(War, k.war_id)
    tetelek, csomag = k.olvas("tetelek"), k.olvas("kovetelesek")
    ketten = [await session.get(Country, c) for c in k.olvas("sorrend")]
    soros = next((c for c in ketten if c.id == k.soros), None)
    if k.status == "lezart":
        leiras = "Aláírták a békét."
    elif k.status != "nyitott":
        leiras = "A tárgyalás megszakadt, a háború folytatódik."
    elif k.lepes == 1:
        leiras = f"👉 **{soros.name}** állítja össze az első csomagot. A harc addig szünetel."
    else:
        leiras = f"👉 **{soros.name}** dönt: aláírja, módosítja vagy feláll az asztaltól."
    leiras += "\nAz az elfoglalt régió, ami nincs a csomagban, visszakerül az eredeti tulajdonosához."
    e = discord.Embed(title=f"🕊️ Béketárgyalás: {war.name}"[:256], description=leiras, color=discord.Color.gold())
    for c in ketten:
        ovek = [x for x in csomag if tetelek[x]["ad"] == c.id]
        fold = sum(tetelek[x]["ar"] for x in ovek if x.startswith("r:"))
        cim = f"{c.name} vállalja" + (f" (a területe {fold:.0f}%-át adja át)" if fold else "")
        darabok, most = [], ""
        for nev in [tetelek[x]["nev"] for x in ovek] or ["semmit"]:
            if len(most) + len(nev) + 2 > 1000:
                darabok.append(most)
                most = ""
            most += (", " if most else "") + nev
        darabok.append(most)
        for n, d in enumerate(darabok[:2]):
            if n == 1 and len(darabok) > 2:
                d = d[:950] + f"… (összesen {len(ovek)} tétel)"
            e.add_field(name=cim if n == 0 else "…", value=d, inline=False)
    return e


def targyalas_panel(k: bk.Bekekonferencia) -> discord.ui.View:
    v = discord.ui.View(timeout=None)
    for m in ("m", "i", "x") if k.lepes > 1 else ("m", "x"):
        v.add_item(TargyalasGomb(k.id, k.lepes, m))
    return v


async def targyalas_kihirdet(interaction: discord.Interaction, kid: int, elozmeny: str = "", eredmeny: Optional[dict] = None) -> None:
    """Az állás kiírása és a soros értesítése. Előtte commit kell."""
    from cogs.war import WarParticipant
    from utils.beke_ui import dm
    async with get_session() as session:
        k = await session.get(bk.Bekekonferencia, kid)
        e = await targyalas_embed(session, k)
        v = lambda: targyalas_panel(k)
        soros = await session.get(Country, k.soros) if k.soros else None
        uid = soros.discord_user_id if soros else None
        elso, nyitott = k.lepes == 1, k.status == "nyitott"
        erintett = {c.discord_user_id for c in (await session.scalars(
            select(Country).join(WarParticipant, WarParticipant.country_id == Country.id)
            .where(WarParticipant.war_id == k.war_id))).all() if c.discord_user_id}
        nev = soros.name if soros else ""
    if eredmeny:
        e.add_field(name="📜 A békeszerződés", value="\n".join(eredmeny["sorok"])[:1024], inline=False)
    if nyitott:
        await interaction.followup.send(f"{elozmeny}\n🕊️ <@{uid}>, **{nev}** következik.".strip(), embed=e, view=v())
        await dm(interaction.client, uid, "🕊️ Te következel a béketárgyaláson.", embed=e, view=v())
        erintett -= {uid} if elso else erintett
        szoveg = "🕊️ Béketárgyalás kezdődött a háborútokban, a harc szünetel."
    else:
        await interaction.followup.send(elozmeny or "🕊️ A tárgyalás lezárult.", embed=e)
        szoveg = elozmeny
    for u in erintett:
        await dm(interaction.client, u, szoveg, embed=e)


async def alairas(session, k: bk.Bekekonferencia) -> dict:
    return await bk.vegrehajt_kozos(session, k)


class TargyalasGomb(discord.ui.DynamicItem[discord.ui.Button], template=r"targy:(?P<kid>\d+):(?P<l>\d+):(?P<m>[mix])"):
    """m: csomag összeállítása, i: aláírás, x: felállás. A lépésszám miatt régi csomagot nem lehet aláírni."""

    def __init__(self, kid: int, lepes: int, m: str):
        felirat, jel, stilus = {
            "m": ("Csomag összeállítása" if lepes == 1 else "Módosítás", "📜", discord.ButtonStyle.primary),
            "i": ("Aláírás", "🕊️", discord.ButtonStyle.success),
            "x": ("Felállok az asztaltól", "⚔️", discord.ButtonStyle.danger)}[m]
        super().__init__(discord.ui.Button(label=felirat, emoji=jel, style=stilus, custom_id=f"targy:{kid}:{lepes}:{m}"))
        self.kid, self.lepes, self.m = kid, lepes, m

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["kid"]), int(match["l"]), match["m"])

    async def callback(self, interaction: discord.Interaction):
        from cogs.war import War
        from utils.beke_ui import ZAR
        async with ZAR:
            async with get_session() as session:
                k = await session.get(bk.Bekekonferencia, self.kid)
                if not k or k.status != "nyitott":
                    return await interaction.response.send_message("Ez a tárgyalás már lezárult.", ephemeral=True)
                ketten = [await session.get(Country, c) for c in k.olvas("sorrend")]
                en = next((c for c in ketten if c.discord_user_id == interaction.user.id), None)
                if not en:
                    return await interaction.response.send_message("❌ Itt csak a két tárgyaló fél dönthet.", ephemeral=True)
                if self.m == "x":
                    await interaction.response.defer()
                    k.status, k.soros = "megszakitva", None
                    (await session.get(War, k.war_id)).status = "active"
                    nev, eredmeny = en.name, None
                    await session.commit()
                    szoveg = f"⚔️ **{nev}** felállt az asztaltól, a háború folytatódik."
                else:
                    if k.soros != en.id:
                        return await interaction.response.send_message("Most a másik fél dönt. Várd meg a válaszát.", ephemeral=True)
                    if k.lepes != self.lepes:
                        return await interaction.response.send_message(
                            "Ez egy régebbi csomag. A mostanit a `/war conference` mutatja.", ephemeral=True)
                    if self.m == "m":
                        v = CsomagView(k, en.id)
                        return await interaction.response.send_message(v.szoveg(), view=v, ephemeral=True)
                    await interaction.response.defer()
                    eredmeny = await alairas(session, k)
                    szoveg = f"🕊️ **{en.name}** aláírta a békét, a **{eredmeny['war']}** véget ért."
                    await session.commit()
            await targyalas_kihirdet(interaction, self.kid, szoveg, eredmeny)


class CsomagView(discord.ui.View):
    """A soros fél vázlata. Csak az „Elküldöm” után látja a másik fél."""

    def __init__(self, k: bk.Bekekonferencia, cid: int):
        super().__init__(timeout=1800)
        self.kid, self.lep, self.cid = k.id, k.lepes, cid
        self.tetelek, self.csomag = k.olvas("tetelek"), k.olvas("kovetelesek")
        self.kerek, self.lap = True, 0
        self._epit()

    def _epit(self) -> None:
        self.clear_items()
        t = self.tetelek
        szabad = [x for x in bk.kozos_szabad(t, self.csomag) if (t[x]["ad"] != self.cid) == self.kerek]
        regiok, egyeb = [x for x in szabad if x.startswith("r:")], [x for x in szabad if not x.startswith("r:")]
        lapok = max(1, -(-max(len(regiok), len(egyeb)) // LAP))
        self.lap = max(0, min(self.lap, lapok - 1))
        mit = "KÉREK" if self.kerek else "ADOK"

        def opcio(x: str) -> discord.SelectOption:
            leir = f"a terület {t[x]['ar']:g}%-a" + (", már elfoglalva" if t[x].get("tart") else "") if x.startswith("r:") else None
            return discord.SelectOption(label=t[x]["nev"][:100], value=x, description=leir)

        for cim, lista, fn in ((f"{mit}: régiók ({self.lap + 1}/{lapok}. lap)", regiok[self.lap * LAP:(self.lap + 1) * LAP], self._hozzaad),
                               (f"{mit}: jóvátétel, bábállam és más", egyeb[self.lap * LAP:(self.lap + 1) * LAP], self._hozzaad),
                               ("Kivétel a csomagból", self.csomag[-LAP:], self._kivesz)):
            if lista:
                s = discord.ui.Select(placeholder=cim, options=[opcio(x) for x in lista], min_values=1, max_values=len(lista))
                s.callback = self._select(s, fn)
                self.add_item(s)
        for felirat, stilus, fn, tilt, sor in (
                ("Most: mit kérek" if self.kerek else "Most: mit adok", discord.ButtonStyle.primary, self._valt, False, 3),
                ("◀", discord.ButtonStyle.secondary, self._lapoz(-1), self.lap == 0, 3),
                ("▶", discord.ButtonStyle.secondary, self._lapoz(1), self.lap >= lapok - 1, 3),
                ("Minden elfoglalt régió", discord.ButtonStyle.secondary, self._elfoglalt,
                 not any(t[x].get("tart") for x in regiok), 3),
                ("Mindent töröl", discord.ButtonStyle.secondary, self._torol, not self.csomag, 3),
                ("Elküldöm", discord.ButtonStyle.success, self._kuld, False, 4)):
            b = discord.ui.Button(label=felirat, style=stilus, disabled=tilt, row=sor)
            b.callback = fn
            self.add_item(b)

    def szoveg(self, hiba: str = "") -> str:
        def resz(kerek: bool) -> str:
            nevek = [self.tetelek[x]["nev"] for x in self.csomag if (self.tetelek[x]["ad"] != self.cid) == kerek]
            s = ", ".join(nevek) or "semmit"
            return s if len(s) <= 700 else s[:700] + f"… (összesen {len(nevek)})"
        return ((f"❌ {hiba}\n" if hiba else "") + f"**Kérek:** {resz(True)}\n**Adok:** {resz(False)}\n"
                "Az első kék gombbal váltasz a kérések és a felajánlások között. Ami elfoglalt régió nincs a csomagban, az visszakerül. "
                "Üres csomag: mindenki visszakap mindent.")

    async def _frissit(self, interaction: discord.Interaction, hiba: str = "") -> None:
        self._epit()
        await interaction.response.edit_message(content=self.szoveg(hiba), view=self)

    def _select(self, s: discord.ui.Select, fn):
        async def cb(interaction: discord.Interaction):
            fn(list(s.values))
            await self._frissit(interaction)
        return cb

    def _hozzaad(self, kulcsok: List[str]) -> None:
        self.csomag += [x for x in kulcsok if x not in self.csomag]

    def _kivesz(self, kulcsok: List[str]) -> None:
        self.csomag = [x for x in self.csomag if x not in kulcsok]

    async def _valt(self, interaction: discord.Interaction):
        self.kerek, self.lap = not self.kerek, 0
        await self._frissit(interaction)

    def _lapoz(self, d: int):
        async def cb(interaction: discord.Interaction):
            self.lap += d
            await self._frissit(interaction)
        return cb

    async def _elfoglalt(self, interaction: discord.Interaction):
        self._hozzaad([x for x, t in self.tetelek.items() if t.get("tart") and (t["ad"] != self.cid) == self.kerek])
        await self._frissit(interaction)

    async def _torol(self, interaction: discord.Interaction):
        self.csomag = []
        await self._frissit(interaction)

    async def _kuld(self, interaction: discord.Interaction):
        from utils.beke_ui import ZAR
        async with ZAR:
            async with get_session() as session:
                k = await session.get(bk.Bekekonferencia, self.kid)
                en = await session.get(Country, self.cid)
                if k.status != "nyitott" or k.soros != self.cid or k.lepes != self.lep or en.discord_user_id != interaction.user.id:
                    return await interaction.response.edit_message(content="Ez a csomag már nem aktuális.", view=None)
                hiba = bk.kozos_hiba(self.tetelek, self.csomag)
                if hiba:
                    return await self._frissit(interaction, hiba)
                await interaction.response.edit_message(content="✅ Elküldted a csomagot.", view=None)
                masik = await session.get(Country, next(c for c in k.olvas("sorrend") if c != self.cid))
                bk.kozos_kuld(k, self.csomag, masik.id)
                szoveg, eredmeny = f"📨 **{en.name}** csomagot tett az asztalra.", None
                if not masik.discord_user_id:
                    igen, ok = await bk.ai_csomag(session, k, masik)
                    if igen:
                        eredmeny = await alairas(session, k)
                        szoveg = f"🕊️ **{masik.name}** (AI) aláírta a békét, a **{eredmeny['war']}** véget ért."
                    else:
                        k.soros, k.lepes, k.lepes_kezdet = self.cid, k.lepes + 1, datetime.datetime.utcnow()
                        szoveg = f"❌ **{masik.name}** (AI) nem írja alá: {ok}."
                await session.commit()
            await targyalas_kihirdet(interaction, self.kid, szoveg, eredmeny)

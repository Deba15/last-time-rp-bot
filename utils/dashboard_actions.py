"""Kattintható műveletek az /attekintes felületen.

A gombok nem új logikát futtatnak: a meglévő slash-parancsok függvényeit hívják meg
ugyanazokkal a paraméterekkel, így a szabályok, árak és ellenőrzések egy helyen maradnak.
A választható értékeket (pl. presztízsprojektek, sorozási törvények) is a parancsok
saját választéklistájából veszik.
"""
import re
from typing import Any, Awaitable, Callable, Dict, List, Optional

import discord
from discord import app_commands
from sqlalchemy import select

from database.engine import get_session
from database.models import Country

Kezelo = Callable[[discord.Interaction], Awaitable[None]]


# ---------------------------------------------------------------------------
# Segédek
# ---------------------------------------------------------------------------

def _parancs(client: discord.Client, utvonal: str) -> Optional[app_commands.Command]:
    resz = utvonal.split()
    cmd = client.tree.get_command(resz[0])
    for r in resz[1:]:
        if cmd is None or not isinstance(cmd, app_commands.Group):
            return None
        cmd = cmd.get_command(r)
    return cmd if isinstance(cmd, app_commands.Command) else None


def valasztek(client: discord.Client, utvonal: str, param: str) -> List[app_commands.Choice]:
    cmd = _parancs(client, utvonal)
    if not cmd:
        return []
    for p in cmd.parameters:
        if p.name == param:
            return list(p.choices)
    return []


async def futtat(interaction: discord.Interaction, utvonal: str, **kwargs: Any) -> None:
    """Meghívja a slash-parancs függvényét. A választós paramétereket Choice-szá alakítja."""
    cmd = _parancs(interaction.client, utvonal)
    if cmd is None:
        return await interaction.response.send_message("❌ Ez a művelet most nem érhető el.", ephemeral=True)
    for p in cmd.parameters:
        if p.name in kwargs and p.choices and not isinstance(kwargs[p.name], app_commands.Choice):
            v = kwargs[p.name]
            ch = next((c for c in p.choices if c.value == v or str(c.value) == str(v)), None)
            if ch is None:
                return await interaction.response.send_message("❌ Érvénytelen választás.", ephemeral=True)
            kwargs[p.name] = ch
    await cmd.callback(cmd.binding, interaction, **kwargs)


def osszeg(szoveg: str) -> Optional[float]:
    """„500M”, „1,5 Mrd”, „750 000 000”, „2e9” → szám. Hibás bemenetnél None."""
    s = (szoveg or "").strip().lower().replace("\u202f", "").replace(" ", "")
    m = re.fullmatch(r"([0-9]+(?:[.,][0-9]+)?(?:e[0-9]+)?)(mrd|md|b|m|millió|millio|k|e)?", s)
    if not m:
        s2 = s.replace(".", "").replace(",", "")
        return float(s2) if s2.isdigit() else None
    v = float(m.group(1).replace(",", "."))
    szorzo = {"mrd": 1e9, "md": 1e9, "b": 1e9, "m": 1e6, "millió": 1e6, "millio": 1e6, "k": 1e3, "e": 1e3}
    return v * szorzo.get(m.group(2) or "", 1.0)


def szam(szoveg: str) -> Optional[float]:
    try:
        return float((szoveg or "").strip().replace(",", ".").replace("%", ""))
    except ValueError:
        return None


class SzamModal(discord.ui.Modal):
    def __init__(self, cim: str, mezo: str, minta: str, kezelo: Callable[[discord.Interaction, str], Awaitable[None]],
                 alap: Optional[str] = None):
        super().__init__(title=cim[:45])
        self.kezelo = kezelo
        self.ertek = discord.ui.TextInput(label=mezo[:45], placeholder=minta[:100], default=alap, max_length=30)
        self.add_item(self.ertek)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.kezelo(interaction, str(self.ertek.value))


class Valaszto(discord.ui.View):
    """Egy legördülő lista; választás után a kezelő fut (vagy modalt nyit)."""

    def __init__(self, hely: str, opciok: List[discord.SelectOption],
                 kezelo: Callable[[discord.Interaction, str], Awaitable[None]]):
        super().__init__(timeout=180)
        sel = discord.ui.Select(placeholder=hely[:150], options=opciok[:25])

        async def cb(interaction: discord.Interaction):
            await kezelo(interaction, sel.values[0])

        sel.callback = cb
        self.add_item(sel)


class Megerosites(discord.ui.View):
    def __init__(self, kezelo: Kezelo):
        super().__init__(timeout=120)
        self.kezelo = kezelo

    @discord.ui.button(label="Igen, mehet", style=discord.ButtonStyle.danger)
    async def igen(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await self.kezelo(interaction)

    @discord.ui.button(label="Mégse", style=discord.ButtonStyle.secondary)
    async def megse(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(content="Megszakítva.", view=None)


def _opciok(choices: List[app_commands.Choice]) -> List[discord.SelectOption]:
    return [discord.SelectOption(label=c.name[:100], value=str(c.value)) for c in choices[:25]]


async def _valassz(interaction: discord.Interaction, szoveg: str, opciok: List[discord.SelectOption],
                   kezelo: Callable[[discord.Interaction, str], Awaitable[None]]) -> None:
    if not opciok:
        return await interaction.response.send_message("Nincs választható lehetőség.", ephemeral=True)
    await interaction.response.send_message(szoveg, view=Valaszto(szoveg, opciok, kezelo), ephemeral=True)


def _osszeg_kezelo(utvonal: str, param: str, **fix: Any):
    async def k(interaction: discord.Interaction, ertek: str):
        v = osszeg(ertek)
        if v is None or v <= 0:
            return await interaction.response.send_message(
                "❌ Nem értem az összeget. Példák: `500M`, `1,5 Mrd`, `750000000`.", ephemeral=True)
        await futtat(interaction, utvonal, **{param: v}, **fix)
    return k


def _egesz_kezelo(utvonal: str, param: str, **fix: Any):
    async def k(interaction: discord.Interaction, ertek: str):
        v = szam(ertek)
        if v is None or v < 1 or v != int(v):
            return await interaction.response.send_message("❌ Pozitív egész számot adj meg.", ephemeral=True)
        await futtat(interaction, utvonal, **{param: int(v)}, **fix)
    return k


# ---------------------------------------------------------------------------
# Műveletek lapfülenként
# ---------------------------------------------------------------------------

async def _sajat_orszag(user_id: int) -> Optional[Country]:
    async with get_session() as s:
        return await s.scalar(select(Country).where(Country.discord_user_id == user_id))


# --- Gazdaság ---

async def adokulcs(i: discord.Interaction):
    c = await _sajat_orszag(i.user.id)
    alap = f"{(c.tax_rate or 0.25) * 100:g}" if c else None

    async def k(mi: discord.Interaction, ertek: str):
        v = szam(ertek)
        if v is None:
            return await mi.response.send_message("❌ Számot adj meg, pl. `35`.", ephemeral=True)
        await futtat(mi, "economy tax", kulcs_szazalek=v)
    await i.response.send_modal(SzamModal("Adókulcs", "Új adókulcs (%)", "pl. 35 (vegyes gazdaságban ez az ideális)", k, alap))


KOLTSEGVETES = [
    ("hadugy", "🪖 Hadügy", "military_ratio"),
    ("jolet", "🏠 Jólét", "welfare_ratio"),
    ("oktatas", "🎓 Oktatás", "education_ratio"),
    ("egeszsegugy", "🏥 Egészségügy", "healthcare_ratio"),
    ("infrastruktura", "🛤️ Infrastruktúra", "infrastructure_ratio"),
    ("kutatas", "🔬 Kutatás", "research_ratio"),
]


async def koltsegvetes(i: discord.Interaction):
    from simulation.economy import get_or_create_economic_policy
    async with get_session() as s:
        c = await s.scalar(select(Country).where(Country.discord_user_id == i.user.id))
        pol = await get_or_create_economic_policy(s, c.id) if c else None
        most = {p: float(getattr(pol, attr, 0) or 0) * 100 for p, _, attr in KOLTSEGVETES} if pol else {}
    opciok = [discord.SelectOption(label=f"{nev}: most {most.get(p, 0):.1f}% GDP".replace(".", ","), value=p)
              for p, nev, _ in KOLTSEGVETES]

    async def valasztott(si: discord.Interaction, p: str):
        nev = next(n for k, n, _ in KOLTSEGVETES if k == p)

        async def k(mi: discord.Interaction, ertek: str):
            v = szam(ertek)
            if v is None:
                return await mi.response.send_message("❌ Számot adj meg, pl. `2.5`.", ephemeral=True)
            await futtat(mi, "economy budget_set", **{p: v})
        await si.response.send_modal(SzamModal(f"Költségvetés: {nev[2:]}", "A GDP hány százaléka legyen?",
                                               "pl. 2.5", k, f"{most.get(p, 0):.1f}"))
    await _valassz(i, "Melyik tételt állítod?", opciok, valasztott)


async def beruhazas(i: discord.Interaction):
    async def valasztott(si: discord.Interaction, cel: str):
        await si.response.send_modal(SzamModal("Beruházás", "Mennyit fektetsz be?", "pl. 500M vagy 1,5 Mrd",
                                               _osszeg_kezelo("economy invest", "osszeg", celpont=cel)))
    await _valassz(i, "Mibe fektetsz be?", _opciok(valasztek(i.client, "economy invest", "celpont")), valasztott)


async def presztizs(i: discord.Interaction):
    async def valasztott(si: discord.Interaction, v: str):
        await si.response.send_message("Biztosan elindítod? A költséget azonnal levonja a kincstárból.",
                                       view=Megerosites(lambda mi: futtat(mi, "economy prestige", projekt=v)),
                                       ephemeral=True)
    await _valassz(i, "Melyik presztízsprojekt?", _opciok(valasztek(i.client, "economy prestige", "projekt")), valasztott)


async def banya(i: discord.Interaction):
    async def valasztott(si: discord.Interaction, v: str):
        await futtat(si, "trade develop", nyersanyag=v)
    await _valassz(i, "Melyik nyersanyag kitermelését fejleszted?",
                   _opciok(valasztek(i.client, "trade develop", "nyersanyag")), valasztott)


async def nyersanyagok(i: discord.Interaction):
    await futtat(i, "trade merleg")


async def szerzodesek(i: discord.Interaction):
    await futtat(i, "trade contracts")


# --- Hadsereg ---

async def _egyseg_opciok(user_id: int) -> List[discord.SelectOption]:
    from cogs.military import UNIT_CATALOG, MilitaryVariant
    async with get_session() as s:
        c = await s.scalar(select(Country).where(Country.discord_user_id == user_id))
        if not c:
            return []
        tech = float(c.technology_level or 0)
        varians = (await s.scalars(select(MilitaryVariant).where(MilitaryVariant.country_id == c.id))).all()
    out = [discord.SelectOption(label=f"⭐ {v.custom_name}"[:100], value=f"var:{v.variant_code}") for v in varians]
    for code, sp in UNIT_CATALOG.items():
        if float(sp.get("min_tech", 0)) <= tech:
            out.append(discord.SelectOption(label=sp["name"][:100], value=code,
                                            description=f"{sp.get('category', '')} · {sp.get('role', '')}"[:100]))
    return out[:25]


def _egyseg_muvelet(utvonal: str, cim: str):
    async def m(i: discord.Interaction):
        async def valasztott(si: discord.Interaction, unit: str):
            await si.response.send_modal(SzamModal(cim, "Hány darab?", "pl. 3", _egesz_kezelo(utvonal, "count", unit=unit)))
        await _valassz(i, "Melyik egység? (a technológiádhoz elérhetők)", await _egyseg_opciok(i.user.id), valasztott)
    return m


gyartas = _egyseg_muvelet("military produce", "Hazai gyártás")
vasarlas = _egyseg_muvelet("military buy", "Külföldi vásárlás")


async def sorozas(i: discord.Interaction):
    async def valasztott(si: discord.Interaction, v: str):
        await futtat(si, "military conscription", torveny=v)
    await _valassz(i, "Melyik sorozási törvény?", _opciok(valasztek(i.client, "military conscription", "torveny")), valasztott)


async def doktrina(i: discord.Interaction):
    async def valasztott(si: discord.Interaction, v: str):
        await futtat(si, "military doctrine", doctrine=v)
    await _valassz(i, "Melyik doktrína?", _opciok(valasztek(i.client, "military doctrine", "doctrine")), valasztott)


async def erodites(i: discord.Interaction):
    await i.response.send_message("Építsünk egy erődszintet? Az árát azonnal levonja a kincstárból.",
                                  view=Megerosites(lambda mi: futtat(mi, "military fortify")), ephemeral=True)


async def katalogus(i: discord.Interaction):
    await futtat(i, "military catalog")


# --- Kutatás ---

async def kutatas_inditas(i: discord.Interaction):
    from cogs.research import researched_set, available, TechProject, BRANCHES
    async with get_session() as s:
        c = await s.scalar(select(Country).where(Country.discord_user_id == i.user.id))
        if not c:
            return await i.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)
        have = await researched_set(s, c.id)
        fut = set((await s.scalars(select(TechProject.tech_key).where(TechProject.country_id == c.id))).all())
    opciok = [discord.SelectOption(label=f"{t['name']} ({t['year']})"[:100], value=t["key"],
                                   description=BRANCHES[t["branch"]]["short"][:100])
              for t in available(have) if t["key"] not in fut][:25]

    async def valasztott(si: discord.Interaction, v: str):
        await futtat(si, "research start", technologia=v)
    await _valassz(i, "Mit kutatsz? (a most elérhetők)", opciok, valasztott)


async def kutatas_leallitas(i: discord.Interaction):
    from cogs.research import TechProject, TECHS
    async with get_session() as s:
        c = await s.scalar(select(Country).where(Country.discord_user_id == i.user.id))
        fut = (await s.scalars(select(TechProject).where(TechProject.country_id == c.id))).all() if c else []
    opciok = [discord.SelectOption(label=TECHS.get(p.tech_key, {}).get("name", p.tech_key)[:100], value=p.tech_key,
                                   description=f"{p.progress_rp:.0f}/{p.required_rp:.0f} RP")
              for p in fut][:25]

    async def valasztott(si: discord.Interaction, v: str):
        await si.response.send_message("Biztosan leállítod? A ráfordított pénz és RP elvész.",
                                       view=Megerosites(lambda mi: futtat(mi, "research cancel", technologia=v)),
                                       ephemeral=True)
    await _valassz(i, "Melyik kutatást állítod le?", opciok, valasztott)


async def kutatas_fokusz(i: discord.Interaction):
    async def valasztott(si: discord.Interaction, v: str):
        await futtat(si, "research focus", fokusz=v)
    await _valassz(i, "Mire koncentráljon a kutatás?", _opciok(valasztek(i.client, "research focus", "fokusz")), valasztott)


# --- Belpolitika ---

async def rendelet(i: discord.Interaction):
    async def valasztott(si: discord.Interaction, v: str):
        await si.response.send_message("Biztosan kiadod a rendeletet?",
                                       view=Megerosites(lambda mi: futtat(mi, "belpolitika veszrendelet", tipus=v)),
                                       ephemeral=True)
    await _valassz(i, "Melyik vészrendelet?", _opciok(valasztek(i.client, "belpolitika veszrendelet", "tipus")), valasztott)


async def belugy_lista(i: discord.Interaction):
    await futtat(i, "belpolitika rp_lista")


# --- Diplomácia ---

async def kemkedes(i: discord.Interaction):
    async def k(mi: discord.Interaction, ertek: str):
        await futtat(mi, "hirszerzes spy", country_tag=ertek.strip().upper())
    await i.response.send_modal(SzamModal("Kémakció", "Célország kódja", "pl. GER, ENG, SOV", k))


async def hirszerzes_fejlesztes(i: discord.Interaction):
    async def valasztott(si: discord.Interaction, ag: str):
        await si.response.send_modal(SzamModal("Hírszerzés fejlesztése", "Hány szintet lépsz?", "pl. 5",
                                               _egesz_kezelo("hirszerzes upgrade", "levels", branch=ag), "1"))
    await _valassz(i, "Mit fejlesztesz?", _opciok(valasztek(i.client, "hirszerzes upgrade", "branch")), valasztott)


async def hirszerzes_allapot(i: discord.Interaction):
    await futtat(i, "hirszerzes status")


async def alattvalok(i: discord.Interaction):
    await futtat(i, "alattvalo lista")


async def egyezmenyek(i: discord.Interaction):
    await futtat(i, "diplomacia treaties")


# lapfül → [(felirat, kezelő)]
MUVELETEK: Dict[str, List[tuple]] = {
    "economy": [("💸 Adókulcs", adokulcs), ("📊 Költségvetés", koltsegvetes), ("🏗️ Beruházás", beruhazas),
                ("⛏️ Bányafejlesztés", banya), ("🏆 Presztízs", presztizs), ("📦 Nyersanyagok", nyersanyagok),
                ("📑 Szállítási szerződések", szerzodesek)],
    "military": [("🏭 Gyártás", gyartas), ("🛒 Vásárlás", vasarlas), ("🪖 Sorozás", sorozas),
                 ("📐 Doktrína", doktrina), ("🏰 Erődítés", erodites), ("📋 Eszközkatalógus", katalogus)],
    "research": [("🔬 Új kutatás", kutatas_inditas), ("🎯 Kutatási fókusz", kutatas_fokusz),
                 ("⏹️ Kutatás leállítása", kutatas_leallitas)],
    "politics": [("📜 Vészrendelet", rendelet), ("🗂️ Belügyek", belugy_lista)],
    "diplomacy": [("🕵️ Kémakció", kemkedes), ("📈 Hírszerzés fejlesztése", hirszerzes_fejlesztes),
                  ("🛰️ Hírszerzés állapota", hirszerzes_allapot), ("🔗 Alattvalók", alattvalok),
                  ("🤝 Egyezmények", egyezmenyek)],
}


class MuveletGomb(discord.ui.Button):
    def __init__(self, felirat: str, kezelo: Kezelo, sor: int, tulaj_id: int):
        super().__init__(label=felirat, style=discord.ButtonStyle.success, row=sor)
        self.kezelo = kezelo
        self.tulaj_id = tulaj_id

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.tulaj_id:
            return await interaction.response.send_message(
                "❌ Ezek a gombok csak az ország vezetőjének működnek. Saját felületet az `/attekintes` nyit.",
                ephemeral=True)
        await self.kezelo(interaction)


def muvelet_gombok(tab: str, tulaj_id: int) -> List[MuveletGomb]:
    gombok = []
    for n, (felirat, kezelo) in enumerate(MUVELETEK.get(tab, [])[:15]):
        gombok.append(MuveletGomb(felirat, kezelo, 2 + n // 5, tulaj_id))
    return gombok

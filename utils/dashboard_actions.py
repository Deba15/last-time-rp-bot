"""Kattintható műveletek az /attekintes felületen.

A gombok nem új logikát futtatnak: a meglévő slash-parancsok függvényeit hívják meg
ugyanazokkal a paraméterekkel, így a szabályok, árak és ellenőrzések egy helyen maradnak.
A választható értékeket (pl. presztízsprojektek, sorozási törvények) is a parancsok
saját választéklistájából veszik.
"""
import re
from types import SimpleNamespace
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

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
    import inspect
    try:
        jegyek = inspect.signature(cmd.callback).parameters
    except (TypeError, ValueError):
        jegyek = {}
    for p in cmd.parameters:
        if p.name not in kwargs or not p.choices:
            continue
        v = kwargs[p.name]
        ch = v if isinstance(v, app_commands.Choice) else next(
            (c for c in p.choices if c.value == v or str(c.value) == str(v)), None)
        if ch is None:
            return await interaction.response.send_message("❌ Érvénytelen választás.", ephemeral=True)
        # Ahol a parancs Choice-t vár, Choice-t kap; ahol sima értéket (pl. str + @choices), ott az értéket.
        jegy = jegyek.get(p.name)
        choice_kell = jegy is None or "Choice" in str(jegy.annotation)
        kwargs[p.name] = ch if choice_kell else ch.value
    await cmd.callback(cmd.binding, interaction, **kwargs)


def osszeg(szoveg: str) -> Optional[float]:
    """„500M”, „1,5 Mrd”, „750 000 000”, „2e9” → szám. Hibás bemenetnél None."""
    s = (szoveg or "").strip().lower().replace("\u202f", "").replace(" ", "")
    m = re.fullmatch(r"([0-9]+(?:[.,][0-9]+)?(?:e[0-9]+)?)(milliárd|milliard|mrd|md|b|m|millió|millio|k|e)?", s)
    if not m:
        s2 = s.replace(".", "").replace(",", "")
        return float(s2) if s2.isdigit() else None
    v = float(m.group(1).replace(",", "."))
    szorzo = {"milliárd": 1e9, "milliard": 1e9, "mrd": 1e9, "md": 1e9, "b": 1e9, "m": 1e6, "millió": 1e6, "millio": 1e6, "k": 1e3, "e": 1e3}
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


def _ft(osszeg: float, sym: str) -> str:
    from utils.formatters import format_currency
    return format_currency(osszeg, sym)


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
    await i.response.send_modal(SzamModal("Adókulcs", "Új adókulcs (%)", "pl. 35 (vegyes gazdaságnál ez az ideális)", k, alap))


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
    from cogs.economy_actions import PRESTIGE_SPECS
    c = await _sajat_orszag(i.user.id)
    if not c:
        return await i.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)
    sym = c.currency_symbol or "$"
    arak = {k: max(v[0], float(c.gdp or 0) * v[1]) for k, v in PRESTIGE_SPECS.items()}
    opciok = [discord.SelectOption(label=ch.name[:100], value=str(ch.value),
                                   description=f"Ára: {_ft(arak.get(str(ch.value), 0), sym)}")
              for ch in valasztek(i.client, "economy prestige", "projekt")]

    async def valasztott(si: discord.Interaction, v: str):
        await si.response.send_message(
            f"Elindítod? **{_ft(arak.get(v, 0), sym)}** rögtön lemegy a kincstárból "
            f"(most {_ft(c.treasury or 0, sym)} van benne).",
            view=Megerosites(lambda mi: futtat(mi, "economy prestige", projekt=v)), ephemeral=True)
    await _valassz(i, "Melyik presztízsprojekt?", opciok, valasztott)


async def banya(i: discord.Interaction):
    from cogs.trade import calculate_upgrade_cost, get_raw_province_resources, get_or_create_res_dev
    async with get_session() as s:
        c = await s.scalar(select(Country).where(Country.discord_user_id == i.user.id))
        if not c:
            return await i.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)
        raw = await get_raw_province_resources(s, c.id)
        dev = await get_or_create_res_dev(s, c.id)
        sym = c.currency_symbol or "$"
        opciok = []
        for ch in valasztek(i.client, "trade develop", "nyersanyag"):
            k = str(ch.value)
            lvl = int(getattr(dev, f"{k}_level", 0) or 0)
            info = calculate_upgrade_cost(c, k, lvl, raw.get(k, 0.0))
            if lvl >= info["max_level"]:
                d = f"{lvl}. szint, ennél tovább nem fejleszthető"
            else:
                d = (f"{info['next_level']}. szint: {_ft(info['cost'], sym)}, +{str(info['yield_gain']).replace('.', ',').removesuffix(',0')}/kör"
                     + ("" if info["has_deposit"] else ", lelőhely nélkül"))
            opciok.append(discord.SelectOption(label=ch.name[:100], value=k, description=d[:100]))

    async def valasztott(si: discord.Interaction, v: str):
        await futtat(si, "trade develop", nyersanyag=v)
    await _valassz(i, "Melyik nyersanyag kitermelését fejleszted?", opciok, valasztott)


async def nyersanyagok(i: discord.Interaction):
    await futtat(i, "trade merleg")


# --- Hadsereg ---

async def _egyseg_opciok(user_id: int, felallitas: bool = False) -> Tuple[List[discord.SelectOption], Dict[str, int]]:
    """Választható egységek. Felállításnál a leírás a hadianyag-igényt és a raktárból kiállítható darabszámot mutatja."""
    from cogs.military import UNIT_CATALOG, MilitaryVariant, EQUIPMENT_TIERS, VARIANT_TUNINGS, get_or_create_profile
    from simulation import hadiipar as hi
    maxok: Dict[str, int] = {}
    async with get_session() as s:
        c = await s.scalar(select(Country).where(Country.discord_user_id == user_id))
        if not c:
            return [], maxok
        tech = float(c.technology_level or 0)
        varians = (await s.scalars(select(MilitaryVariant).where(MilitaryVariant.country_id == c.id))).all()
        profil = await get_or_create_profile(s, c.id)
        tier = EQUIPMENT_TIERS.get(profil.equipment_tier or "standard", EQUIPMENT_TIERS["standard"])["cost_mult"]
        raktar = hi.keszlet(await hi.allapot(s, c)) if felallitas else {}
        sym = c.currency_symbol or "$"
        infra = min(0.15, float(c.infrastructure_level or 1.0) * 0.015)

    def leiras(kod: str, sp: dict, szorzo: float, alap: str) -> Tuple[str, Optional[int]]:
        if not felallitas:
            from cogs.military import EMERGENCY_BUY_COST_MULT
            return f"Ára: {_ft(float(sp.get('prod_cost', 0)) * EMERGENCY_BUY_COST_MULT * szorzo, sym)} · {alap}", None
        ig = hi.egyseg_igeny(kod, sp, szorzo)
        mx = min(int(raktar.get(t, 0) // db) for t, db in ig.items())
        fo = f"{int(sp.get('manpower', 0)):,}".replace(",", " ")
        kik = hi.kikepzesi_koltseg(sp, szorzo, kod) * (1.0 - infra)
        return f"{hi.igeny_szoveg(ig)} · {fo} fő · {_ft(kik, sym)} · raktárból: {mx} db", mx

    out: List[discord.SelectOption] = []
    for v in varians:
        sp = UNIT_CATALOG.get(v.base_unit_code)
        if not sp:
            continue
        sz = tier * VARIANT_TUNINGS.get(v.tuning or "standard", VARIANT_TUNINGS["standard"])["cost_mult"]
        desc, mx = leiras(v.base_unit_code, sp, sz, sp.get("name", ""))
        if mx is not None:
            maxok[f"var:{v.variant_code}"] = mx
        out.append(discord.SelectOption(label=f"⭐ {v.custom_name}"[:100], value=f"var:{v.variant_code}",
                                        description=desc[:100]))
    for code, sp in UNIT_CATALOG.items():
        if float(sp.get("min_tech", 0)) <= tech:
            desc, mx = leiras(code, sp, tier, f"{sp.get('category', '')} · {sp.get('role', '')}")
            if mx is not None:
                maxok[code] = mx
            out.append(discord.SelectOption(label=sp["name"][:100], value=code, description=desc[:100]))
    return out[:25], maxok


def _egyseg_muvelet(utvonal: str, cim: str, felallitas: bool = False):
    async def m(i: discord.Interaction):
        opciok, maxok = await _egyseg_opciok(i.user.id, felallitas)

        async def valasztott(si: discord.Interaction, unit: str):
            minta = f"legfeljebb {maxok[unit]} (ennyire elég a raktár)" if unit in maxok else "pl. 3"
            await si.response.send_modal(SzamModal(cim, "Hány darab?", minta, _egesz_kezelo(utvonal, "count", unit=unit)))
        await _valassz(i, "Melyik egység? (a technológiádhoz elérhetők)", opciok, valasztott)
    return m


gyartas = _egyseg_muvelet("military produce", "Hadosztály felállítása", felallitas=True)


async def _hadiipar_embed(user_id: int) -> Optional[discord.Embed]:
    from simulation import hadiipar as hi
    from utils.formatters import format_currency
    async with get_session() as s:
        c = await s.scalar(select(Country).where(Country.discord_user_id == user_id))
        if not c:
            return None
        a = await hi.allapot(s, c)
        tv = await hi.terv(s, c, a)
        rk = hi.keszlet(a)
        ut = hi.utolso(a)
        sym = c.currency_symbol or "$"
        nev = c.name
    e = discord.Embed(title=f"🏭 {nev} hadiipara", color=discord.Color.dark_red(), description=(
        "A hadosztályokhoz hadianyag kell. Ezt a hadiipar gyártja minden körzáráskor, a gyártósorok "
        "beállítása szerint. A keretet a hadiipar szektor mérete adja; beruházással (Gazdaság → Beruházás → "
        "Hadiipar) és ipari kutatásokkal nő."))
    e.add_field(name="Gyártási keret", inline=False, value=(
        f"`{format_currency(tv['keret'], sym)}` körönként, ebből most {tv['kihasznalt']:.0f}% van kiosztva.\n"
        f"Nyersanyag körönként: acél {tv['nyersanyag']['steel']:.0f} (a sorok {tv['hasznalt']['steel']:.0f}-at használnak), "
        f"alumínium {tv['nyersanyag']['aluminium']:.0f} ({tv['hasznalt']['aluminium']:.0f})."))
    sorok = []
    for t in hi.SORREND:
        n, ikon, ar, ny, _ = hi.TIPUSOK[t]
        egys = "tonna" if t == "hajo" else "db"
        sor = (f"{ikon} **{n}** · {tv['sorok'][t]:.0f}% · raktárban **{hi.szam(rk[t])} {egys}** · "
               f"körzáráskor +{hi.szam(tv['darab'][t])}  _({'tonnája' if t == 'hajo' else 'darabja'} "
               f"{format_currency(ar, sym)}, {hi.nyersanyag_kiiras(t)})_")
        if t in tv["korlat"]:
            sor += f"\n  ⚠️ {tv['korlat'][t]}"
        sorok.append(sor)
    e.add_field(name="Gyártósorok", value="\n".join(sorok)[:1024], inline=False)
    e.add_field(name="Körzáráskor fizetendő", inline=False,
                value=f"`{format_currency(tv['koltseg'], sym)}` a kincstárból. Ha kevesebb pénz van, arányosan kevesebb készül.")
    if ut.get("kor") is not None:
        gy = " · ".join(f"{hi.TIPUSOK[t][1]} +{hi.szam(v)}" for t, v in (ut.get("darab") or {}).items() if v >= 0.5) or "semmi"
        e.add_field(name=f"Legutóbbi körzárás ({ut['kor']}. kör)", inline=False,
                    value=f"{gy}, `{format_currency(ut.get('koltseg', 0.0), sym)}`")
    e.set_footer(text="Hadosztályt a Hadsereg lapon, a 🪖 Hadosztály felállítása gombbal állíthatsz fel a raktárból.")
    return e


class _SorUrlap(discord.ui.Modal):
    def __init__(self, sorok: Dict[str, float]):
        super().__init__(title="Gyártósorok (% a keretből)", timeout=600)
        from simulation import hadiipar as hi
        self.mezok = {}
        for t in hi.SORREND:
            m = discord.ui.TextInput(label=hi.TIPUSOK[t][0], default=f"{sorok.get(t, 0):g}", required=False,
                                     max_length=5, placeholder="0–100")
            self.add_item(m)
            self.mezok[t] = m

    async def on_submit(self, inter: discord.Interaction):
        from simulation import hadiipar as hi
        uj = {}
        for t, m in self.mezok.items():
            v = szam(str(m.value or "").strip() or "0")
            if v is None or v < 0 or v > 100:
                return await inter.response.send_message(
                    f"❌ 0 és 100 közötti számot adj meg ({hi.TIPUSOK[t][0]}).", ephemeral=True)
            uj[t] = v
        if sum(uj.values()) > 100.0001:
            return await inter.response.send_message(
                f"❌ Összesen legfeljebb 100% osztható ki (most {sum(uj.values()):g}%).", ephemeral=True)
        async with get_session() as s:
            c = await s.scalar(select(Country).where(Country.discord_user_id == inter.user.id))
            if not c:
                return await inter.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)
            a = await hi.allapot(s, c)
            if uj["hajo"] > 0 and (await hi.nyersanyagok(s, c.id))["coastal"] <= 0:
                return await inter.response.send_message("❌ Tengerpart nélkül nem építhetsz hajót.", ephemeral=True)
            hi.set_sorok(a, uj)
        await inter.response.send_message(embed=await _hadiipar_embed(inter.user.id), view=_HadiiparNezet(),
                                          ephemeral=True)


class _HadiiparNezet(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=600)

    @discord.ui.button(label="Gyártósorok beállítása", style=discord.ButtonStyle.success)
    async def beallit(self, inter: discord.Interaction, _b: discord.ui.Button):
        from simulation import hadiipar as hi
        async with get_session() as s:
            c = await s.scalar(select(Country).where(Country.discord_user_id == inter.user.id))
            if not c:
                return await inter.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)
            sv = hi.sorok(await hi.allapot(s, c))
        await inter.response.send_modal(_SorUrlap(sv))


async def hadiipar(i: discord.Interaction):
    e = await _hadiipar_embed(i.user.id)
    if e is None:
        return await i.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)
    await i.response.send_message(embed=e, view=_HadiiparNezet(), ephemeral=True)


async def sorozas(i: discord.Interaction):
    async def valasztott(si: discord.Interaction, v: str):
        await futtat(si, "military conscription", torveny=v)
    await _valassz(i, "Melyik sorozási törvény?", _opciok(valasztek(i.client, "military conscription", "torveny")), valasztott)


async def doktrina(i: discord.Interaction):
    async def valasztott(si: discord.Interaction, v: str):
        await futtat(si, "military doctrine", doctrine=v)
    await _valassz(i, "Melyik doktrína?", _opciok(valasztek(i.client, "military doctrine", "doctrine")), valasztott)


async def erodites(i: discord.Interaction):
    from cogs.military import get_or_create_profile
    async with get_session() as s:
        c = await s.scalar(select(Country).where(Country.discord_user_id == i.user.id))
        if not c:
            return await i.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)
        lvl = int((await get_or_create_profile(s, c.id)).fortification_level or 0)
        sym = c.currency_symbol or "$"
        ar = max(50_000_000.0, float(c.gdp or 0) * 0.015) * (lvl + 1)
        fenn = float(c.gdp or 0) * 0.0015
        kincstar = float(c.treasury or 0)
    if lvl >= 10:
        return await i.response.send_message("Az erődrendszer már a 10. (legmagasabb) szinten van.", ephemeral=True)
    await i.response.send_message(
        f"Építed a következő erődszintet ({lvl + 1}/10)? Ára **{_ft(ar, sym)}**, most {_ft(kincstar, sym)} van a kincstárban. "
        f"Utána a fenntartás körönként kb. **{_ft(fenn, sym)}** plusz.",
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
        from cogs.research import current_game_year, cost_and_rp
        ev = await current_game_year(s)
        gdp = float(c.gdp or 0)
        sym = c.currency_symbol or "$"
    opciok = []
    for t in available(have):
        if t["key"] in fut:
            continue
        cr = cost_and_rp(t["key"], ev, gdp)
        opciok.append(discord.SelectOption(
            label=f"{t['name']} ({t['year']})"[:100], value=t["key"],
            description=f"{BRANCHES[t['branch']]['short']} · {_ft(cr['cost'], sym)} · {cr['required_rp']:.0f} RP"[:100]))
    opciok = opciok[:25]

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
        await si.response.send_message("Leállítod? Ami pénzt és RP-t eddig beletettél, elvész.",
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
        await si.response.send_message("Kiadod a rendeletet?",
                                       view=Megerosites(lambda mi: futtat(mi, "belpolitika veszrendelet", tipus=v)),
                                       ephemeral=True)
    await _valassz(i, "Melyik vészrendelet?", _opciok(valasztek(i.client, "belpolitika veszrendelet", "tipus")), valasztott)


async def belugy_lista(i: discord.Interaction):
    await futtat(i, "belpolitika rp_lista")


# --- Diplomácia ---

async def kemkedes(i: discord.Interaction):
    async def k(mi: discord.Interaction, ertek: str):
        await futtat(mi, "hirszerzes spy", country_tag=ertek.strip().upper())
    c = await _sajat_orszag(i.user.id)
    ar = _ft(max(500_000.0, float(c.gdp or 0) * 0.005), c.currency_symbol or "$") if c else "?"
    await i.response.send_modal(SzamModal(f"Kémakció ({ar})", "Célország kódja", f"pl. GER, ENG, SOV · ára {ar}", k))


def _intel_ar(szint: int, lepes: int) -> float:
    return float(sum(int(1_000_000 * (1.06 ** l)) for l in range(szint, szint + lepes)))


async def hirszerzes_fejlesztes(i: discord.Interaction):
    c = await _sajat_orszag(i.user.id)
    if not c:
        return await i.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)
    sym = c.currency_symbol or "$"
    szintek = {"intel": int(c.intel_level or 1), "counter_intel": int(c.counter_intel_level or 1)}
    opciok = [discord.SelectOption(
        label=ch.name[:100], value=str(ch.value),
        description=(f"most {szintek.get(str(ch.value), 1)}. szint · +1: {_ft(_intel_ar(szintek.get(str(ch.value), 1), 1), sym)}"
                     f" · +5: {_ft(_intel_ar(szintek.get(str(ch.value), 1), 5), sym)}")[:100])
        for ch in valasztek(i.client, "hirszerzes upgrade", "branch")]

    async def valasztott(si: discord.Interaction, ag: str):
        sz = szintek.get(ag, 1)
        await si.response.send_modal(SzamModal(
            "Hírszerzés fejlesztése", "Hány szintet lépsz?",
            f"1 szint {_ft(_intel_ar(sz, 1), sym)}, 10 szint {_ft(_intel_ar(sz, 10), sym)}",
            _egesz_kezelo("hirszerzes upgrade", "levels", branch=ag), "1"))
    await _valassz(i, "Mit fejlesztesz?", opciok, valasztott)


async def hirszerzes_allapot(i: discord.Interaction):
    await futtat(i, "hirszerzes status")


async def alattvalok(i: discord.Interaction):
    await futtat(i, "alattvalo lista")


async def egyezmenyek(i: discord.Interaction):
    await futtat(i, "diplomacia treaties")


# ---------------------------------------------------------------------------
# Általános parancs → kattintható folyamat
# ---------------------------------------------------------------------------
# Bármelyik slash-parancsot végig lehet vinni gombokkal: a választós és
# automatikus kiegészítéses paraméterek legördülő listát kapnak (egymás után),
# a szöveges, szám- és képparaméterek egy űrlapot. Kockázatos lépésnél a végén
# megerősítést kér.

_KIHAGY = "__kihagy__"
_KERES = "__keres__"


class _Proxy:
    """Az autocomplete-függvényeknek: a valódi interakció, de saját namespace-szel."""

    def __init__(self, inter: discord.Interaction, ertekek: Dict[str, Any], cmd=None):
        self._i = inter
        self.command = cmd
        self.namespace = SimpleNamespace(**{k: (v.value if isinstance(v, app_commands.Choice) else v)
                                            for k, v in ertekek.items()})

    def __getattr__(self, n):
        return getattr(self._i, n)


def _cimke(p) -> str:
    leiras = (p.description or "").strip()
    if leiras and leiras != "…" and len(leiras) <= 45:
        return leiras
    return p.display_name.replace("_", " ").capitalize()[:45]


class Folyam:
    def __init__(self, utvonal: str, cim: str, megerosit: bool = False, kerdez: tuple = (),
                 fix: Optional[Dict[str, Any]] = None, ar: str = ""):
        self.ar = ar
        self.utvonal = utvonal
        self.cim = cim
        self.megerosit = megerosit
        self.kerdez = set(kerdez)       # opcionális választós paraméterek, amiket mégis megkérdezünk
        self.ertekek: Dict[str, Any] = dict(fix or {})
        self.kihagyva: set = set()
        self.van_uzenet = False

    def _cmd(self, client) -> Optional[app_commands.Command]:
        return _parancs(client, self.utvonal)

    @staticmethod
    def _valasztos(p) -> bool:
        return bool(p.choices) or bool(p.autocomplete) or p.type == discord.AppCommandOptionType.boolean

    async def _ac(self, inter: discord.Interaction, cmd, p, keres: str) -> List[app_commands.Choice]:
        par = cmd._params.get(p.name)
        fn = getattr(par, "autocomplete", None)
        if fn is None:
            return []
        prox = _Proxy(inter, self.ertekek, cmd)
        try:
            if getattr(fn, "pass_command_binding", False):
                return list(await fn(cmd.binding, prox, keres))[:25]
            return list(await fn(prox, keres))[:25]
        except Exception:
            return []

    async def indit(self, inter: discord.Interaction) -> None:
        await self._lep(inter, uj=True)

    async def _valasz(self, inter: discord.Interaction, uj: bool, szoveg: str, view: Optional[discord.ui.View]):
        # Az első lépés új (csak neked látható) üzenet; a további lépések azt az üzenetet írják át.
        if self.van_uzenet and inter.type == discord.InteractionType.component:
            await inter.response.edit_message(content=szoveg, view=view)
        else:
            await inter.response.send_message(szoveg, view=view, ephemeral=True)
            self.van_uzenet = True

    async def _lep(self, inter: discord.Interaction, uj: bool = False, keres: Optional[str] = None,
                   keres_param: Optional[str] = None) -> None:
        cmd = self._cmd(inter.client)
        if cmd is None:
            return await inter.response.send_message("❌ Ez a művelet most nem érhető el.", ephemeral=True)

        for p in cmd.parameters:
            if p.name in self.ertekek or p.name in self.kihagyva or not self._valasztos(p):
                continue
            if not p.required and p.name not in self.kerdez:
                continue
            opciok: List[discord.SelectOption] = []
            if p.type == discord.AppCommandOptionType.boolean and not p.choices:
                opciok = [discord.SelectOption(label="Igen", value="1"), discord.SelectOption(label="Nem", value="0")]
            elif p.choices:
                opciok = [discord.SelectOption(label=c.name[:100], value=str(c.value)) for c in p.choices[:25]]
            else:
                talalat = await self._ac(inter, cmd, p, keres if keres_param == p.name else "")
                if not talalat and keres_param != p.name:
                    if not p.required:
                        self.kihagyva.add(p.name)
                        return await self._lep(inter, uj=uj)
                    return await self._valasz(inter, uj, f"**{self.cim}**: nincs mit választani ({_cimke(p).lower()}).", None)
                opciok = [discord.SelectOption(label=c.name[:100], value=str(c.value)[:100]) for c in talalat]
                if keres_param != p.name and len(talalat) >= 25:
                    opciok = opciok[:24] + [discord.SelectOption(label="🔎 Keresés név vagy kód alapján…", value=_KERES)]
                if not talalat and keres_param == p.name:
                    opciok = [discord.SelectOption(label="🔎 Nincs találat, új keresés…", value=_KERES)]
            if not p.required:
                opciok = [discord.SelectOption(label="(nem adom meg)", value=_KIHAGY)] + opciok[:24]
            return await self._valasz(inter, uj, f"**{self.cim}** · {_cimke(p)}",
                                      _FolyamValaszto(self, p, opciok[:25]))

        # szöveges / szám / kép paraméterek egy űrlapon
        szoveges = [p for p in cmd.parameters
                    if p.name not in self.ertekek and p.name not in self.kihagyva and not self._valasztos(p)
                    and p.type in (discord.AppCommandOptionType.string, discord.AppCommandOptionType.number,
                                   discord.AppCommandOptionType.integer, discord.AppCommandOptionType.attachment)]
        if szoveges:
            if inter.response.is_done():
                return
            return await inter.response.send_modal(_FolyamUrlap(self, szoveges[:5]))
        await self._vege(inter)

    async def _vege(self, inter: discord.Interaction) -> None:
        if self.megerosit:
            cmd = self._cmd(inter.client)
            leiras = (cmd.description or "").strip() if cmd else ""
            ar = f"\n{self.ar}" if self.ar else (f"\n_{leiras}_" if leiras else "")
            return await self._valasz(inter, False, f"**{self.cim}**: biztosan mehet?{ar}",
                                      Megerosites(lambda mi: futtat(mi, self.utvonal, **self.ertekek)))
        await futtat(inter, self.utvonal, **self.ertekek)


class _FolyamValaszto(discord.ui.View):
    def __init__(self, folyam: Folyam, p, opciok: List[discord.SelectOption]):
        super().__init__(timeout=300)
        self.folyam, self.p = folyam, p
        sel = discord.ui.Select(placeholder=_cimke(p)[:150], options=opciok)
        sel.callback = self._cb
        self.sel = sel
        self.add_item(sel)

    async def _cb(self, inter: discord.Interaction):
        v = self.sel.values[0]
        f, p = self.folyam, self.p
        if v == _KERES:
            async def k(mi: discord.Interaction, szoveg: str):
                await f._lep(mi, keres=szoveg.strip(), keres_param=p.name)
            return await inter.response.send_modal(SzamModal(f.cim, f"{_cimke(p)}: keresés", "név vagy kód", k))
        if v == _KIHAGY:
            f.kihagyva.add(p.name)
        elif p.type == discord.AppCommandOptionType.boolean and not p.choices:
            f.ertekek[p.name] = v == "1"
        elif p.choices:
            f.ertekek[p.name] = next(c for c in p.choices if str(c.value) == v)
        elif p.type == discord.AppCommandOptionType.integer:
            f.ertekek[p.name] = int(v)
        else:
            f.ertekek[p.name] = v
        await f._lep(inter)


class _FolyamUrlap(discord.ui.Modal):
    def __init__(self, folyam: Folyam, parameterek: list):
        super().__init__(title=folyam.cim[:45], timeout=600)
        self.folyam = folyam
        self.mezok = []
        for p in parameterek:
            if p.type == discord.AppCommandOptionType.attachment:
                comp = discord.ui.FileUpload(required=p.required, max_values=1)
                self.add_item(discord.ui.Label(text=_cimke(p), component=comp))
            else:
                hosszu = p.type == discord.AppCommandOptionType.string and p.name in (
                    "rp_order", "leiras", "description", "megjegyzes", "gm_summary", "reason")
                minta = {"number": "pl. 500M, 1,5 Mrd vagy 2.5", "integer": "egész szám"}.get(p.type.name, "")
                comp = discord.ui.TextInput(label=_cimke(p), required=p.required, placeholder=minta or None,
                                            style=discord.TextStyle.paragraph if hosszu else discord.TextStyle.short,
                                            max_length=1500 if hosszu else 200)
                self.add_item(comp)
            self.mezok.append((p, comp))

    async def on_submit(self, inter: discord.Interaction) -> None:
        f = self.folyam
        for p, comp in self.mezok:
            if isinstance(comp, discord.ui.FileUpload):
                if comp.values:
                    f.ertekek[p.name] = comp.values[0]
                elif p.required:
                    return await inter.response.send_message("❌ Tölts fel egy képet.", ephemeral=True)
                continue
            s = str(comp.value or "").strip()
            if not s:
                continue
            if p.type == discord.AppCommandOptionType.number:
                v = osszeg(s)
                if v is None:
                    return await inter.response.send_message(f"❌ Nem értem ezt a számot: `{s}`.", ephemeral=True)
                f.ertekek[p.name] = v
            elif p.type == discord.AppCommandOptionType.integer:
                v = osszeg(s)
                if v is None or v != int(v):
                    return await inter.response.send_message(f"❌ Egész számot adj meg: `{s}`.", ephemeral=True)
                f.ertekek[p.name] = int(v)
            else:
                f.ertekek[p.name] = s
        await f._vege(inter)


def P(utvonal: str, cim: str, megerosit: bool = False, kerdez: tuple = (), ar: str = "", **fix) -> Kezelo:
    """Gomb-kezelő, ami az adott parancsot kattintható lépésekben viszi végig (ar: a megerősítésnél kiírt költség)."""
    async def k(i: discord.Interaction):
        await Folyam(utvonal, cim, megerosit, kerdez, fix, ar).indit(i)
    return k


class _Almenu(discord.ui.View):
    def __init__(self, tetelek: List[tuple]):
        super().__init__(timeout=600)
        for n, (felirat, kezelo) in enumerate(tetelek[:25]):
            b = discord.ui.Button(label=felirat[:80], style=discord.ButtonStyle.secondary, row=n // 5)

            async def cb(inter: discord.Interaction, kezelo=kezelo):
                await kezelo(inter)
            b.callback = cb
            self.add_item(b)


def M(cim: str, tetelek: List[tuple]) -> Kezelo:
    """Gomb-kezelő, ami egy almenüt nyit további gombokkal (csak neked látszik)."""
    async def k(i: discord.Interaction):
        await i.response.send_message(f"**{cim}**", view=_Almenu(tetelek), ephemeral=True)
    return k


# ---------------------------------------------------------------------------
# Lapfülek gombjai (lapfülenként legfeljebb 15)
# ---------------------------------------------------------------------------

_PIAC = [
    ("Piac megnézése", P("trade piac", "Piac")),
    ("Hirdetés feladása", P("trade hirdet", "Hirdetés")),
    ("Hirdetés levétele", P("trade visszavon", "Hirdetés levétele")),
    ("Aktív szerződések", P("trade contracts", "Szerződések")),
]

MUVELETEK: Dict[str, List[tuple]] = {
    "overview": [
        ("👑 Vezető", P("orszag vezeto", "Az ország vezetője")),
        ("🏳️ Zászló", P("orszag zaszlo", "Új zászló")),
        ("👥 Népesség", M("Népesség", [
            ("Az ország népessége", P("orszag demographics", "Népesség")),
            ("Egy régió nemzetiségei", P("orszag state_demographics", "Régió népessége")),
        ])),
        ("🧾 Módosítók", P("orszag modifiers", "Módosítók")),
        ("🧮 Összehasonlítás", P("orszag compare", "Két ország összevetése")),
        ("🏆 Ranglista", P("ranglista", "Ranglista")),
        ("🌍 A világ", P("world_overview", "A világ")),
        ("🥇 Katonai erősorrend", P("military leaderboard", "Erősorrend")),
        ("🗓️ Kör és napló", M("Kör és napló", [
            ("Melyik kör van", P("kor info", "Kör")),
            ("Az ország naplója", P("kor history", "Napló")),
        ])),
        ("📚 Súgó", P("sugo", "Súgó")),
    ],
    "economy": [
        ("💸 Adókulcs", adokulcs), ("📊 Költségvetés", koltsegvetes), ("🏗️ Beruházás", beruhazas),
        ("⛏️ Bányafejlesztés", banya), ("🏆 Presztízs", presztizs),
        ("📦 Nyersanyagok", nyersanyagok), ("🏪 Nyersanyagpiac", M("Nyersanyagpiac", _PIAC)),
        ("🏭 Szektorok", P("economy sectors", "Szektorok")),
        ("🏦 Államadósság", P("economy debt", "Államadósság")),
        ("🪙 Jegybank", P("economy monetary", "Jegybank", kerdez=("osszeg",))),
        ("🥇 Aranytartalék", P("economy gold_reserve", "Aranytartalék")),
        ("📜 Jóvátétel", P("economy reparations", "Jóvátétel")),
        ("🤲 Külföldi segély", P("economy foreign_aid", "Külföldi segély", megerosit=True)),
        ("⚙️ Gazdasági rendszer", P("economy system", "Gazdasági rendszer", megerosit=True)),
        ("🌍 Világgazdaság", M("Világgazdaság", [
            ("Áttekintés és top 10", P("economy overview", "Világgazdaság")),
            ("Válság és infláció", P("economy crisis", "Válság")),
        ])),
    ],
    "military": [
        ("🏭 Hadiipar", hadiipar), ("🪖 Hadosztály felállítása", gyartas),
        ("💰 Fegyver eladása", P("military sell", "Fegyvereladás")),
        ("📋 Sorozás", sorozas),
        ("📐 Doktrína", doktrina), ("🏰 Erődítés", erodites),
        ("🎽 Felszereltség", P("military outfit", "Felszereltség", kerdez=("equipment_tier", "support_focus"))),
        ("⭐ Saját sablonok", M("Saját divíziósablonok", [
            ("Új sablon", P("military variant", "Új divíziósablon")),
            ("Sablon törlése", P("military variant_delete", "Sablon törlése", megerosit=True)),
        ])),
        ("🎖️ Alakulatok", M("Alakulatok", [
            ("Tartalékból frontra", P("military deploy", "Mozgósítás")),
            ("Frontról tartalékba", P("military reserve", "Tartalékba helyezés")),
            ("Eladás vagy leszerelés", P("military scrap", "Leszerelés", megerosit=True,
                                      ar="Eladás: az ár 25%-a visszajön pénzben. Leszerelés: a hadianyag fele visszakerül a raktárba.")),
            ("Ajándékozás más országnak", P("military transfer", "Fegyverszállítmány", megerosit=True)),
        ])),
        ("🗺️ Hadseregcsoportok", M("Hadseregcsoportok", [
            ("Lista", P("hadseregcsoport lista", "Hadseregcsoportok")),
            ("Új csoport", P("hadseregcsoport letrehoz", "Új hadseregcsoport")),
            ("Alakulat beosztása", P("hadseregcsoport beoszt", "Beosztás")),
            ("Alakulat kivonása", P("hadseregcsoport kivon", "Kivonás")),
            ("Kiküldés a frontra", P("hadseregcsoport kikuld", "Kiküldés")),
            ("Hazahívás", P("hadseregcsoport hazahiv", "Hazahívás")),
            ("Átnevezés", P("hadseregcsoport atnevez", "Átnevezés")),
            ("Feloszlatás", P("hadseregcsoport feloszlat", "Feloszlatás", megerosit=True)),
        ])),
        ("⚔️ Háború", M("Háború", [
            ("Háborúk állása", P("war status", "Háborúk")),
            ("Támadás", P("war attack", "Támadás", kerdez=("tactic",))),
            ("RP-parancs a csatához", P("war battle_rp", "Hadműveleti RP")),
            ("Szövetséges behívása", P("war call_ally", "Szövetséges behívása")),
            ("Békeajánlat", P("war offer_peace", "Békeajánlat", megerosit=True)),
            ("Békekonferencia", P("war conference", "Békekonferencia")),
            ("Megadás", P("war surrender", "Megadás")),
            ("Hadüzenet", P("war declare", "Hadüzenet", megerosit=True)),
            ("Ellenállás (megszállt ország)", P("ellenallas", "Ellenállás", megerosit=True)),
        ])),
        ("🗂️ Haditerv", P("military warplan", "Titkos haditerv")),
        ("🔓 Újrafegyverkezés", P("military rearm", "Újrafegyverkezés", megerosit=True)),
        ("📋 Hadsereg állapota", P("military status", "Hadsereg")),
        ("📖 Eszközkatalógus", katalogus),
    ],
    "research": [
        ("🔬 Új kutatás", kutatas_inditas), ("🎯 Kutatási fókusz", kutatas_fokusz),
        ("⏹️ Kutatás leállítása", kutatas_leallitas),
        ("📜 Licencvásárlás", P("research license", "Licenc", megerosit=True)),
        ("🌳 Kutatási fa", P("research tree", "Kutatási fa")),
        ("📊 Kutatások állása", P("research status", "Kutatások")),
    ],
    "politics": [
        ("📜 Vészrendelet", rendelet), ("🗂️ Belügyek", belugy_lista),
        ("🏛️ Belpolitika", P("belpolitika info", "Belpolitika")),
        ("🔁 Államforma-váltás", P("belpolitika reform", "Államforma-váltás", megerosit=True, ar="Ára 80 PP és −8% stabilitás.")),
        ("🗳️ Választás", M("Választás", [
            ("Pártok és parlament", P("valasztas info", "Pártok")),
            ("Mi mozgatja a választókat", P("valasztas tenyezok", "Tényezők")),
            ("Eredmények", P("valasztas eredmenyek", "Eredmények")),
            ("Kampány finanszírozása", P("valasztas kampany", "Kampány")),
            ("Új párt alapítása", P("valasztas part_alapitas", "Pártalapítás", megerosit=True)),
            ("Előrehozott választás", P("valasztas elorehozott", "Előrehozott választás", megerosit=True)),
            ("USA: elnökválasztás állása", P("valasztas elnok_allas", "Elnökválasztás")),
            ("USA: elnökjelölt", P("valasztas elnokjelolt", "Elnökjelölt", kerdez=("bazis",))),
            ("USA: harmadik jelölt visszalép", P("valasztas harmadik_visszalep", "Visszalépés", megerosit=True)),
        ])),
    ],
    "diplomacy": [
        ("🕵️ Kémakció", P("hirszerzes spy", "Kémakció")),
        ("📈 Hírszerzés fejlesztése", hirszerzes_fejlesztes),
        ("🛰️ Hírszerzés állapota", hirszerzes_allapot),
        ("🤝 Egyezmények", M("Egyezmények", [
            ("Aktív egyezmények", P("diplomacia treaties", "Egyezmények")),
            ("Egyezmény ajánlása", P("diplomacia propose", "Egyezmény ajánlása")),
            ("Egyezmény felmondása", P("diplomacia cancel", "Felmondás", megerosit=True)),
        ])),
        ("💰 Átutalás", P("diplomacia transfer", "Átutalás", megerosit=True)),
        ("📦 Nyersanyag-szerződések", M("Nyersanyag-szerződések", [
            *_PIAC,
            ("Szállítás ajánlása", P("trade offer", "Szállítási ajánlat")),
            ("Szerződés felmondása", P("trade cancel", "Felmondás", megerosit=True)),
        ])),
        ("🔗 Alattvalók", M("Alattvalók", [
            ("Alattvalók és úr", P("alattvalo lista", "Alattvalók")),
            ("Befolyás / autonómia", P("alattvalo befolyas", "Alattvalói befolyás", megerosit=True)),
            ("Adó beállítása", P("alattvalo ado", "Alattvalói adó")),
            ("Bekebelezés", P("alattvalo annektal", "Bekebelezés")),
            ("Szabadon engedés", P("alattvalo felszabadit", "Szabadon engedés", megerosit=True)),
            ("Függetlenedés", P("alattvalo fuggetlenseg", "Függetlenedés", megerosit=True)),
        ])),
        ("🕊️ Népszövetség", M("Népszövetség", [
            ("Tagok, Tanács, szankciók", P("nepszovetseg info", "Népszövetség")),
            ("Folyó ügyek", P("nepszovetseg ugyek", "Ügyek")),
            ("Panasz a Tanácsnál", P("nepszovetseg panasz", "Panasz")),
            ("Szankció javaslata", P("nepszovetseg szankcio", "Szankció")),
            ("Kölcsön kérése", P("nepszovetseg kolcson", "Kölcsön")),
            ("Felvétel", P("nepszovetseg felvetel", "Felvétel")),
            ("Tanácstag választása", P("nepszovetseg tanacstag", "Tanácstag")),
            ("Népszavazás", P("nepszovetseg nepszavazas", "Népszavazás")),
            ("Egyéb határozat", P("nepszovetseg hatarozat", "Határozat")),
            ("Kilépés", P("nepszovetseg kilep", "Kilépés", megerosit=True, ar="A kilépés −3% stabilitás.")),
        ])),
        ("🏛️ Szervezetek", M("Nemzetközi szervezetek", [
            ("Lista", P("szervezet lista", "Szervezetek")),
            ("Egy szervezet adatai", P("szervezet info", "Szervezet")),
            ("Alapítás", P("szervezet alapit", "Szervezet alapítása", megerosit=True, ar="Az alapítás 2 500 a kincstárból, ez lesz a közös kassza induló tőkéje.")),
            ("Meghívás", P("szervezet meghiv", "Meghívás")),
            ("Befizetés", P("szervezet befizetes", "Befizetés", megerosit=True)),
            ("Határozati javaslat", P("szervezet hatarozat", "Határozat")),
            ("Kilépés", P("szervezet kilep", "Kilépés", megerosit=True)),
        ])),
    ],
}


class MuveletGomb(discord.ui.DynamicItem[discord.ui.Button],
                  template=r"dact:(?P<tab>[a-z]+):(?P<n>\d+):(?P<uid>\d+)"):
    """Az áttekintő műveleti gombja. Az azonosítóban benne van a fül, a sorszám és a tulajdonos,
    így a bot újraindítása vagy a panel lejárta után is működik."""

    def __init__(self, tab: str, n: int, tulaj_id: int, felirat: Optional[str] = None, sor: Optional[int] = None):
        if felirat is None:
            felirat = MUVELETEK.get(tab, [("?", None)] * (n + 1))[n][0] if n < len(MUVELETEK.get(tab, [])) else "?"
        super().__init__(discord.ui.Button(label=felirat, style=discord.ButtonStyle.success,
                                           row=2 + n // 5 if sor is None else sor,
                                           custom_id=f"dact:{tab}:{n}:{tulaj_id}"))
        self.tab, self.n, self.tulaj_id, self.felirat = tab, n, tulaj_id, felirat

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match):
        return cls(match["tab"], int(match["n"]), int(match["uid"]), item.label, item.row)

    def _kezelo(self) -> Optional[Kezelo]:
        tetelek = MUVELETEK.get(self.tab, [])
        if self.n < len(tetelek) and tetelek[self.n][0] == self.felirat:
            return tetelek[self.n][1]
        # a gombok sorrendje egy frissítés óta változhatott: felirat alapján keressük
        return next((k for f, k in tetelek if f == self.felirat), None)

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.tulaj_id:
            return await interaction.response.send_message(
                "❌ Ezek a gombok csak az ország vezetőjének működnek. Saját felületet az `/attekintes` nyit.",
                ephemeral=True)
        kezelo = self._kezelo()
        if kezelo is None:
            return await interaction.response.send_message(
                "Ez a gomb már nincs meg, a bot frissült közben. Nyomd meg a 🔄 Frissítés gombot.", ephemeral=True)
        await kezelo(interaction)


def muvelet_gombok(tab: str, tulaj_id: int) -> List[MuveletGomb]:
    return [MuveletGomb(tab, n, tulaj_id, felirat) for n, (felirat, _) in enumerate(MUVELETEK.get(tab, [])[:15])]

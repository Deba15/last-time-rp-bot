"""Katalógus-csatorna: minden ár, hatás és következmény egy helyen, a bot élő számaiból.

A GM kijelöl egy csatornát (/katalogus beallit). A bot oda kiteszi a katalógust, és
indításkor magától frissíti, ha a számok közben megváltoztak (a régi üzeneteit törli).
A beállítást a data/katalogus_csatorna.json tárolja, a játék adatbázisához nem nyúl.
"""
import asyncio
import hashlib
import json
import logging
from pathlib import Path
from typing import List

import discord
from discord import app_commands
from discord.ext import commands

from utils.permissions import gm_only

log = logging.getLogger(__name__)
BEALLITAS = Path("data/katalogus_csatorna.json")
SZIN = 0x8a6d3b


def _pct(v: float, d: int = 1) -> str:
    s = f"{v:.{d}f}".replace(".", ",")
    if "," in s:
        s = s.rstrip("0").rstrip(",")
    return s + "%"


def _penz(v: float) -> str:
    if v >= 1e9:
        return f"{v / 1e9:.2f}".rstrip("0").rstrip(".").replace(".", ",") + " Mrd"
    return f"{v / 1e6:.1f}".rstrip("0").rstrip(".").replace(".", ",") + " millió"


def _beruhazas_hatas(arany: float, egyutthato: float) -> float:
    return (arany ** 0.75) * egyutthato


def build_catalog_embeds() -> List[discord.Embed]:
    from simulation.constants import OPTIMAL_TAX_RATES, DEBT_INTEREST_RATE
    from cogs.military import (
        UNIT_CATALOG, SOROZASI_TORVENYEK, sorozas_buntetes, DOCTRINE_LABELS, EQUIPMENT_TIERS,
    )
    from cogs.trade import RESOURCE_META
    from cogs.economy_actions import PRESTIGE_SPECS
    from cogs.subjects import ANNEX_MAX_AUTONOMY, ANNEX_PP_COST, ANNEX_STABILITY_COST
    from simulation.subjects import CONTROL_DEP_CAP, CONTROL_DURATION, DEFAULT_TRIBUTE, MAX_TRIBUTE

    E: List[discord.Embed] = []

    # 0. Bevezető
    E.append(discord.Embed(
        title="Last Time — katalógus",
        color=SZIN,
        description=(
            "Mi mennyibe kerül, mit ad, és mi lesz, ha nem törődsz vele. A számokat a bot a saját "
            "beállításaiból veszi, és ha módosítunk valamin, ez a csatorna magától frissül.\n\n"
            "Egy kör egy év. A bevétel, a kiadás és a növekedés a kör zárásakor számolódik el. "
            "A legtöbb ár a GDP-d százaléka, vagyis kis és nagy országnak arányosan ugyanannyi.\n\n"
            "A legtöbb dolgot az `/attekintes` gombjaival intézheted. A címekben azt látod, melyik "
            "lapfülön, melyik gomb alatt van."
        ),
    ))

    # 1. Adó és kincstár
    rendszer = {"free_market": "szabadpiacnál", "hybrid": "vegyes gazdaságnál", "planned": "tervgazdaságnál"}
    opt = ", ".join(f"{rendszer.get(k, k)} {_pct(v * 100, 0)}" for k, v in OPTIMAL_TAX_RATES.items())
    e = discord.Embed(title="💰 Adó és kincstár (Gazdaság → Adókulcs)", color=SZIN)
    e.add_field(name="Melyik adókulcs a jó", inline=False, value=(
        f"Az ideális kulcs {opt}.\n"
        "Minden százalékpont eltérés 1,8%-kal lassítja a növekedést, akár felfelé, akár lefelé térsz el "
        "(legfeljebb 55%-kal). Vegyes gazdaságban a 25%-os adó tehát 18%-kal lassabb növekedést jelent. "
        "Ha 5 pontnál jobban túladóztatsz, a szektorok is lassulnak."))
    e.add_field(name="Mennyi pénz maradjon a kincstárban", inline=False, value=(
        "A GDP 10–25%-a elég. Ami 25% fölött van, annak évente a 20%-a elfolyik, és ha közben 30%-nál "
        "magasabb az adó, a stabilitás is csökken 1,5%-kal. 50% fölött még évi 3% kezelési költség is jön.\n"
        "Kevés pénzzel sincs baj, amíg a kör nem zárul mínuszban."))
    e.add_field(name="Ha elfogy a pénz", inline=False, value=(
        "Ha a kör mínuszos és a kincstár is kiürül, minden körben −0,05 infrastruktúra, −2% stabilitás és "
        "−0,5 pont írástudás a vége. "
        f"A mínuszba csúszott kincstárból államadósság lesz, évi {_pct(DEBT_INTEREST_RATE * 100)} kamattal. "
        "Pénznyomtatással (`/economy monetary`) ki lehet fizetni a hiányt, de abból infláció lesz."))
    E.append(e)

    # 2. Költségvetés
    e = discord.Embed(title="📊 Költségvetés (Gazdaság → Költségvetés)", color=SZIN, description=(
        "Azt állítod be, hogy a GDP hány százalékát költöd évente egy-egy területre. Mindegyiknek van "
        "kötelező minimuma; ha kevesebbet adsz, a bot pótolja és szól. A minimum fölötti rész fejleszt."))
    e.add_field(name="Mit kapsz a minimum fölötti pénzért", inline=False, value=(
        "Oktatás: minden plusz GDP-százalék évi +0,35 pont írástudás, és több kutatási pont.\n"
        "Infrastruktúra: minden plusz GDP-százalék évi +0,035 szint.\n"
        "Egészségügy: nő a stabilitás.\n"
        "Jólét: 2% fölött csökken a korrupció és nő a stabilitás. 2% alatt évente +1% korrupció és −1% stabilitás.\n"
        "Kutatás: több kutatási pont.\n"
        "Hadügy: ebből megy a hadsereg fenntartása. Ha marad belőle, nő a hadsereg lojalitása és "
        "tapasztalata; ha nem elég, a bot a kincstárból pótolja."))
    E.append(e)

    # 3. Beruházás
    pelda = lambda c: ", ".join(f"{a}%-nyi → +{_beruhazas_hatas(a / 100, c):.2f}".replace(".", ",") for a in (1, 3, 5))
    e = discord.Embed(title="🏗️ Beruházás (Gazdaság → Beruházás)", color=SZIN, description=(
        "Egyszeri költés a kincstárból. Körönként az építési kapacitásodig megy normál áron. "
        "A kapacitás a GDP 15%-a, plusz infrastruktúra-szintenként 2%, plusz az ipar GDP-arányának negyede.\n"
        "E fölött drágul: a kapacitás másfélszereséig 2,2-szeres, kétszereséig 3,5-szörös, utána ötszörös "
        "az ár, és inflációt is okoz. A bányafejlesztés ugyanebből a kapacitásból megy."))
    e.add_field(name="Technológia és infrastruktúra (max 10. szint)", inline=False, value=(
        f"A GDP {pelda(3.5)} szint. Körönként legfeljebb +0,8, akárhány részletben fizeted be.\n"
        "A technológia termelékenyebb gazdaságot, gyorsabb növekedést és kutatást ad, és kell az újabb "
        "fegyverekhez meg bányákhoz. Az infrastruktúra emeli a GDP-plafont, gyorsítja a növekedést, nagyobb "
        "építési kapacitást ad, és szintenként 1,5%-kal (max 15%) olcsóbb tőle a hadigyártás."))
    e.add_field(name="Oktatás (írástudás, max 100%)", inline=False, value=(
        f"A GDP {pelda(35)} százalékpont. Körönként legfeljebb +8.\n"
        "Az írástudás a technológiával együtt adja a termelékenységet, és gyorsítja a kutatást."))
    e.add_field(name="Szektor (ipar, hadiipar, mezőgazdaság, energia, bányászat)", inline=False, value=(
        "A befektetett pénz 85%-a rögtön termelés lesz, és a szektor hatékonysága is nő egy kicsit "
        "(körönként legfeljebb 6 ponttal). Az ipar és a hadiipar az építési kapacitást is növeli. Hosszú távon "
        "többnyire a technológia, az oktatás és az infrastruktúra hoz többet."))
    E.append(e)

    # 4. Nyersanyagok
    e = discord.Embed(title="⛏️ Nyersanyagok (Gazdaság → Nyersanyagok, Bányafejlesztés)", color=SZIN)
    e.add_field(name="Mire jók", inline=False, value=(
        "Együtt legfeljebb 45%-kal emelik a lehetséges GDP-t; minél több van, annál kevesebbet ad a "
        "következő egység. A szektoroknak legfeljebb 30% pluszt adnak: az iparnak acél, olaj és alumínium, "
        "a hadiiparnak acél, volfrám és króm, az energiának olaj kell.\n"
        "A fegyverek gyártásához is kellenek, lásd az egységeknél. Olajhiánynál a páncélos, légi és "
        "tengeri egységek fenntartása legfeljebb 30%-kal drágul, 50% fölötti hiánynál gyengébbek is "
        "lesznek (legfeljebb 20%-kal)."))
    from simulation import szukseglet as szk
    e.add_field(name="Mennyi kell", inline=False, value=(
        "1 milliárd ipari és hadiipari termeléshez körönként: "
        + ", ".join(f"{RESOURCE_META[r]['short'].lower()} {v:g}".replace(".", ",") for r, v in szk.IPAR.items())
        + ". A hadsereg a felszerelése szerint kér még.\n"
        "Hiánynál lassul a GDP-növekedés. Teljes hiánynál évente ennyi ponttal: "
        + ", ".join(f"{RESOURCE_META[r]['short'].lower()} {v * 100:.2f}".replace(".", ",") for r, v in szk.NOVEKEDES.items())
        + ". Az első hiányos körzárás csak figyelmeztetés, a másodiknál a fele, utána a teljes levonás él.\n"
        "Gumi, volfrám és króm hiányánál azok az alakulatok is gyengülnek, amelyeknek a felszerelésében benne "
        f"van: nyersanyagonként legfeljebb {_pct(szk.HARCERTEK['rubber'] * 100, 0)}-kal, ugyanígy fokozatosan. "
        "A gumi a gépesített, páncélos és repülős alakulatoknak kell, a volfrám a közepes és nehéz páncélosoknak, "
        "a nehéztüzérségnek és a páncéltörőknek, a króm a nehéz páncélosoknak, a bombázóknak és a nagyobb hajóknak."))
    sorok = ", ".join(f"{m['short'].lower()} +{m['yield_per_level']:g}" for m in RESOURCE_META.values())
    e.add_field(name="Honnan szerezhetsz", inline=False, value=(
        "A piacról (`/trade piac`): válassz egy hirdetést, vagy adj fel sajátot (`/trade hirdet`). Egy "
        "adott országnak a `/trade offer` szól. A vám 6%, kereskedelmi egyezménnyel 3%. Ha felmondod, "
        "−2% stabilitás. Ha a vevő nem tud fizetni, a szerződés megszűnik. Hadban álló felek közt szünetel.\n"
        "Bányafejlesztéssel: az első szint a GDP 1,2%-a, minden további 1,55-ször drágább. "
        f"Szintenként ennyit ad körönként: {sorok}. Lelőhely nélkül 60%-kal drágább, csak 60%-ot hoz, "
        "és csak az 5. szintig mehet (lelőhellyel a 10.-ig)."))
    E.append(e)

    # Hadiipar és hadianyag
    from simulation import hadiipar as hi
    e = discord.Embed(title="🏭 Hadiipar és hadianyag (Hadsereg → Hadiipar)", color=0x5a1f1b)
    e.add_field(name="Hogyan lesz hadosztály", inline=False, value=(
        "Egy hadosztályhoz három dolog kell: hadianyag a raktárból, emberállomány és kiképzési költség. "
        "A hadianyagot a hadiipar gyártja minden körzáráskor. Kész egységet venni nem lehet, "
        "minden alakulat a saját hadiiparból lesz."))
    e.add_field(name="Gyártási keret", inline=False, value=(
        f"Körönként a hadiipar szektor termelésének {_pct(hi.KERET_SZORZO * 100, 0)}-a, a szektor hatékonyságával "
        "szorozva. Hadiipari beruházással és ipari kutatásokkal (szerszámgépek, futószalag) nő. "
        "A keretet százalékosan osztod el öt gyártósor között; amit nem osztasz ki, az kárba vész."))
    e.add_field(name="A hadianyag fajtái", inline=False, value="\n".join(
        f"{hi.TIPUSOK[t][1]} {hi.TIPUSOK[t][0]}: {'tonnája' if t == 'hajo' else 'darabja'} "
        f"{_penz(hi.TIPUSOK[t][2])}, {hi.nyersanyag_kiiras(t)}"
        + (" (csak tengerparttal)" if t == "hajo" else "") for t in hi.SORREND))
    e.add_field(name="Nyersanyag és pénz", inline=False, value=(
        "A körönkénti acél és alumínium plafon: nem fogy el véglegesen, de egy körben a sorok nem használhatnak "
        "többet, mint amennyid van. Ha többet kérnének, arányosan kevesebbet gyártanak. A gyártás ára körzáráskor "
        "a kincstárból megy; ha nincs rá elég pénz, kevesebb készül. Leszereléskor a hadianyag fele visszajön."))
    E.append(e)

    # 5–9. Egységek haderőnemenként
    kategoriak = {}
    for code, sp in UNIT_CATALOG.items():
        kategoriak.setdefault(sp.get("category", "Egyéb"), []).append((code, sp))
    for kat, egysegek in kategoriak.items():
        e = discord.Embed(title=f"⚔️ {kat} (Hadsereg → Hadosztály felállítása)", color=0x5a1f1b)
        for code, sp in egysegek[:24]:
            jel = (" Békeszerződés tilthatja." if sp.get("banned_by_treaty") else "") + \
                  (" Kikötő kell hozzá." if sp.get("coastal_required") else "")
            fo = f"{sp['manpower']:,}".replace(",", "\u202f")
            tech = f"{sp['min_tech']:g}".replace(".", ",")
            e.add_field(name=f"{sp['name']}", inline=False, value=(
                f"{sp.get('role', '')}.{jel}\n"
                f"Kell hozzá: {hi.igeny_szoveg(hi.egyseg_igeny(code, sp))}, {fo} fő és "
                f"{_penz(hi.kikepzesi_koltseg(sp, 1.0, code))} felállítási költség (kiképzés, ellátás; {sp['train_rounds']} kör).\n"
                f"Fenntartása {_penz(sp['upkeep'])} körönként. Erő {sp['power']:g}, technológia {tech}."))
        e.set_footer(text=(
            "Amíg tart a kiképzés, az egység 45%-os erővel harcol. "
            "Elit felszereltséggel és saját sablonnal több hadianyag kell; a kiképzést az infrastruktúra olcsóbbítja."))
        E.append(e)

    # 10. Hadsereg-beállítások
    e = discord.Embed(title="🎖️ A hadsereg beállításai (Hadsereg fül)", color=0x5a1f1b)
    e.add_field(name="Sorozási törvény (Sorozás)", inline=False, value="\n".join(
        f"{nev} ({_pct(pct)}): " + ("nincs hátránya" if sorozas_buntetes(pct) == 0
                                    else f"−{_pct(sorozas_buntetes(pct))} növekedés évente")
        for pct, nev in SOROZASI_TORVENYEK) + "\nA lakosság ennyi százalékát hívhatod be. Maga a törvény ingyenes, az egységekért fizetsz.")
    e.add_field(name="Doktrína (Doktrína, ingyenes)", inline=False,
                value="\n".join(DOCTRINE_LABELS.values()))
    e.add_field(name="Felszereltség (`/military outfit`)", inline=False,
                value="\n".join(t["label"] for t in EQUIPMENT_TIERS.values()))
    e.add_field(name="Erődítés (Erődítés, max 10. szint)", inline=False, value=(
        "A GDP 1,5%-a (legalább 50 millió), szorozva azzal, hányadik szintet építed. Szintenként évi "
        "fenntartás is jár hozzá: a GDP 0,15%-a. Védekezésnél segít."))
    E.append(e)

    # 11. Hírszerzés, presztízs, alattvalók
    e = discord.Embed(title="🕵️ Hírszerzés, presztízs, alattvalók", color=SZIN)
    e.add_field(name="Hírszerzés (Diplomácia → Hírszerzés fejlesztése, Kémakció)", inline=False, value=(
        "Egy szint 1 millió × 1,06 a szint hatványán. Az 1-esről a 30-asra kb. 78 millió, az 50-esre kb. "
        "290 millió. A maximum 100. Az elhárítás a mások kémei ellen véd.\n"
        "Egy kémakció a GDP 0,5%-ába kerül, és becsült GDP-t, kincstárat, stabilitást és technológiát hoz. "
        "Ugyanarra az országra 3 körig nem küldhetsz újat. Az esély 45%, plusz 0,8% minden szintért, amivel "
        "a hírszerzésed az ő elhárításuk fölött van. Ha lebukik, −3% stabilitás."))
    neve = {"world_expo": "Világkiállítás vagy olimpia", "monuments": "Monumentális középületek",
            "propaganda": "Állami rádió- és filmpropaganda", "expedition": "Nemzeti expedíció"}
    hatas = {"TRADE": "kereskedelmi bevétel", "TAX_EFFICIENCY": "adóbeszedés", "TECH_RESEARCH": "kutatás"}
    e.add_field(name="Presztízsprojekt (Gazdaság → Presztízs)", inline=False, value="\n".join(
        f"{neve[k]}: a GDP {_pct(v[1] * 100)}-a (legalább {_penz(v[0])}). +{_pct(v[2] * 100, 0)} stabilitás, "
        f"{v[6]} körig +{_pct(v[5] * 100, 0)} {hatas[v[4]]}, +{v[7]:.0f} PP"
        + (f", {_pct(v[3] * 100)} korrupció" if v[3] else "") + "."
        for k, v in PRESTIGE_SPECS.items()))
    e.add_field(name="Alattvalók (Diplomácia → Alattvalók)", inline=False, value=(
        f"Az alattvaló az adóbevétele egy részét fizeti neked: a gyarmat alapból {_pct(DEFAULT_TRIBUTE['colony'] * 100, 0)}-ot, "
        f"a báb {_pct(DEFAULT_TRIBUTE['puppet'] * 100, 0)}-ot, legfeljebb {_pct(MAX_TRIBUTE * 100, 0)}-ot.\n"
        "Az autonómiája évente nő. Gyorsabban nő, ha magas az adó, ha te instabil vagy vagy háborúzol, és ha "
        "a gazdasága a tiédhez képest nagy. 100-nál békésen kiválhat, előtte csak háborúval.\n"
        f"Bábállamot bekebelezhetsz (`/alattvalo annektal`), ha az autonómiája legfeljebb {ANNEX_MAX_AUTONOMY:.0f}. "
        f"Ára {ANNEX_PP_COST:.0f} PP és −{_pct(ANNEX_STABILITY_COST * 100, 0)} stabilitás.\n"
        f"A függőség (0–100) visszahúzza az autonómia növekedését; a `/alattvalo befolyas` paranccsal "
        f"befektetéssel vagy szorosítással csökkentheted az autonómiát és {CONTROL_DURATION} körre növelheted a függőséget "
        f"(legfeljebb +{CONTROL_DEP_CAP:.0f} bónuszig)."))
    E.append(e)

    # 12. Ha elhanyagolod
    E.append(discord.Embed(title="⚠️ Mi lesz, ha nem törődsz vele", color=0x9c2b23, description=(
        "Ha az adó messze van az ideálistól, lassabban nő a gazdaság: pontonként 1,8%-kal.\n"
        "Ha túl sok pénz áll a kincstárban, a GDP 25%-a fölötti rész ötöde évente elfolyik.\n"
        "Ha a kör mínuszos és a kincstár is üres, romlik az infrastruktúra, a stabilitás és az írástudás.\n"
        "Ha 2% alatt van a jóléti kiadás, nő a korrupció és esik a stabilitás.\n"
        "Ha nem fejleszted a technológiát és az oktatást, a GDP elér egy plafont, és ott megáll.\n"
        "Ha nincs olaj, drágább és gyengébb lesz a flotta, a légierő és a páncélos.\n"
        "Ha a hadügyi keret nem fedezi a hadsereget, a hiány a kincstárból megy. Mínuszos kincstárnál "
        "esik a lojalitás, nagy hiánynál egységek kerülnek tartalékba és erődszint vész el.\n"
        "Ha 5% fölött sorozol, lassabb a gazdaság.\n"
        "Ha magas a gyarmati adó, gyorsabban nő az alattvaló autonómiája, és előbb-utóbb kiválik."
    )))
    return E


def _hash(embeds: List[discord.Embed]) -> str:
    return hashlib.sha1(json.dumps([e.to_dict() for e in embeds], sort_keys=True, ensure_ascii=False)
                        .encode("utf-8")).hexdigest()


def _load() -> dict:
    try:
        return json.loads(BEALLITAS.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(d: dict) -> None:
    BEALLITAS.parent.mkdir(parents=True, exist_ok=True)
    BEALLITAS.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")


async def publish(bot: commands.Bot, channel: discord.abc.Messageable, force: bool = False) -> int:
    """Kiteszi (vagy frissíti) a katalógust. Csak a saját korábbi katalógusüzeneteit törli."""
    embeds = build_catalog_embeds()
    h = _hash(embeds)
    cfg = _load()
    if not force and cfg.get("channel_id") == channel.id and cfg.get("hash") == h:
        return 0
    for mid in cfg.get("message_ids", []) if cfg.get("channel_id") == channel.id else []:
        try:
            msg = await channel.fetch_message(mid)
            await msg.delete()
        except Exception:
            pass
    ids = []
    for i in range(0, len(embeds), 3):
        msg = await channel.send(embeds=embeds[i:i + 3])
        ids.append(msg.id)
    _save({"channel_id": channel.id, "hash": h, "message_ids": ids})
    return len(embeds)


class KatalogusCog(commands.GroupCog, group_name="katalogus",
                   description="Katalógus-csatorna: árak, hatások, következmények"):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._started = False

    @commands.Cog.listener()
    async def on_ready(self):
        if self._started:
            return
        self._started = True
        cfg = _load()
        if not cfg.get("channel_id"):
            return
        await asyncio.sleep(5)
        try:
            ch = self.bot.get_channel(cfg["channel_id"]) or await self.bot.fetch_channel(cfg["channel_id"])
            n = await publish(self.bot, ch)
            if n:
                log.info("Katalógus frissítve (%s embed).", n)
        except Exception as exc:
            log.warning("Katalógus frissítése nem sikerült: %s", exc)

    @app_commands.command(name="beallit", description="[GM] Katalógus-csatorna kijelölése és a katalógus kitétele")
    @gm_only()
    async def beallit(self, interaction: discord.Interaction, csatorna: discord.TextChannel):
        await interaction.response.defer(ephemeral=True)
        try:
            n = await publish(self.bot, csatorna, force=True)
        except discord.Forbidden:
            return await interaction.followup.send(
                f"❌ Nincs jogom írni a {csatorna.mention} csatornába (Üzenetek küldése, Beágyazott linkek).",
                ephemeral=True)
        await interaction.followup.send(
            f"✅ A katalógus kikerült ide: {csatorna.mention} ({n} rész). A bot indításkor magától frissíti, "
            f"ha a számok változnak.", ephemeral=True)

    @app_commands.command(name="frissit", description="[GM] A katalógus újraküldése a kijelölt csatornába")
    @gm_only()
    async def frissit(self, interaction: discord.Interaction):
        cfg = _load()
        if not cfg.get("channel_id"):
            return await interaction.response.send_message(
                "❌ Még nincs katalógus-csatorna. Előbb: `/katalogus beallit`.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        ch = self.bot.get_channel(cfg["channel_id"]) or await self.bot.fetch_channel(cfg["channel_id"])
        n = await publish(self.bot, ch, force=True)
        await interaction.followup.send(f"✅ Katalógus újraküldve ({n} rész).", ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(KatalogusCog(bot))

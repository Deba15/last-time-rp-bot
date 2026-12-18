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
        EMERGENCY_BUY_COST_MULT,
    )
    from cogs.trade import RESOURCE_META
    from cogs.economy_actions import PRESTIGE_SPECS
    from cogs.subjects import ANNEX_MAX_AUTONOMY, ANNEX_PP_COST, ANNEX_STABILITY_COST
    from simulation.subjects import DEFAULT_TRIBUTE, MAX_TRIBUTE

    E: List[discord.Embed] = []

    # 0. Bevezető
    e = discord.Embed(
        title="📖 Last Time — katalógus",
        color=SZIN,
        description=(
            "Itt minden megtalálható, amire pénzt költhetsz: **mennyibe kerül, mit ad, és mi történik, "
            "ha nem foglalkozol vele**. A számokat a bot a saját beállításaiból írja ki, és ha változnak, "
            "ez a csatorna magától frissül.\n\n"
            "• **1 kör = 1 év.** A bevétel, a kiadás és a növekedés a kör zárásakor számolódik el.\n"
            "• A legtöbb ár **a GDP-d százaléka**, így egy kis és egy nagy országnak arányosan ugyanannyiba kerül.\n"
            "• A parancsok mellett zárójelben látod, hol találod a játékban."
        ),
    )
    E.append(e)

    # 1. Adó és kincstár
    rendszer = {"free_market": "Szabadpiac", "hybrid": "Vegyes gazdaság", "planned": "Tervgazdaság"}
    opt = " · ".join(f"{rendszer.get(k, k)}: **{_pct(v * 100, 0)}**" for k, v in OPTIMAL_TAX_RATES.items())
    e = discord.Embed(title="💰 Adó és kincstár (`/economy tax`)", color=SZIN)
    e.add_field(name="Az ideális adókulcs gazdasági rendszerenként", inline=False, value=(
        f"{opt}\n"
        "Minden százalékpont eltérés az ideálistól (felfelé **és** lefelé is) **1,8%-kal** gyengíti a "
        "növekedést, legfeljebb 55%-kal. Példa: vegyes gazdaságban 25%-os adó = 10 pont eltérés = "
        "18%-kal lassabb növekedés. 5 pontnál nagyobb túladóztatás a szektorokat is lassítja."))
    e.add_field(name="Mennyi pénz legyen a kincstárban", inline=False, value=(
        "• **A GDP 10–25%-a** a jó sáv.\n"
        "• **25% fölött** a többlet 20%-a évente elfolyik. Ha közben 30%-nál magasabb az adó, "
        "még −1,5% stabilitás is jár érte.\n"
        "• **50% fölött** további évi 3% kezelési költség.\n"
        "• Az alacsony kincstár önmagában nem baj, amíg a kör egyenlege pozitív."))
    e.add_field(name="Ha elfogy a pénz", inline=False, value=(
        "• **Deficit + üres kincstár:** −0,05 infrastruktúra, −2% stabilitás, −0,5 pont írástudás körönként.\n"
        f"• **Mínuszba ment kincstár:** államadósság lesz belőle, évi **{_pct(DEBT_INTEREST_RATE * 100)}** kamattal.\n"
        "• **Pénznyomtatás** (`/economy monetary`): kifizeti a hiányt, de inflációt okoz."))
    E.append(e)

    # 2. Költségvetés
    e = discord.Embed(title="📊 Költségvetés (`/economy budget_set`)", color=SZIN, description=(
        "A költségvetés a GDP százalékában adja meg, mire költesz évente. Minden tételnek van egy "
        "**kötelező minimuma**: ha kevesebbet adsz, a bot automatikusan pótolja (és szól). "
        "Ami a minimum fölött van, az fejleszt."))
    e.add_field(name="Mit ad a minimum feletti rész", inline=False, value=(
        "• 🎓 **Oktatás:** írástudás +0,35 pont évente minden plusz GDP-százalékért, és több kutatási pont.\n"
        "• 🛤️ **Infrastruktúra:** +0,035 szint évente minden plusz GDP-százalékért.\n"
        "• 🏥 **Egészségügy:** stabilitás nő.\n"
        "• 🏠 **Jólét:** 2% fölött csökkenti a korrupciót és növeli a stabilitást; 2% alatt évente "
        "+1% korrupció és −1% stabilitás.\n"
        "• 🔬 **Kutatás:** több kutatási pont (RP).\n"
        "• 🪖 **Hadügy:** ebből fizeted a hadsereg fenntartását. Ha több, a hadsereg lojalitása és "
        "tapasztalata nő; ha kevesebb, a hiányt a kincstárból vonja le a bot."))
    E.append(e)

    # 3. Beruházás
    pelda = lambda c: " · ".join(f"{a}% GDP → +{_beruhazas_hatas(a / 100, c):.2f}".replace(".", ",") for a in (1, 3, 5))
    e = discord.Embed(title="🏗️ Beruházás (`/economy invest`)", color=SZIN, description=(
        "Egyszeri beruházás a kincstárból. Körönként legfeljebb az **építési kapacitásod** erejéig mehet "
        "normál áron:\n**kapacitás = GDP × (15% + infrastruktúra-szint × 2% + iparod GDP-aránya × 25%)**\n"
        "Fölötte drágább: a kapacitás 1–1,5-szereséig 2,2×, 1,5–2-szereséig 3,5×, fölötte 5× áron, "
        "és inflációt okoz. A bányafejlesztés is ebből a kapacitásból megy."))
    e.add_field(name="🔬 Technológia és 🛤️ infrastruktúra (szint, max 10)", inline=False, value=(
        f"{pelda(3.5)} szint (egy beruházásból legfeljebb +0,8)\n"
        "• **Technológia:** nagyobb termelékenység és gyorsabb növekedés, gyorsabb kutatás, "
        "kell az újabb fegyverekhez és bányákhoz.\n"
        "• **Infrastruktúra:** magasabb GDP-plafon, gyorsabb növekedés, nagyobb építési kapacitás, "
        "olcsóbb hadigyártás (szintenként −1,5%, max −15%), kell a bányafejlesztéshez."))
    e.add_field(name="🎓 Oktatás (írástudás, max 100%)", inline=False, value=(
        f"{pelda(35)} százalékpont (egy beruházásból legfeljebb +8)\n"
        "Az írástudás a technológiával együtt a termelékenységet adja, és gyorsítja a kutatást."))
    e.add_field(name="🏭 Szektor (ipar, hadiipar, mezőgazdaság, energia, bányászat)", inline=False, value=(
        "A befektetett összeg 85%-a azonnal termeléssé válik, és a szektor hatékonysága is nő egy kicsit "
        "(legfeljebb +6 pont). Az ipar és a hadiipar az építési kapacitásodat is növeli.\n"
        "*Általában a technológia, az oktatás és az infrastruktúra hoz többet hosszú távon.*"))
    E.append(e)

    # 4. Nyersanyagok
    e = discord.Embed(title="⛏️ Nyersanyagok (`/trade merleg`, `/trade develop`, `/trade offer`)", color=SZIN)
    e.add_field(name="Mire jók", inline=False, value=(
        "• **Termelékenység:** az összes nyersanyagod együtt legfeljebb **+45%** potenciális GDP-t ad. "
        "Minél több van, annál kevesebbet ad a következő egység.\n"
        "• **Szektorok:** ipar (acél, olaj, alumínium), hadiipar (acél, volfrám, króm), energia (olaj), "
        "bányászat. Legfeljebb +30%.\n"
        "• **Hadsereg:** a fegyverek gyártásához kellenek (lásd az egységeknél). **Olajhiánynál** a "
        "motorizált, légi és tengeri egységek fenntartása legfeljebb +30%-kal drágul, 50% fölötti "
        "hiánynál a harcértékük is csökken (max −20%)."))
    sorok = " · ".join(f"{m['short']} +{m['yield_per_level']:g}" for m in RESOURCE_META.values())
    e.add_field(name="Hogyan szerezhetsz", inline=False, value=(
        "• **Szerződés más országgal** (`/trade offer`): a legolcsóbb. Vám 6%, kereskedelmi "
        "egyezménnyel 3%. Felmondása −2% stabilitás.\n"
        "• **Bányafejlesztés** (`/trade develop`): ára a GDP 1,2%-a, minden szint 1,55× drágább. "
        f"Szintenként: {sorok} egység/kör.\n"
        "  Lelőhely nélkül +60% ár, 60% hozam, max 5. szint (lelőhellyel max 10)."))
    E.append(e)

    # 5–9. Egységek haderőnemenként
    kategoriak = {}
    for code, sp in UNIT_CATALOG.items():
        kategoriak.setdefault(sp.get("category", "Egyéb"), []).append((code, sp))
    for kat, egysegek in kategoriak.items():
        e = discord.Embed(title=f"⚔️ Egységek — {kat} (`/military produce`)", color=0x5a1f1b)
        for code, sp in egysegek[:24]:
            res = ", ".join(f"{RESOURCE_META.get(k, {}).get('short', k)} {v:g}" for k, v in sp.get("resources", {}).items()) or "nincs"
            jel = (" · 📜 békeszerződés tiltja" if sp.get("banned_by_treaty") else "") + \
                  (" · ⚓ kikötő kell" if sp.get("coastal_required") else "")
            fo = f"{sp['manpower']:,}".replace(",", "\u202f")
            tech = f"{sp['min_tech']:g}".replace(".", ",")
            e.add_field(name=f"{sp['name']}", inline=False, value=(
                f"{sp.get('role', '')}{jel}\n"
                f"Ár: **{_penz(sp['prod_cost'])}** · fenntartás: {_penz(sp['upkeep'])}/kör · "
                f"{fo} fő · kiképzés: {sp['train_rounds']} kör\n"
                f"Erő: {sp['power']:g} · tech: {tech} · nyersanyag: {res}"))
        e.set_footer(text=(
            f"Gyártás után az egység kiképzés alatt áll, addig 45%-os erővel harcol. "
            f"Azonnali külföldi vásárlás (/military buy): {str(EMERGENCY_BUY_COST_MULT).replace('.', ',')}× ár, de rögtön bevethető. "
            f"Az ár a felszereltségtől, az infrastruktúrától és a kutatásoktól függően változik."))
        E.append(e)

    # 10. Hadsereg-beállítások
    e = discord.Embed(title="🎖️ Hadsereg-beállítások", color=0x5a1f1b)
    e.add_field(name="Sorozási törvény (`/military conscription`)", inline=False, value="\n".join(
        f"• **{nev}** ({_pct(pct)}): " + ("nincs hátránya" if sorozas_buntetes(pct) == 0
                                          else f"−{_pct(sorozas_buntetes(pct))} növekedés évente")
        for pct, nev in SOROZASI_TORVENYEK) + "\nA lakosság ennyi százaléka hívható be. A keret ingyenes, pénzbe az egységek kerülnek.")
    e.add_field(name="Doktrína (`/military doctrine`, ingyenes)", inline=False,
                value="\n".join(f"• {v}" for v in DOCTRINE_LABELS.values()))
    e.add_field(name="Felszereltség (`/military outfit`)", inline=False,
                value="\n".join(f"• {t['label']}" for t in EQUIPMENT_TIERS.values()))
    e.add_field(name="Erődítés (`/military fortify`, max 10. szint)", inline=False, value=(
        "Ára: a GDP 1,5%-a (legalább 50 millió) × a következő szint száma, plusz évi fenntartás "
        "(a GDP 0,15%-a szintenként). Védekezésnél segít."))
    E.append(e)

    # 11. Hírszerzés, presztízs, alattvalók
    e = discord.Embed(title="🕵️ Hírszerzés, 🏆 presztízs, 🔗 alattvalók", color=SZIN)
    e.add_field(name="Hírszerzés (`/hirszerzes upgrade`, `/hirszerzes spy`)", inline=False, value=(
        "• **Szintlépés:** 1 millió × 1,06^szint (1→30 kb. 78 millió, 1→50 kb. 290 millió). Max 100.\n"
        "• **Elhárítás:** véd a mások kémei ellen.\n"
        "• **Kémakció:** a GDP 0,5%-a. Becsült GDP-t, kincstárat, stabilitást, technológiát ad. "
        "Ugyanarra az országra 3 körig nem ismételhető. Esély: 45% + (hírszerzésed − az ő elhárítása) × 0,8%. "
        "Lebukás: −3% stabilitás."))
    neve = {"world_expo": "Világkiállítás / olimpia", "monuments": "Monumentális középületek",
            "propaganda": "Állami rádió- és filmpropaganda", "expedition": "Nemzeti expedíció"}
    hatas = {"TRADE": "kereskedelmi bevétel", "TAX_EFFICIENCY": "adóbeszedés", "TECH_RESEARCH": "kutatás"}
    e.add_field(name="Presztízsprojekt (`/economy prestige`)", inline=False, value="\n".join(
        f"• **{neve[k]}**: a GDP {_pct(v[1] * 100)}-a (min. {_penz(v[0])}) → +{_pct(v[2] * 100, 0)} stabilitás, "
        f"+{_pct(v[5] * 100, 0)} {hatas[v[4]]} {v[6]} körig, +{v[7]:.0f} PP"
        + (f", {_pct(v[3] * 100)} korrupció" if v[3] else "")
        for k, v in PRESTIGE_SPECS.items()))
    e.add_field(name="Alattvalók (`/alattvalo`)", inline=False, value=(
        f"• **Adó:** gyarmat alapból {_pct(DEFAULT_TRIBUTE['colony'] * 100, 0)}, báb {_pct(DEFAULT_TRIBUTE['puppet'] * 100, 0)}, "
        f"max {_pct(MAX_TRIBUTE * 100, 0)} az alattvaló adóbevételéből.\n"
        "• **Autonómia** évente nő: gyorsabban magas adónál, instabil vagy háborúzó úrnál, és ha az "
        "alattvaló gazdasága nagy az úréhoz képest. 100-nál békésen kiválhat, előtte csak háborúval.\n"
        f"• **Bekebelezés** (`/alattvalo annektal`): csak bábállam, legfeljebb {ANNEX_MAX_AUTONOMY:.0f} autonómiánál, "
        f"{ANNEX_PP_COST:.0f} PP és −{_pct(ANNEX_STABILITY_COST * 100, 0)} stabilitás."))
    E.append(e)

    # 12. Ha elhanyagolod
    e = discord.Embed(title="⚠️ Mi történik, ha nem foglalkozol vele?", color=0x9c2b23, description=(
        "• **Adó messze az ideálistól:** lassú növekedés (pontonként −1,8%).\n"
        "• **Túl sok pénz a kincstárban:** a GDP 25%-a feletti rész 20%-a évente elfolyik.\n"
        "• **Deficit és üres kassza:** romlik az infrastruktúra, a stabilitás és az írástudás.\n"
        "• **Kevés jóléti kiadás (2% alatt):** nő a korrupció, csökken a stabilitás.\n"
        "• **Nincs technológia- és oktatásfejlesztés:** a GDP elér egy plafont, és ott megáll.\n"
        "• **Nincs olaj:** drágább és gyengébb flotta, légierő, páncélos.\n"
        "• **Alulfinanszírozott hadsereg:** a hiány a kincstárból megy; mínuszos kincstárnál a lojalitás "
        "esik, nagy hiánynál egységek tartalékba kerülnek és erődszint vész el.\n"
        "• **Magas sorozás (5% fölött):** lassabb gazdaság.\n"
        "• **Magas gyarmati adó:** gyorsabban nő az alattvaló autonómiája, és előbb-utóbb kiválik."))
    E.append(e)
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

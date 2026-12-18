"""
Hosszú tesztjáték harness (1921–1949, 20 ország, belügyekkel).

    .venv\\Scripts\\python teszt\\harness2.py            # élesben, a „RP teszt rp” szerverre posztol
    .venv\\Scripts\\python teszt\\harness2.py --offline  # Discord nélkül (gyors próba)

A forrás a zipből visszaállított game.db; a futás egy másolaton történik (teszt/futas2).
"""
import asyncio
import json
import os
import shutil
import sys
import time
import traceback
import types

PROJEKT = os.path.dirname(os.path.abspath(os.path.dirname(__file__)))
TESZT = os.path.join(PROJEKT, "teszt")
FUTAS = os.path.join(TESZT, "futas2")
OFFLINE = "--offline" in sys.argv
FORGATOKONYV_MODUL = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--forgatokonyv=")), "scenario3")

if os.path.exists(FUTAS):
    shutil.rmtree(FUTAS)
os.makedirs(os.path.join(FUTAS, "backups"))
shutil.copy2(os.path.join(PROJEKT, "backups", "game_round_0.db"), os.path.join(FUTAS, "game.db"))  # tiszta 1921-es kezdés
shutil.copytree(os.path.join(PROJEKT, "data"), os.path.join(FUTAS, "data"))

TESZT_GUILD = 1527064888265150464
GM_AUDIT = 1527064888739102786
BOT_PARANCSOK = 1527064888739102790

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///game.db"
os.environ["WAR_MIN_TURN_MINUTES"] = "0"  # a teszt idejére nincs 60 perces támadási várakozás
os.environ["GM_CHANNEL_ID"] = "0" if OFFLINE else str(GM_AUDIT)
os.chdir(FUTAS)
sys.path.insert(0, PROJEKT)
sys.path.insert(0, TESZT)

import discord  # noqa: E402
from discord import app_commands  # noqa: E402
from discord.ext import commands  # noqa: E402

from config import Config  # noqa: E402
from database.engine import init_db  # noqa: E402
import utils.permissions as perms  # noqa: E402

NO_PING = discord.AllowedMentions.none()

# ország -> teszt-szerver kategória
KATEGORIA = {
    "HUN": "Magyarország", "PAL": "Izrael", "SOV": "Oroszorszag", "CHI": "Kína", "TUR": "Törökország",
    "ENG": "UK", "GER": "Németország", "JAP": "Japán", "YUG": "Jugoszlávia", "SWE": "Svédország",
    "PER": "Irán", "SYR": "Szíria", "AST": "Ausztrália", "MEX": "Mexikó", "POL": "Lengyelország",
    "FRA": "Fehéroroszország", "ITA": "Olaszország", "GRE": "Görögország", "PRU": "Peru", "USA": None,
}
ORSZAGOK = list(KATEGORIA)
_cs = json.load(open(os.path.join(TESZT, "csatornak.json"), encoding="utf-8"))
TARTALEK = {}


def csatorna_id(tag, cel):
    if tag == "GM" or KATEGORIA.get(tag) is None:
        return BOT_PARANCSOK
    kat = _cs[KATEGORIA[tag]]
    utotag = {"parancs": "-parancsok", "belugy": "-belügyek", "kem": "-kémkedés", "diplo": "-diplomácia", "info": "-infók"}[cel]
    cid = int(next(v for k, v in kat.items() if k.endswith(utotag)))
    TARTALEK[cid] = int(next(v for k, v in kat.items() if k.endswith("-parancsok")))
    return cid


# --- Kamu felhasználók --------------------------------------------------------
class FakeUser:
    def __init__(self, uid, name, gm=False):
        self.id, self.name, self.display_name, self.global_name = uid, name, name, name
        self.mention = f"**@{name}**"
        self.gm, self.bot, self.roles = gm, False, []
        self.guild_permissions = types.SimpleNamespace(administrator=gm)

    def __str__(self):
        return self.name


perms.is_gm = lambda i: bool(getattr(i.user, "gm", False))
perms.is_admin = perms.is_gm
JATEKOS = {"GM": FakeUser(900000000000000001, "Teszt-GM", gm=True)}
for n, t in enumerate(ORSZAGOK):
    JATEKOS[t] = FakeUser(900000000000001000 + n, f"Jatekos-{t}")

NAPLO, HIBAK, ALLAPOTOK = [], [], []
KOR = {"n": 0}


def rel_tb(exc):
    fr = [f for f in traceback.extract_tb(exc.__traceback__) if PROJEKT in f.filename and "harness" not in f.filename]
    return [f"{os.path.relpath(f.filename, PROJEKT)}:{f.lineno} {f.name}" for f in fr[-4:]]


def hiba(lepes, tipus, reszlet, hol=None):
    HIBAK.append({"kor": KOR["n"], "ev": 1920 + KOR["n"], "lepes": lepes, "tipus": tipus, "reszlet": str(reszlet)[:500], "hol": hol or []})


# --- Posta: csatornánkénti sor, párhuzamos ürítés -----------------------------
class OfflineMsg:
    def __init__(self, ch, content, embeds):
        self.channel, self.content, self.embeds = ch, content, embeds or []
        self.id = int(time.time() * 1e6)
        self.author = None
        import datetime as _dt
        self.created_at = _dt.datetime.now(_dt.timezone.utc)

    async def reply(self, *a, **k):
        return None


class OfflineCh:
    def __init__(self, cid):
        self.id, self.name = cid, str(cid)
        self.guild = None

    async def send(self, content=None, embeds=None, embed=None, **k):
        return OfflineMsg(self, content, embeds or ([embed] if embed else []))

    async def history(self, *a, **k):
        if False:
            yield None


class Posta:
    def __init__(self, bot):
        self.bot = bot
        self.sorok = {}
        self.munkasok = []
        self.kuldott = 0

    def ch(self, cid):
        if OFFLINE:
            return OfflineCh(cid)
        return self.bot.get_channel(cid)

    async def _munkas(self, cid, q):
        ch = self.ch(cid)
        if ch is None:
            try:
                ch = await self.bot.fetch_channel(cid)
            except discord.HTTPException as e:
                tartalek = TARTALEK.get(cid, BOT_PARANCSOK)
                hiba("csatorna", "A bot nem éri el a csatornát", f"{cid}: {e} -> tartalék: {tartalek}")
                ch = self.bot.get_channel(tartalek) or await self.bot.fetch_channel(tartalek)
                await ch.send(f"⚠️ *A bot nem látja a(z) <#{cid}> csatornát (jogosultság?) – ide posztolok helyette.*", allowed_mentions=NO_PING)
        while True:
            kw, fut = await q.get()
            try:
                msg = await ch.send(allowed_mentions=NO_PING, **kw)
                self.kuldott += 1
                if fut and not fut.done():
                    fut.set_result(msg)
            except discord.HTTPException as e:
                hiba("posta", "Discord elutasította az üzenetet", e)
                try:
                    await ch.send(f"🟥 **Discord elutasította a bot válaszát:** `{str(e)[:300]}`", allowed_mentions=NO_PING)
                except Exception:  # noqa: BLE001
                    pass
                if fut and not fut.done():
                    fut.set_result(None)
            except Exception as e:  # noqa: BLE001
                if fut and not fut.done():
                    fut.set_exception(e)
            q.task_done()

    def _q(self, cid):
        if cid not in self.sorok:
            q = asyncio.Queue()
            self.sorok[cid] = q
            self.munkasok.append(asyncio.create_task(self._munkas(cid, q)))
        return self.sorok[cid]

    async def kuld(self, cid, varj=False, **kw):
        if OFFLINE:
            return await OfflineCh(cid).send(**kw)
        fut = asyncio.get_running_loop().create_future() if varj else None
        self._q(cid).put_nowait((kw, fut))
        if varj:
            return await fut
        return None

    async def kiurit(self):
        for q in list(self.sorok.values()):
            await q.join()


# --- Kamu interakció -----------------------------------------------------------
class FakeResponse:
    def __init__(self, inter):
        self.inter, self._done = inter, False

    def is_done(self):
        return self._done

    async def send_message(self, content=None, *, embed=None, embeds=None, view=None, ephemeral=False, **kw):
        if self._done:
            raise discord.InteractionResponded(self.inter)
        self._done = True
        await self.inter._kuld(content, embed, embeds, view, ephemeral)

    async def defer(self, *a, **kw):
        if self._done:
            raise discord.InteractionResponded(self.inter)
        self._done = True
        self.inter.deferred = True

    async def edit_message(self, content=None, *, embed=None, embeds=None, view=None, **kw):
        self._done = True
        await self.inter._kuld(content, embed, embeds, None, False, cimke="✏️ (üzenet frissítve)")

    async def send_modal(self, modal):
        self._done = True
        await self.inter._kuld(f"🪟 *Felugró űrlap: **{modal.title}***", None, None, None, False)


class FakeFollowup:
    def __init__(self, inter):
        self.inter = inter

    async def send(self, content=None, *, embed=None, embeds=None, view=None, ephemeral=False, **kw):
        if not self.inter.response._done:
            raise RuntimeError("followup.send defer nélkül")
        return await self.inter._kuld(content, embed, embeds, view, ephemeral)


class FakeInteraction:
    def __init__(self, bot, posta, user, cid, lepes, fejlec=None, cmd=None, kwargs=None, message=None):
        self.client, self.posta, self.user, self.cid = bot, posta, user, cid
        self.channel = posta.ch(cid)
        self.guild, self.guild_id = None, TESZT_GUILD
        self.command, self.message = cmd, message
        self.namespace = types.SimpleNamespace(**(kwargs or {}))
        self.permissions = types.SimpleNamespace(administrator=getattr(user, "gm", False))
        self.response, self.followup = FakeResponse(self), FakeFollowup(self)
        self.deferred, self.kuldott, self.view, self.uzenet = False, [], None, None
        self._lepes, self._fejlec = lepes, fejlec

    async def edit_original_response(self, *, content=None, embed=None, embeds=None, view=None, **kw):
        await self._kuld(content, embed, embeds, None, False, cimke="✏️ (üzenet frissítve)")

    async def original_response(self):
        return self.message

    async def _kuld(self, content, embed, embeds, view, ephemeral, cimke=None):
        sorok = []
        if self._fejlec:
            sorok.append(self._fejlec)
            self._fejlec = None
        if ephemeral:
            sorok.append("🔒 *(csak a parancsot kiadó látná)*")
        if cimke:
            sorok.append(cimke)
        if content:
            sorok.append(str(content))
        szoveg = "\n".join(sorok)
        if len(szoveg) > 2000:
            hiba(self._lepes, "Túl hosszú üzenet", f"{len(szoveg)} karakter")
            szoveg = szoveg[:1990] + "…"
        emb = list(embeds or []) + ([embed] if embed else [])
        kw = {"content": szoveg or None, "embeds": emb or None}
        if view is not None:
            kw["view"] = view
        msg = await self.posta.kuld(self.cid, varj=view is not None, **kw)
        self.kuldott.append((szoveg, emb))
        if view is not None:
            self.view, self.uzenet = view, msg
        return msg


class ProxyMsg:
    """Valódi üzenet, de a szerzője a kamu játékos (a belügy-beküldéshez)."""

    def __init__(self, msg, author):
        object.__setattr__(self, "_m", msg)
        object.__setattr__(self, "author", author)

    def __getattr__(self, n):
        return getattr(object.__getattribute__(self, "_m"), n)


def kivonat(kuldott):
    out = []
    for szoveg, embeds in kuldott:
        if szoveg:
            out.append(szoveg)
        for e in embeds:
            d = e.to_dict()
            out.append("## " + str(d.get("title", "")))
            if d.get("description"):
                out.append(d["description"])
            for f in d.get("fields", []):
                out.append(f"- {f['name']}: {f['value']}")
    return "\n".join(out)


# --- Futtató ---------------------------------------------------------------------
class Harness:
    def __init__(self, bot):
        self.bot = bot
        self.posta = Posta(bot)
        self.viewk = {}
        self.jatekos = JATEKOS
        self.ia_cog = bot.get_cog("InternalAffairsCog")

    def cmd(self, path):
        parts = path.split()
        cur = self.bot.tree.get_command(parts[0])
        for p in parts[1:]:
            cur = cur.get_command(p) if cur else None
        if cur is None:
            raise KeyError(path)
        return cur

    async def jelez(self, tag, szoveg, cel="parancs"):
        await self.posta.kuld(csatorna_id(tag, cel), content=szoveg)

    async def run(self, ki, path, cel="parancs", megj=None, view_kulcs=None, **kwargs):
        cmd = self.cmd(path)
        argstr = " ".join(f"{k}:{v}" for k, v in kwargs.items())
        ev = 1920 + KOR["n"]
        cimke = ki if ki != "GM" else "GM"
        fej = f"🧪 **{ev} · {cimke}** → `/{path}{(' ' + argstr) if argstr else ''}`" + (f"\n> *{megj}*" if megj else "")
        lepes = f"[{ki}] /{path} {argstr}".strip()
        inter = FakeInteraction(self.bot, self.posta, JATEKOS[ki], csatorna_id(ki, cel), lepes, fejlec=fej, cmd=cmd, kwargs=kwargs)
        call_kw = {}
        for k, v in kwargs.items():
            ann = str(cmd.callback.__annotations__.get(k, ""))
            if "Choice" in ann:
                # a Discord a parancsnál megadott feliratot adja át, nem a belső értéket
                param = cmd._params.get(k)
                felirat = next((c.name for c in (getattr(param, "choices", None) or []) if c.value == v), str(v))
                call_kw[k] = app_commands.Choice(name=felirat, value=v)
            else:
                call_kw[k] = v
        rec = {"kor": KOR["n"], "ev": ev, "lepes": lepes, "eredmeny": "ok"}
        t0 = time.perf_counter()
        try:
            if not await cmd._check_can_run(inter):
                rec["eredmeny"] = "jogosultság megtagadva"
                await inter._kuld("⛔ *Jogosultsági ellenőrzés: elutasítva.*", None, None, None, False)
            else:
                if cmd.binding is not None:
                    await cmd.callback(cmd.binding, inter, **call_kw)
                else:
                    await cmd.callback(inter, **call_kw)
                if not inter.response._done or (inter.deferred and not inter.kuldott):
                    rec["eredmeny"] = "NEM VÁLASZOLT"
                    hiba(lepes, "Nem válaszolt", "Discordon: 'Az alkalmazás nem válaszolt'")
                    await inter._kuld("🟧 **A parancs nem küldött választ.**", None, None, None, False)
        except Exception as e:  # noqa: BLE001
            rec["eredmeny"] = "KIVÉTEL"
            tb = rel_tb(e)
            hiba(lepes, type(e).__name__, e, tb)
            emb = discord.Embed(title=f"🟥 Kivétel: {type(e).__name__}", description=f"```{str(e)[:900]}```", color=0xC0392B)
            if tb:
                emb.add_field(name="Hol", value="```" + "\n".join(tb)[:1000] + "```", inline=False)
            await inter._kuld(None, emb, None, None, False)
        rec["ms"] = round((time.perf_counter() - t0) * 1000)
        rec["valasz"] = kivonat(inter.kuldott)[:1500]
        NAPLO.append(rec)
        if view_kulcs and inter.view is not None:
            self.viewk[view_kulcs] = (inter.view, inter.uzenet, inter.cid)
        return inter

    async def kattint(self, ki, view_kulcs, felirat):
        lepes = f"[{ki}] gomb '{felirat}' ({view_kulcs})"
        rec = {"kor": KOR["n"], "ev": 1920 + KOR["n"], "lepes": lepes, "eredmeny": "ok"}
        if view_kulcs not in self.viewk:
            rec["eredmeny"] = "nincs view"
            NAPLO.append(rec)
            return
        view, msg, cid = self.viewk.pop(view_kulcs)
        gomb = next((c for c in view.children if isinstance(c, discord.ui.Button) and felirat in (c.label or "")), None)
        fej = f"🖱️ **{1920 + KOR['n']} · {ki}** megnyomja: **{felirat}**"
        inter = FakeInteraction(self.bot, self.posta, JATEKOS[ki], cid, lepes, fejlec=fej, message=msg)
        if gomb is None:
            rec["eredmeny"] = "nincs ilyen gomb: " + ", ".join(c.label or "?" for c in view.children if isinstance(c, discord.ui.Button))
            hiba(lepes, "Harness", rec["eredmeny"])
        else:
            try:
                if await view.interaction_check(inter):
                    await gomb.callback(inter)
                if not inter.response._done:
                    hiba(lepes, "Nem válaszolt", "gombnyomásra nincs válasz")
            except Exception as e:  # noqa: BLE001
                rec["eredmeny"] = "KIVÉTEL"
                hiba(lepes, type(e).__name__, e, rel_tb(e))
                await inter._kuld(None, discord.Embed(title=f"🟥 Kivétel: {type(e).__name__}", description=f"```{str(e)[:900]}```", color=0xC0392B), None, None, False)
        rec["valasz"] = kivonat(inter.kuldott)[:1500]
        NAPLO.append(rec)

    async def belugy(self, b):
        """Játékos RP-poszt → jobbklikk 'Belugy bekuldese' → GM 'RP Ertekeles' → bírálat."""
        tag = b["tag"]
        ev = 1920 + KOR["n"]
        lepes = f"[{tag}] belügy: {b['cim']}"
        rec = {"kor": KOR["n"], "ev": ev, "lepes": lepes, "eredmeny": "ok"}
        cid = csatorna_id(tag, b["hely"])
        await self.posta.kuld(cid, content=f"✍️ *{ev} · **{JATEKOS[tag].name}** RP-posztja:*")
        msg = await self.posta.kuld(cid, varj=True, content=f"**{b['cim']}**\n{b['szoveg']}")
        proxy = ProxyMsg(msg, JATEKOS[tag])
        try:
            i1 = FakeInteraction(self.bot, self.posta, JATEKOS[tag], cid, lepes, fejlec=f"🖱️ *{tag}: Jobbklikk → Alkalmazások → **Belugy bekuldese***")
            await self.ia_cog.submit_affair_context(i1, proxy)
            i2 = FakeInteraction(self.bot, self.posta, JATEKOS["GM"], BOT_PARANCSOK, lepes,
                                 fejlec=f"🧑‍⚖️ **{ev} · GM** → Jobbklikk **RP Ertekeles** ({tag}: *{b['cim']}*)")
            await self.ia_cog.grade_affair_context(i2, proxy)
            view = i2.view
            if view is None:
                raise RuntimeError("A bírálati panel nem jött létre")
            view.selected_grade = b["jegy"]
            view.selected_targets = list(b["teruletek"])
            view.duration_rounds = b["idotartam"]
            view.raw_money_cost = b["koltseg"]
            ido = f"{b['idotartam']} kör" if b["idotartam"] else "végleges"
            await self.posta.kuld(BOT_PARANCSOK, content=(
                f"🧑‍⚖️ GM kiválasztja: osztályzat **{b['jegy']:+}**, területek: `{', '.join(b['teruletek']) or '–'}`, "
                f"időtartam: **{ido}**, költség: `{b['koltseg'] or '0'}`"))
            i3 = FakeInteraction(self.bot, self.posta, JATEKOS["GM"], BOT_PARANCSOK, lepes, fejlec="🖱️ GM: **✅ Jóváhagyás és Alkalmazás**")
            await view.confirm_button.callback(i3)
            rec["valasz"] = kivonat(i3.kuldott)[:800]
        except Exception as e:  # noqa: BLE001
            rec["eredmeny"] = "KIVÉTEL"
            hiba(lepes, type(e).__name__, e, rel_tb(e))
            await self.posta.kuld(cid, embed=discord.Embed(title=f"🟥 Belügy-hiba: {type(e).__name__}", description=f"```{str(e)[:900]}```", color=0xC0392B))
        NAPLO.append(rec)


def allapot():
    import sqlite3
    c = sqlite3.connect("game.db")
    q = ",".join("?" * len(ORSZAGOK))
    sorok = c.execute(
        f"select tag, gdp, treasury, national_debt, stability, corruption, gdp_growth_rate, technology_level, total_population, government_type, economic_system, literacy_rate, infrastructure_level "
        f"from countries where tag in ({q})", ORSZAGOK).fetchall()
    kulcs = ["tag", "gdp", "kassza", "adossag", "stab", "korr", "nov", "tech", "nep", "korm", "rendszer", "irastudas", "infra"]
    d = {s[0]: dict(zip(kulcs, s)) for s in sorok}
    for tag in d:
        cid = c.execute("select id from countries where tag=?", (tag,)).fetchone()[0]
        d[tag]["egysegek"] = c.execute("select coalesce(sum(active_count),0) from military_units where country_id=?", (cid,)).fetchone()[0] if _van_oszlop(c, "military_units", "active_count") else None
    gs = c.execute("select current_round, start_year from game_states").fetchone()
    haboruk = c.execute("select id, name, status from wars").fetchall()
    c.close()
    return {"kor": gs[0], "ev": 1920 + KOR["n"], "orszagok": d, "haboruk": haboruk}


def _van_oszlop(c, t, o):
    return o in [r[1] for r in c.execute(f"pragma table_info({t})")]


def penz(x):
    x = float(x or 0)
    for h, s in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(x) >= h:
            return f"{x / h:.1f}{s}"
    return f"{x:.0f}"


async def kor_osszesito(h, cim):
    a = allapot()
    ALLAPOTOK.append({"pont": cim, **a})
    sor = ["```", f"{'':4} {'GDP':>7} {'Kassza':>7} {'Adós.':>6} {'Stab':>5} {'Növ':>6} {'Tech':>4} {'Népesség':>8}"]
    for tag in sorted(a["orszagok"], key=lambda t: -a["orszagok"][t]["gdp"]):
        o = a["orszagok"][tag]
        sor.append(f"{tag:4} {penz(o['gdp']):>7} {penz(o['kassza']):>7} {penz(o['adossag']):>6} {o['stab'] * 100:4.0f}% {o['nov'] * 100:+5.1f}% {o['tech']:4.1f} {penz(o['nep']):>8}")
    sor.append("```")
    await h.posta.kuld(BOT_PARANCSOK, embed=discord.Embed(title=f"📊 {cim}", description="\n".join(sor)[:4000], color=0x2E86C1))


class TesztBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix="!!teszt!!", intents=discord.Intents.default())

    async def setup_hook(self):
        # Az éles bottal közös token: más szerver parancsait/gombjait a teszt nem dolgozza fel.
        conn = getattr(self, "_connection", None)
        if conn is not None and "INTERACTION_CREATE" in conn.parsers:
            eredeti = conn.parsers["INTERACTION_CREATE"]

            def csak_teszt_guild(data):
                if str(data.get("guild_id")) == str(TESZT_GUILD):
                    eredeti(data)

            conn.parsers["INTERACTION_CREATE"] = csak_teszt_guild
        await init_db()
        for f in sorted(os.listdir(os.path.join(PROJEKT, "cogs"))):
            if f.endswith(".py") and not f.startswith("__") and f != "web_admin.py":
                try:
                    await self.load_extension(f"cogs.{f[:-3]}")
                except Exception as e:  # noqa: BLE001
                    hiba(f"cog betöltés {f}", type(e).__name__, e)

    async def futtat(self):
        h = Harness(self)
        try:
            FORGATOKONYV = __import__(FORGATOKONYV_MODUL).FORGATOKONYV
            await FORGATOKONYV(h, KOR, kor_osszesito)
        except Exception as e:  # noqa: BLE001
            hiba("forgatókönyv", type(e).__name__, e, rel_tb(e))
            traceback.print_exc()
        finally:
            await h.posta.kiurit()
            with open(os.path.join(TESZT, "eredmeny2.json"), "w", encoding="utf-8") as f:
                json.dump({"naplo": NAPLO, "hibak": HIBAK, "allapotok": ALLAPOTOK}, f, ensure_ascii=False, indent=1, default=str)
            print(f"KÉSZ: {len(NAPLO)} lépés, {len(HIBAK)} hiba, {h.posta.kuldott} Discord-üzenet", flush=True)

    async def on_ready(self):
        print(f"Csatlakozva: {self.user}", flush=True)
        await self.futtat()
        await self.close()


async def offline_main():
    bot = TesztBot()
    await bot.setup_hook()
    await bot.futtat()


if __name__ == "__main__":
    sys.modules["harness2"] = sys.modules["__main__"]
    if OFFLINE:
        asyncio.run(offline_main())
    else:
        TesztBot().run(Config.BOT_TOKEN, log_handler=None)

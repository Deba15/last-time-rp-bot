"""Discordos bejelentkezés a weboldalhoz.

A játékos a Discord-fiókjával lép be (OAuth2, csak „identify” jogosultság), a weboldal
a Discord-azonosítója alapján tudja, melyik ország az övé (Country.discord_user_id).
A GM/admin rangú tagok (a bot szerverén) a webes admin felületet is elérik.

Beállítás (.env):
    DISCORD_CLIENT_SECRET  – a bot alkalmazásának OAuth2 Client Secretje (kötelező a belépéshez)
    DISCORD_CLIENT_ID      – elhagyható, alapból a bot alkalmazás-azonosítója
    WEB_PUBLIC_URL         – a weboldal kívülről látható címe, pl. http://212.73.137.28:7891
                             (a Developer Portalon ennek + /auth/callback kell visszairányítási címnek lennie)
    WEB_SESSION_SECRET     – elhagyható; ha nincs, a bot tokenjéből képzett kulcs írja alá a sütit
"""
import base64
import contextvars
import hashlib
import hmac
import logging
import os
import secrets
import time
from typing import Optional
from urllib.parse import urlencode

import aiohttp
from aiohttp import web

from config import Config

logger = logging.getLogger(__name__)

SUTI = "lt_jatekos"
ALLAPOT_SUTI = "lt_oauth_allapot"
ERVENYES_MP = 86400 * 14
DISCORD_API = "https://discord.com/api/v10"

BOT = None  # a WebAdminCog állítja be, ebből derül ki a GM-rang
_RANG_GYORSITO: dict[int, tuple[float, bool]] = {}

# az éppen kiszolgált kérés belépett játékosa (a köztes réteg tölti ki, a lapsablon olvassa)
AKTUALIS: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar("lt_jatekos", default=None)


def _kulcs() -> bytes:
    sajat = os.getenv("WEB_SESSION_SECRET", "")
    if sajat:
        return sajat.encode("utf-8")
    alap = os.getenv("BOT_TOKEN", "") or os.getenv("DISCORD_CLIENT_SECRET", "") or os.getenv("WEB_ADMIN_PASSWORD", "rpadmin2026")
    return hashlib.sha256(b"lt-web-session|" + alap.encode("utf-8")).digest()


def _alair(adat: str) -> str:
    return hmac.new(_kulcs(), adat.encode("utf-8"), hashlib.sha256).hexdigest()


def client_id() -> str:
    cid = os.getenv("DISCORD_CLIENT_ID", "")
    if not cid and BOT is not None:
        cid = str(getattr(BOT, "application_id", "") or (BOT.user.id if BOT.user else ""))
    return cid


def be_van_allitva() -> bool:
    return bool(os.getenv("DISCORD_CLIENT_SECRET") and client_id())


def _visszairanyitas(request: web.Request) -> str:
    alap = os.getenv("WEB_PUBLIC_URL", "").rstrip("/") or f"{request.scheme}://{request.host}"
    return alap + "/auth/callback"


def suti_keszit(uid: int, nev: str) -> str:
    lejar = int(time.time()) + ERVENYES_MP
    nev_b64 = base64.urlsafe_b64encode(nev.encode("utf-8")[:64]).decode("ascii").rstrip("=")
    adat = f"{uid}.{lejar}.{nev_b64}"
    return f"{adat}.{_alair(adat)}"


def suti_olvas(request: web.Request) -> Optional[dict]:
    ertek = request.cookies.get(SUTI, "")
    reszek = ertek.split(".")
    if len(reszek) != 4:
        return None
    uid, lejar, nev_b64, alairas = reszek
    if not hmac.compare_digest(alairas, _alair(f"{uid}.{lejar}.{nev_b64}")):
        return None
    try:
        if int(lejar) < time.time():
            return None
        nev = base64.urlsafe_b64decode(nev_b64 + "=" * (-len(nev_b64) % 4)).decode("utf-8", "replace")
        return {"id": int(uid), "nev": nev}
    except ValueError:
        return None


async def gm_e(uid: int) -> bool:
    """GM vagy admin-e a bot valamelyik szerverén (5 percig gyorsítótárazva)."""
    most = time.time()
    tarolt = _RANG_GYORSITO.get(uid)
    if tarolt and most - tarolt[0] < 300:
        return tarolt[1]
    eredmeny = False
    if BOT is not None:
        for guild in BOT.guilds:
            tag = guild.get_member(uid)
            if tag is None:
                try:
                    tag = await guild.fetch_member(uid)
                except Exception:
                    tag = None
            if tag is None:
                continue
            if guild.owner_id == uid or tag.guild_permissions.administrator or any(
                r.name in (Config.GM_ROLE_NAME, Config.ADMIN_ROLE_NAME) for r in tag.roles
            ):
                eredmeny = True
                break
    _RANG_GYORSITO[uid] = (most, eredmeny)
    return eredmeny


async def handle_discord_belepes(request: web.Request) -> web.Response:
    if not be_van_allitva():
        raise web.HTTPFound("/orszagom?hiba=nincs_beallitva")
    allapot = secrets.token_urlsafe(24)
    url = "https://discord.com/oauth2/authorize?" + urlencode({
        "client_id": client_id(),
        "response_type": "code",
        "redirect_uri": _visszairanyitas(request),
        "scope": "identify",
        "state": allapot,
        "prompt": "none",
    })
    resp = web.HTTPFound(url)
    resp.set_cookie(ALLAPOT_SUTI, allapot, httponly=True, samesite="Lax", max_age=600)
    raise resp


async def handle_discord_visszateres(request: web.Request) -> web.Response:
    kod = request.query.get("code", "")
    allapot = request.query.get("state", "")
    vart = request.cookies.get(ALLAPOT_SUTI, "")
    if request.query.get("error"):
        # a Discord küldte vissza (pl. a felhasználó a Mégse gombot nyomta)
        raise web.HTTPFound("/orszagom?hiba=discord&kod=" + "".join(
            ch for ch in request.query["error"] if ch.isalnum() or ch == "_")[:40])
    if not kod or not vart or not hmac.compare_digest(allapot, vart):
        raise web.HTTPFound("/orszagom?hiba=megszakadt" + ("" if vart else "&kod=nincs_suti"))
    fejlec = {"User-Agent": "DiscordBot (https://github.com, 1.0) LastTimeWeb", "Accept": "application/json"}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15), headers=fejlec) as http:
            async with http.post(f"{DISCORD_API}/oauth2/token", data={
                "client_id": client_id(),
                "client_secret": os.getenv("DISCORD_CLIENT_SECRET", ""),
                "grant_type": "authorization_code",
                "code": kod,
                "redirect_uri": _visszairanyitas(request),
            }) as r:
                if r.status != 200:
                    szoveg = (await r.text())[:300]
                    logger.warning("Discord token-csere sikertelen: %s %s", r.status, szoveg)
                    try:
                        import json as _json
                        _j = _json.loads(szoveg); kod = str(_j.get("error") or _j.get("code") or r.status)
                    except ValueError:
                        kod = f"http_{r.status}"
                    raise web.HTTPFound("/orszagom?hiba=discord&kod=" + "".join(ch for ch in kod if ch.isalnum() or ch == "_")[:40])
                token = (await r.json()).get("access_token", "")
            async with http.get(f"{DISCORD_API}/users/@me", headers={"Authorization": f"Bearer {token}"}) as r:
                if r.status != 200:
                    logger.warning("Discord felhasználó-lekérés sikertelen: %s", r.status)
                    raise web.HTTPFound(f"/orszagom?hiba=discord&kod=users_{r.status}")
                felh = await r.json()
    except aiohttp.ClientError as exc:
        logger.warning("Discord belépési hiba: %s", exc)
        raise web.HTTPFound("/orszagom?hiba=discord&kod=halozat")
    uid = int(felh["id"])
    nev = felh.get("global_name") or felh.get("username") or str(uid)
    _RANG_GYORSITO.pop(uid, None)
    resp = web.HTTPFound("/orszagom")
    resp.set_cookie(SUTI, suti_keszit(uid, nev), httponly=True, samesite="Lax", max_age=ERVENYES_MP)
    resp.del_cookie(ALLAPOT_SUTI)
    raise resp

from simulation.utils import nz
import os
import hmac
import html
import json
import hashlib
import logging
import math
import asyncio
import time
from typing import Optional
from aiohttp import web
from discord.ext import commands
from sqlalchemy import select, desc, func, text

from database.engine import get_session, init_db
from database.models import Country, GameState, Modifier, InternalAffair, RoundLog, Treaty, State, Sector
from utils import country_profile as profile
from utils import web_jatekos as wj
from utils.cimkek import GOV_LABELS_HU as _GOV_HU, ECON_LABELS_HU as _ECON_HU

logger = logging.getLogger(__name__)

WEB_HOST = os.getenv("WEB_ADMIN_HOST", os.getenv("WEB_HOST", "0.0.0.0"))
# Sorrend: WEB_ADMIN_PORT, WEB_PORT (.env), SERVER_PORT (a Pterodactyl/SRKHost panel adja meg a
# szerver saját portját), végül 8080. A panelen csak a kiosztott porton érhető el a weboldal.
WEB_PORT = int(os.getenv("WEB_ADMIN_PORT") or os.getenv("WEB_PORT") or os.getenv("SERVER_PORT") or "8080")
WEB_PASSWORD = os.getenv("WEB_ADMIN_PASSWORD", "rpadmin2026")
COOKIE_NAME = "rp_admin_session"

_ADMIN_WRITE_LOCK = asyncio.Lock()
_ROUND_CLOSE_LOCK = asyncio.Lock()

BOT_KEY = web.AppKey("bot", commands.Bot)
_PLAYER_CACHE: dict[int, tuple[float, dict]] = {}
_PLAYER_LOCK = asyncio.Lock()

ALLOWED_MODIFIER_TYPES = {
    "GROWTH",
    "TRADE",
    "TAX_EFFICIENCY",
    "MILITARY",
    "STABILITY",
    "TECH_RESEARCH",
    "INFRASTRUCTURE",
}
ALLOWED_AFFAIR_STATUSES = {"pending", "approved", "partial", "rejected"}

CONTINENT_LABELS_HU = {
    1: "Európa",
    2: "Észak-Amerika",
    3: "Dél-Amerika",
    4: "Óceánia",
    5: "Afrika",
    6: "Ázsia",
    7: "Közel-Kelet",
}

TERRAIN_LABELS_HU = {
    "plains": "Síkság",
    "forest": "Erdőség",
    "hills": "Dombvidék",
    "mountain": "Hegység",
    "urban": "Városi",
    "marsh": "Mocsár",
    "desert": "Sivatag",
    "jungle": "Dzsungel",
    "lakes": "Tóvidék",
}


def _parse_finite_float(
    raw,
    default: float,
    min_val: Optional[float] = None,
    max_val: Optional[float] = None,
) -> float:
    text_val = str(raw).strip() if raw is not None else ""
    val = float(text_val) if text_val != "" else float(default)
    if not math.isfinite(val):
        raise ValueError("Nem véges lebegőpontos szám (NaN/Inf).")
    if min_val is not None:
        val = max(min_val, val)
    if max_val is not None:
        val = min(max_val, val)
    return val


def _parse_int(
    raw,
    default: int,
    min_val: Optional[int] = None,
    max_val: Optional[int] = None,
) -> int:
    text_val = str(raw).strip() if raw is not None else ""
    val = int(float(text_val)) if text_val != "" else int(default)
    if min_val is not None:
        val = max(min_val, val)
    if max_val is not None:
        val = min(max_val, val)
    return val


def _make_token(password: str) -> str:
    return hmac.new(password.encode("utf-8"), b"discordbotv2-admin", hashlib.sha256).hexdigest()


def _jelszavas_admin(request: web.Request) -> bool:
    cookie = request.cookies.get(COOKIE_NAME, "")
    return hmac.compare_digest(cookie, _make_token(WEB_PASSWORD))


def _is_authenticated(request: web.Request) -> bool:
    """Játékvezető-e: admin jelszóval vagy GM/admin rangú Discord-fiókkal lépett be."""
    if "lt_admin" in request:
        return request["lt_admin"]
    return _jelszavas_admin(request)


def _jatekos(request: web.Request) -> Optional[dict]:
    """A Discorddal belépett felhasználó ({'id', 'nev'}), vagy None."""
    return request.get("lt_jatekos")


def _esc(val) -> str:
    return html.escape(str(val if val is not None else ""))


def _hu_key(text: str) -> str:
    """Rendezőkulcs: az ékezetes betű az alapbetűje mellé kerül (Dánia a Dominikai Köztársaság elé)."""
    import unicodedata
    return "".join(ch for ch in unicodedata.normalize("NFD", text.casefold()) if not unicodedata.combining(ch))


def _fmt_money(val: Optional[float], sym: str = "$") -> str:
    from data.penznemek_1921 import ELOTAG_JELEK
    sym = sym or "$"
    abs_v = abs(val or 0.0)
    sign = "-" if (val or 0) < 0 else ""
    if abs_v >= 1e9:
        szam = f"{abs_v / 1e9:.2f} Mrd"
    elif abs_v >= 1e6:
        szam = f"{abs_v / 1e6:.2f} M"
    elif abs_v >= 1e3:
        szam = f"{abs_v / 1e3:.1f} E"
    else:
        szam = f"{abs_v:.0f}"
    return f"{sign}{sym}{szam}" if sym in ELOTAG_JELEK else f"{sign}{szam} {sym}"


def _fmt_pop(val: Optional[int]) -> str:
    if not val:
        return "0"
    if val >= 1_000_000:
        return f"{val / 1_000_000:.2f} M"
    if val >= 1_000:
        return f"{val / 1_000:.1f} E"
    return str(val)


async def _table_exists(session, table_name: str) -> bool:
    row = (
        await session.execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name=:t"),
            {"t": table_name},
        )
    ).first()
    return row is not None


async def _collect_states_payload(session) -> list[dict]:
    """Összegyűjti az összes State-et a tulajdonos országgal, megszállással, kontinenssel és nyersanyagokkal."""
    countries = {c.id: c for c in (await session.scalars(select(Country))).all()}
    states = (await session.scalars(select(State).order_by(State.hoi4_state_id.asc()))).all()

    prov_agg = {}
    if await _table_exists(session, "provinces"):
        rows = (
            await session.execute(
                text(
                    """
                    SELECT
                        state_id,
                        MAX(continent) AS cont,
                        MAX(terrain) AS terr,
                        COALESCE(SUM(steel), 0),
                        COALESCE(SUM(oil), 0),
                        COALESCE(SUM(aluminium), 0),
                        COALESCE(SUM(tungsten), 0),
                        COALESCE(SUM(chromium), 0),
                        COALESCE(SUM(rubber), 0),
                        COALESCE(SUM(coal), 0)
                    FROM provinces
                    WHERE state_id IS NOT NULL
                    GROUP BY state_id
                    """
                )
            )
        ).all()
        for r in rows:
            prov_agg[r[0]] = {
                "cont": int(r[1] or 1),
                "terr": str(r[2] or "plains"),
                "res": {
                    "steel": round(float(r[3] or 0), 1),
                    "oil": round(float(r[4] or 0), 1),
                    "aluminium": round(float(r[5] or 0), 1),
                    "tungsten": round(float(r[6] or 0), 1),
                    "chromium": round(float(r[7] or 0), 1),
                    "rubber": round(float(r[8] or 0), 1),
                    "coal": round(float(r[9] or 0), 1),
                },
            }

    occ_map = {}
    if await _table_exists(session, "state_occupations") and await _table_exists(session, "wars"):
        occ_rows = (
            await session.execute(
                text(
                    """
                    SELECT so.state_id, so.occupier_id, so.progress, so.is_captured
                    FROM state_occupations so
                    JOIN wars w ON w.id = so.war_id
                    WHERE w.status = 'active' AND (so.is_captured = 1 OR so.progress > 0)
                    """
                )
            )
        ).all()
        for r in occ_rows:
            occ_c = countries.get(r[1])
            occ_map[r[0]] = {
                "tag": occ_c.tag if occ_c else f"ID:{r[1]}",
                "name": occ_c.name if occ_c else "Ismeretlen",
                "progress": round(float(r[2] or 0.0), 1),
                "captured": bool(r[3]),
            }
    # békebeli megszállás (/rp-gm megszallas); ha ugyanott háborús megszállás is van, az látszik
    from simulation.megszallas import ervenyes_megszallasok
    for m in await ervenyes_megszallasok(session):
        occ_c = countries.get(m.occupier_id)
        if occ_c and m.state_id not in occ_map:
            occ_map[m.state_id] = {"tag": occ_c.tag, "name": occ_c.name, "progress": 100.0, "captured": True, "beke": True}

    payload = []
    for st in states:
        owner = countries.get(st.country_id) if st.country_id else None
        pinfo = prov_agg.get(
            st.id,
            {
                "cont": 1,
                "terr": "plains",
                "res": {"steel": 0, "oil": 0, "aluminium": 0, "tungsten": 0, "chromium": 0, "rubber": 0, "coal": 0},
            },
        )
        occ = occ_map.get(st.id)
        payload.append(
            {
                "id": st.id,
                "hid": st.hoi4_state_id,
                "k": st.state_key or f"STATE_{st.hoi4_state_id}",
                "n": st.name or f"State #{st.hoi4_state_id}",
                "cid": st.country_id,
                "tag": owner.tag if owner else "NINCS",
                "cname": owner.name if owner else "Gazdátlan terület",
                "lord": (countries[owner.overlord_id].tag if owner and owner.overlord_id in countries else None),
                "lordn": (countries[owner.overlord_id].name if owner and owner.overlord_id in countries else None),
                "sub": (owner.subject_type if owner and owner.overlord_id in countries else None),
                "act": bool(owner.is_active) if owner else False,
                "occ": occ,
                "cont": pinfo["cont"],
                "terr": pinfo["terr"],
                "cat": st.category or "rural",
                "pop": int(st.current_population or st.base_population or 0),
                "dev": round(float(st.development_level or 3.0), 1),
                "inf": round(float(st.infrastructure or 3.0), 1),
                "res": pinfo["res"],
            }
        )
    return payload


_ICON_PATHS = {
    "globe": '<circle cx="12" cy="12" r="10"/><path d="M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20"/><path d="M2 12h20"/>',
    "map": '<path d="M14.106 5.553a2 2 0 0 0 1.788 0l3.659-1.83A1 1 0 0 1 21 4.619v12.764a1 1 0 0 1-.553.894l-4.553 2.277a2 2 0 0 1-1.788 0l-4.212-2.106a2 2 0 0 0-1.788 0l-3.659 1.83A1 1 0 0 1 3 19.381V6.618a1 1 0 0 1 .553-.894l4.553-2.277a2 2 0 0 1 1.788 0z"/><path d="M15 5.764v15"/><path d="M9 3.236v15"/>',
    "sliders": '<path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6"/>',
    "grid": '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/>',
    "flag": '<path d="M4 22V4a1 1 0 0 1 .4-.8A6 6 0 0 1 8 2c3 0 5 2 7.333 2q2 0 3.067-.8A1 1 0 0 1 20 4v10a1 1 0 0 1-.4.8A6 6 0 0 1 16 16c-3 0-5-2-8-2a6 6 0 0 0-4 1.528"/>',
    "swords": '<path d="M14.5 17.5 3 6V3h3l11.5 11.5"/><path d="m13 19 6-6"/><path d="m16 16 4 4"/><path d="m19 21 2-2"/><path d="M14.5 6.5 18 3h3v3l-3.5 3.5"/><path d="m5 14 4 4"/><path d="m7 17-3 3"/><path d="m3 19 2 2"/>',
    "scroll": '<path d="M15 12h-5"/><path d="M15 8h-5"/><path d="M19 17V5a2 2 0 0 0-2-2H4"/><path d="M8 21h12a2 2 0 0 0 2-2v-1a1 1 0 0 0-1-1H11a1 1 0 0 0-1 1v1a2 2 0 1 1-4 0V5a2 2 0 1 0-4 0v2a1 1 0 0 0 1 1h3"/>',
    "lock": '<rect width="18" height="11" x="3" y="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>',
    "mail": '<rect width="20" height="16" x="2" y="4" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/>',
    "skip": '<path d="m6 17 5-5-5-5"/><path d="m13 17 5-5-5-5"/>',
    "refresh": '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>',
    "info": '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>',
}


def _ic(name: str) -> str:
    """Díszítő SVG-ikon (Lucide), képernyőolvasónak rejtve."""
    return (f'<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{_ICON_PATHS[name]}</svg>')


def _render_page(title: str, body: str, is_admin: bool = False, flash: str = "", dateline: str = "") -> web.Response:
    flash_html = f'<div class="flash">{_esc(flash)}</div>' if flash else ""
    ctx = wj.AKTUALIS.get() or {}
    jatekos = ctx.get("jatekos")
    kilepes = """<form method="post" action="/logout" class="nav-form">
                <button type="submit" class="nav-logout">Kilépés</button>
            </form>"""
    if jatekos:
        sajat_link = f'<a href="/orszagom" class="nav-cta">Országom</a>'
    else:
        sajat_link = '<a href="/orszagom" class="nav-cta">Belépés Discorddal</a>'
    if is_admin:
        nav_links = f"""
            <a href="/">Térkép</a>
            <a href="/#states-section">Régiók</a>
            <a href="/kutatas">Kutatás</a>
            <a href="/valasztasok">Választások</a>
            <a href="/affairs">Ügyek és napló</a>
            {sajat_link if jatekos else ""}
            {kilepes}
        """
    else:
        # játékosnak a térkép, a választások, a saját techfája és a saját adatlapja
        nav_links = f"""
            <a href="/">Térkép</a>
            <a href="/valasztasok">Választások</a>
            <a href="/kutatas">Techfám</a>
            {sajat_link}
            {kilepes if jatekos else ""}
        """

    page = f"""<!doctype html>
<html lang="hu">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{_esc(title)} — Last Time</title>
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Cormorant+Garamond:ital,wght@0,600;0,700;1,600&family=Fira+Sans:wght@400;500;600&display=swap" rel="stylesheet">
  <style>
    :root {{
      --bg: #ece3cf; --card: #f6f0e1; --card-2: #e6dcc4; --border: #cdbf9f; --border-strong: #a8987a;
      --text: #2b2620; --muted: #6e6352; --accent: #8a2b24; --accent-ink: #fbf6ea; --gold: #9a6b1f;
      --primary: #2f5d3a; --green: #2f6b3c; --red: #9c2f28; --amber: #9a6b1f; --link: #8a2b24;
      --ink: #2b2620; --font-head: 'Cormorant Garamond', Georgia, 'Times New Roman', serif;
      --font-body: 'Fira Sans', system-ui, 'Segoe UI', sans-serif;
    }}
    * {{ box-sizing: border-box; }}
    html {{ -webkit-text-size-adjust: 100%; }}
    body {{ margin: 0; font-family: var(--font-body); font-size: 15px; line-height: 1.5; color: var(--text);
      background: var(--bg) radial-gradient(ellipse at top, #f3ecdb 0%, var(--bg) 60%) fixed; }}
    h1, h2, h3, h4 {{ font-family: var(--font-head); font-weight: 700; line-height: 1.15; color: var(--ink); }}
    h2 {{ font-size: 1.9rem; }} h3 {{ font-size: 1.55rem; }} h4 {{ font-size: 1.2rem; }}
    h2, h3, h4 {{ display: flex; align-items: baseline; gap: 10px; }}
    .count {{ font-family: var(--font-body); font-size: 0.85rem; font-weight: 500; color: var(--muted); }}
    .ic {{ width: 1em; height: 1em; flex: none; vertical-align: -0.125em; }}
    a {{ color: var(--link); text-underline-offset: 2px; }}
    header {{ background: var(--bg); border-bottom: 3px double var(--ink); padding: 14px 28px 10px; display: flex; justify-content: space-between; align-items: flex-end; flex-wrap: wrap; gap: 10px; }}
    header a.brand {{ color: var(--ink); text-decoration: none; font-family: var(--font-head); font-weight: 700; font-size: 2.3rem; line-height: 1; letter-spacing: 0.04em; }}
    nav {{ display: flex; align-items: center; flex-wrap: wrap; gap: 2px; }}
    nav a, .nav-logout {{ color: var(--text); font-weight: 500; font-size: 0.92rem; text-decoration: none; padding: 8px 12px; min-height: 40px; display: inline-flex; align-items: center; gap: 6px; border-bottom: 2px solid transparent; transition: border-color .15s, color .15s; }}
    nav a:hover {{ border-bottom-color: var(--accent); color: var(--accent); }}
    nav a.nav-cta {{ color: var(--accent); }}
    .nav-form {{ display: inline; margin: 0; }}
    .nav-logout {{ background: none; border: none; border-bottom: 2px solid transparent; color: var(--red); cursor: pointer; font-family: inherit; }}
    .nav-logout:hover {{ border-bottom-color: var(--red); }}
    .dateline {{ border-bottom: 1px solid var(--ink); padding: 6px 28px; font-size: 0.86rem; color: var(--muted); display: flex; flex-wrap: wrap; gap: 4px 18px; }}
    .dateline b {{ color: var(--ink); font-weight: 600; font-variant-numeric: tabular-nums; }}
    .dateline a {{ margin-left: auto; }}
    .container {{ max-width: 1480px; margin: 22px auto 40px; padding: 0 22px; }}
    .flash {{ background: #e3ecd9; border-left: 4px solid var(--primary); color: #22402a; padding: 10px 14px; margin-bottom: 18px; font-weight: 500; }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; margin-bottom: 18px; }}
    .two-col {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(min(430px, 100%), 1fr)); gap: 0 32px; }}
    .card {{ background: transparent; border: none; border-top: 1px solid var(--ink); padding: 14px 0 6px; margin-bottom: 26px; }}
    .card > h2:first-child, .card > h3:first-child, .card .toolbar h3 {{ margin-top: 0; }}
    .stat-label {{ color: var(--muted); font-size: 0.8rem; }}
    .stat-val {{ font-size: 1.4rem; font-weight: 600; color: var(--ink); font-variant-numeric: tabular-nums; }}
    .stat-sub {{ font-size: 0.82rem; color: var(--muted); }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; font-variant-numeric: tabular-nums; }}
    th, td {{ padding: 7px 10px; border-bottom: 1px solid var(--border); text-align: left; white-space: nowrap; }}
    th {{ color: var(--ink); font-family: var(--font-head); font-weight: 700; font-size: 1.02rem; border-bottom: 1.5px solid var(--ink); background: var(--bg); position: sticky; top: 0; }}
    tbody tr:nth-child(even) {{ background: rgba(255,255,255,0.28); }}
    tbody tr:hover {{ background: rgba(138,43,36,0.06); }}
    .badge {{ display: inline-block; padding: 1px 7px; font-size: 0.76rem; font-weight: 500; border: 1px solid var(--border-strong); color: var(--text); }}
    .badge-on {{ color: var(--green); border-color: var(--green); }}
    .badge-off {{ color: var(--muted); }}
    .badge-warn {{ color: var(--amber); border-color: var(--amber); }}
    .badge-war {{ color: var(--red); border-color: var(--red); }}
    .pos {{ color: var(--green); font-weight: 600; }}
    .neg {{ color: var(--red); font-weight: 600; }}
    input, select, textarea {{ background: #fbf7ec; color: var(--text); border: 1px solid var(--border-strong); border-radius: 2px; padding: 7px 10px; font-size: 0.9rem; font-family: inherit; width: 100%; min-height: 38px; transition: border-color .15s; }}
    input:hover, select:hover, textarea:hover {{ border-color: var(--ink); }}
    select {{ cursor: pointer; }}
    label {{ display: block; font-size: 0.82rem; color: var(--muted); margin-bottom: 4px; }}
    .form-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(185px, 1fr)); gap: 14px; }}
    .btn {{ display: inline-flex; align-items: center; justify-content: center; gap: 6px; background: var(--ink); color: #f6f0e1; border: 1px solid var(--ink); border-radius: 2px; padding: 7px 14px; min-height: 38px; font-weight: 500; font-family: inherit; cursor: pointer; text-decoration: none; font-size: 0.88rem; transition: background-color .15s, color .15s, border-color .15s; }}
    .btn:hover {{ background: var(--accent); border-color: var(--accent); }}
    .btn-ghost {{ background: transparent; color: var(--text); border: 1px solid var(--border-strong); }}
    .btn-ghost:hover {{ background: var(--card-2); border-color: var(--ink); color: var(--ink); }}
    .btn-ghost.active {{ background: var(--ink); color: #f6f0e1; border-color: var(--ink); }}
    .btn-danger {{ background: var(--red); border-color: var(--red); color: #fff; }}
    .btn-amber {{ background: var(--accent); border-color: var(--accent); color: var(--accent-ink); }}
    .btn-amber:hover {{ background: var(--ink); border-color: var(--ink); }}
    .btn-sm {{ padding: 4px 10px; min-height: 32px; font-size: 0.82rem; }}
    :focus-visible {{ outline: 2px solid var(--accent); outline-offset: 2px; }}
    input:focus-visible, select:focus-visible, textarea:focus-visible {{ outline-offset: 0; border-color: var(--accent); }}
    .toolbar {{ display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-bottom: 12px; }}
    .toolbar input, .toolbar select {{ max-width: 240px; }}
    .seg {{ display: inline-flex; border: 1px solid var(--ink); }}
    .seg .btn {{ border: none; border-right: 1px solid var(--ink); }}
    .seg .btn:last-child {{ border-right: none; }}
    .log-item {{ padding: 8px 0; border-bottom: 1px dotted var(--border-strong); font-size: 0.9rem; }}
    .log-item:last-child {{ border-bottom: none; }}
    .muted {{ color: var(--muted); }}
    th.num, td.num {{ text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }}
    .map-wrap {{ position: relative; background: #2c4f66; border: 1px solid var(--ink); outline: 1px solid var(--ink); outline-offset: 3px; margin: 4px; overflow: hidden; }}
    #worldMap {{ display: block; width: 100%; aspect-ratio: 5632 / 1800; height: auto; max-height: 80vh; min-height: 380px; cursor: grab; }}
    #worldMap:active {{ cursor: grabbing; }}
    #mapTooltip {{ position: absolute; pointer-events: none; background: #f6f0e1; color: var(--text); border: 1px solid var(--ink); padding: 8px 12px; font-size: 0.84rem; box-shadow: 3px 3px 0 rgba(43,38,32,0.25); display: none; z-index: 20; max-width: 290px; }}
    body {{ overflow-x: clip; }}
    .map-hero {{ width: 100vw; margin: -22px 0 22px calc(50% - 50vw); }}
    .map-hero.egyedul {{ margin-bottom: 0; }}
    .container:has(.map-hero.egyedul) {{ margin-bottom: 0; }}
    .map-hero .map-wrap {{ margin: 0; border: none; outline: none; border-bottom: 1px solid var(--ink); height: 80vh; background: #598497; }}
    .map-hero #worldMap {{ width: 100%; height: 100%; aspect-ratio: auto; max-height: none; min-height: 0; }}
    .map-panel {{ position: absolute; top: 12px; left: 12px; max-width: calc(100% - 24px); display: flex; flex-direction: column; gap: 6px;
      background: rgba(246, 240, 225, 0.94); border: 1px solid var(--ink); padding: 8px; box-shadow: 3px 3px 0 rgba(43,38,32,0.25); z-index: 10; }}
    .map-panel-row {{ display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }}
    .map-mobil {{ display: none; gap: 6px; }}
    .belepes {{ max-width: 480px; margin: 9vh auto; padding: 30px 32px 22px; background: #f6f0e1; border: 1px solid var(--ink);
      outline: 1px solid var(--ink); outline-offset: 4px; box-shadow: 6px 6px 0 rgba(43,38,32,.16); text-align: center; }}
    .belepes h2 {{ display: block; margin: 6px 0 10px; font-size: 2.1rem; }}
    .belepes p {{ color: var(--muted); }}
    .belepes-felirat {{ font-size: .74rem; letter-spacing: .16em; text-transform: uppercase; color: var(--accent); font-weight: 600; }}
    .belepes-gomb {{ display: inline-flex !important; align-items: center; justify-content: center; gap: 10px; width: 100%; min-height: 46px; margin-top: 6px; font-size: 1rem; }}
    .belepes-gomb .ic {{ width: 1.3em; height: 1.3em; }}
    .belepes-apro {{ font-size: .82rem; margin: 12px 0 0; }}
    .belepes-apro a {{ color: var(--muted); }}
    @media (max-width: 760px) {{
      .map-panel {{ right: 8px; left: 8px; top: 8px; padding: 6px; }}
      .map-panel .seg {{ display: none !important; }}
      .map-mobil {{ display: flex; }}
      .map-mobil select {{ flex: 1; min-width: 0; min-height: 40px; }}
      .map-info {{ left: 8px; right: 8px; bottom: 8px; font-size: 0.85rem; }}
    }}
    .map-panel .btn {{ min-height: 36px; }}
    .val-panel {{ width: 0; min-width: 100%; font-size: .84rem; }}
    .val-panel[hidden] {{ display: none; }}
    .val-fej {{ display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }}
    .val-fej select {{ width: auto; min-height: 36px; }}
    .val-jel {{ display: flex; justify-content: space-between; gap: 12px; margin-top: 6px; }}
    .val-jel div {{ min-width: 0; line-height: 1.25; }} .val-jel div:nth-child(n+2):not(:last-child) {{ text-align: center; }}
    .val-jel div:last-child {{ text-align: right; }}
    .val-jel strong {{ display: block; font-family: var(--font-head); font-size: 1.1rem; overflow-wrap: anywhere; }}
    .val-jel b {{ font-family: var(--font-head); font-size: 1.5rem; font-variant-numeric: lining-nums; }}
    .map-info .val-allamok {{ display: flex; flex-wrap: wrap; gap: 2px 18px; font-size: .84rem; }}
    .hab-cim {{ font-family: var(--font-head); font-size: 1.15rem; margin-top: 6px; }}
    .hab-felek {{ display: grid; grid-template-columns: 1fr auto 1fr; gap: 8px; margin-top: 8px; align-items: start; }}
    .hab-fej {{ font-size: .72rem; letter-spacing: .08em; text-transform: uppercase; color: var(--muted); margin-bottom: 2px; }}
    .hab-vs {{ align-self: center; font-size: .9rem; }}
    .hab-orsz {{ display: flex; align-items: center; gap: 6px; margin: 3px 0; line-height: 1.2; }}
    .hab-orsz.jobb {{ justify-content: flex-end; text-align: right; }}
    .hab-orsz .vezeto {{ font-weight: 700; }}
    .hab-z {{ border: 1px solid rgba(0,0,0,.35); vertical-align: middle; flex: none; }}
    .hab-sav {{ position: relative; display: flex; height: 14px; border: 1px solid var(--ink); margin: 8px 0 2px; background: #e9e2cf; }}
    .hab-sav.vekony {{ height: 6px; margin: 4px 0 0; }}
    .hab-sav::after {{ content: ""; position: absolute; left: 50%; top: -4px; bottom: -4px; border-left: 2px solid var(--ink); }}
    .hab-szam {{ display: flex; justify-content: space-between; align-items: baseline; font-size: .8rem; color: var(--muted); }}
    .hab-szam b {{ font-family: var(--font-head); font-size: 1.05rem; color: var(--ink); font-variant-numeric: lining-nums; }}
    .hab-sor {{ display: block; width: 100%; text-align: left; background: none; border: 0; border-top: 1px dotted var(--border-strong);
      padding: 8px 2px; margin: 0; cursor: pointer; font: inherit; color: inherit; min-height: 44px; }}
    .hab-sor:hover, .hab-sor:focus-visible {{ background: rgba(43,38,32,.06); }}
    .hab-sor-nev {{ display: block; font-weight: 700; }}
    .hab-sor-felek {{ display: grid; grid-template-columns: 1fr auto 1fr; gap: 6px; align-items: center; font-size: .8rem; margin-top: 2px; }}
    .hab-sor-felek .hab-z {{ margin-right: 2px; }}
    .val-sav {{ position: relative; display: flex; height: 16px; border: 1px solid var(--ink); margin: 6px 0; }}
    .val-sav::after {{ content: ""; position: absolute; left: 50%; top: -5px; bottom: -5px; border-left: 2px dashed var(--ink); }}
    .map-modes .btn.active, .map-panel .seg .btn.active {{ background: var(--ink); color: var(--bg); }}
    .map-info {{ position: absolute; left: 12px; right: 12px; bottom: 12px; margin: 0 !important; padding: 8px 12px !important;
      background: rgba(246, 240, 225, 0.95); border: 1px solid var(--ink) !important; box-shadow: 3px 3px 0 rgba(43,38,32,0.25); z-index: 10; }}
    #selectedStateBar {{ margin-top: 12px; padding: 8px 0; border-top: 1px dotted var(--border-strong); display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; font-size: 0.9rem; }}
    .swatch {{ display: inline-block; width: 10px; height: 10px; margin-right: 6px; vertical-align: middle; border: 1px solid rgba(0,0,0,0.35); }}
    code {{ font-size: 0.85em; background: var(--card-2); padding: 1px 5px; }}
    @media (max-width: 640px) {{
      header {{ padding: 10px 14px 8px; }}
      header a.brand {{ font-size: 1.8rem; }}
      .dateline {{ padding: 6px 14px; }}
      .dateline a {{ margin-left: 0; }}
      .container {{ padding: 0 12px; }}
      #worldMap {{ min-height: 300px; }}
      .toolbar input, .toolbar select {{ max-width: none; }}
      .seg {{ display: grid; grid-template-columns: repeat(3, 1fr); width: 100%; }}
      .seg .btn {{ border-bottom: 1px solid var(--ink); }}
      .seg .btn:nth-child(3n) {{ border-right: none; }}
    }}
    @media (prefers-reduced-motion: reduce) {{
      * {{ transition: none !important; animation: none !important; }}
    }}
  </style>
</head>
<body>
  <header>
    <a class="brand" href="/">Last Time</a>
    <nav>{nav_links}</nav>
  </header>
  {dateline}
  <div class="container">
    {flash_html}
    {body}
  </div>
</body>
</html>"""
    return web.Response(text=page, content_type="text/html")


TECH_ICONS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "tech_icons")
TECH_ICON_FILES = set()
if os.path.isdir(TECH_ICONS_DIR):
    for _d, _sub, _files in os.walk(TECH_ICONS_DIR):
        for _f in _files:
            TECH_ICON_FILES.add(os.path.relpath(os.path.join(_d, _f), TECH_ICONS_DIR).replace(os.sep, "/"))

KEPEK_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "kepek")
MAP_ASSETS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "map")
_MAP_JSON_CACHE: dict = {}


def _map_json(name: str) -> str:
    """A data/map alatti kis JSON-ok (országszínek, -nevek) beágyazáshoz; ha nincs meg, üres objektum."""
    if name not in _MAP_JSON_CACHE:
        try:
            with open(os.path.join(MAP_ASSETS_DIR, name), encoding="utf-8") as f:
                _MAP_JSON_CACHE[name] = json.dumps(json.load(f), ensure_ascii=False).replace("</", "<\\/")
        except (OSError, ValueError):
            _MAP_JSON_CACHE[name] = "{}"
    return _MAP_JSON_CACHE[name]


@web.middleware
async def auth_middleware(request: web.Request, handler):
    jatekos = wj.suti_olvas(request)
    request["lt_jatekos"] = jatekos
    request["lt_admin"] = _jelszavas_admin(request) or bool(jatekos and await wj.gm_e(jatekos["id"]))
    wj.AKTUALIS.set({"jatekos": jatekos, "admin": request["lt_admin"]})
    public_paths = ("/", "/api/state", "/api/states", "/api/valasztas", "/login", "/logout", "/health", "/kutatas", "/valasztasok",
                    "/orszagom", "/auth/discord", "/auth/callback", "/kepek-forrasa")
    if request.path in public_paths or request.path.startswith(("/map-assets/", "/tech-icons/", "/kepek/", "/api/player/")):
        return await handler(request)
    if not _is_authenticated(request):
        raise web.HTTPFound("/login")
    return await handler(request)


async def handle_health(request: web.Request) -> web.Response:
    return web.json_response({"status": "ok"})


async def handle_login(request: web.Request) -> web.Response:
    error = ""
    if request.method == "POST":
        data = await request.post()
        pw = str(data.get("password", ""))
        if hmac.compare_digest(pw, WEB_PASSWORD):
            resp = web.HTTPFound("/")
            resp.set_cookie(COOKIE_NAME, _make_token(WEB_PASSWORD), httponly=True, samesite="Lax", max_age=86400 * 7)
            raise resp
        error = "Hibás jelszó."

    err_html = f'<p style="color:#ef4444;font-weight:600;">{_esc(error)}</p>' if error else ""
    html_body = f"""
    <div class="card" style="max-width:420px;margin:60px auto;border-bottom:1px solid var(--ink);">
      <h2 style="margin-top:0;">Játékvezetői belépés</h2>
      <p style="color:var(--muted);font-size:0.88rem;">A térképet bárki megnézheti. Országot szerkeszteni, régiót átadni és kört zárni csak a játékvezető tud. GM ranggal a <a href="/auth/discord">Discordos belépés</a> is elég.</p>
      {err_html}
      <form method="post" action="/login">
        <label>Jelszó</label>
        <input type="password" name="password" autofocus required>
        <div style="margin-top:14px;">
          <button class="btn" type="submit" style="width:100%;">Belépés</button>
        </div>
      </form>
    </div>"""
    return _render_page("Belépés", html_body, is_admin=False)


async def handle_logout(request: web.Request) -> web.Response:
    if request.method != "POST":
        raise web.HTTPFound("/")
    resp = web.HTTPFound("/")
    resp.del_cookie(COOKIE_NAME)
    resp.del_cookie(wj.SUTI)
    raise resp


async def handle_api_state(request: web.Request) -> web.Response:
    async with get_session() as session:
        gs = await session.scalar(select(GameState).limit(1))
        countries = (await session.scalars(select(Country).order_by(desc(Country.is_active), desc(Country.gdp)))).all()
        cur_round = gs.current_round if gs else 0
        start_year = gs.start_year if gs else 1921
        years_per_round = gs.game_years_per_round if gs else 0.5
        game_year = start_year + (cur_round * years_per_round)
        return web.json_response({
            "current_round": cur_round,
            "game_year": round(game_year, 1),
            "era_name": gs.era_name if gs else "1919–1939",
            "countries_total": len(countries),
            "countries_active": sum(1 for c in countries if c.is_active),
        })


async def handle_api_states(request: web.Request) -> web.Response:
    async with get_session() as session:
        states_data = await _collect_states_payload(session)
        return web.json_response({"states": states_data})


async def _player_info(request: web.Request) -> dict:
    """Az ország játékosának neve és profilképe Discordról, gyorsítótárazva."""
    tag = request.match_info["tag"].upper()
    async with get_session() as session:
        uid = await session.scalar(select(Country.discord_user_id).where(Country.tag == tag))
    if uid is None:
        raise web.HTTPNotFound()

    async with _PLAYER_LOCK:
        cached = _PLAYER_CACHE.get(uid)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        info, ttl = {"name": None, "image": None, "type": None}, 60
        bot = request.app.get(BOT_KEY)
        if bot is not None:
            try:
                user = bot.get_user(uid) or await asyncio.wait_for(bot.fetch_user(uid), 10)
                info["name"], ttl = user.display_name, 1800
                asset = user.display_avatar.with_size(128).with_static_format("png")
                info["image"] = await asyncio.wait_for(asset.read(), 10)
                info["type"] = "image/gif" if info["image"][:3] == b"GIF" else "image/png"
            except Exception as exc:  # a panel profilkép nélkül is használható
                logger.warning("Nem sikerült lekérni a játékos profilját (%s): %s", tag, exc)
                ttl = 60
        _PLAYER_CACHE[uid] = (time.monotonic() + ttl, info)
        return info


async def handle_player(request: web.Request) -> web.Response:
    info = await _player_info(request)
    return web.json_response({"name": info["name"], "avatar": info["image"] is not None})


async def handle_player_avatar(request: web.Request) -> web.Response:
    # saját címről szolgáljuk ki, mert a Discord kép-linkje tartalmazná a játékos azonosítóját
    info = await _player_info(request)
    if info["image"] is None:
        raise web.HTTPNotFound()
    return web.Response(body=info["image"], content_type=info["type"], headers={"Cache-Control": "public, max-age=900"})


async def handle_state_transfer(request: web.Request) -> web.Response:
    """Admin: Egy State (régió) tulajdonjogának átadása másik országnak."""
    data = await request.post()
    try:
        state_id = _parse_int(data.get("state_id"), 0, min_val=1)
    except (ValueError, TypeError):
        raise web.HTTPFound("/?msg=Hibas+regio+ID#states-section")

    target_tag = str(data.get("target_tag", "")).strip().upper()
    async with _ADMIN_WRITE_LOCK:
        async with get_session() as session:
            st = await session.get(State, state_id)
            if not st:
                raise web.HTTPFound("/?msg=Regio+nem+talalhato#states-section")

            if target_tag in ("", "NONE", "NINCS"):
                st.country_id = None
                msg = f"{st.name}+gazdatlanna+teve"
            else:
                target_c = await session.scalar(select(Country).where(Country.tag == target_tag))
                if not target_c:
                    raise web.HTTPFound("/?msg=Celorszag+nem+talalhato#states-section")
                st.country_id = target_c.id
                msg = f"{st.name}+atadva+{target_c.tag}+reszere"
            if st.hoi4_state_id == 608:  # Peking: a „Kínai Köztársaság” név a birtokosé
                from simulation.kina_nev import pekingi_nev_frissites
                await session.flush()
                await pekingi_nev_frissites(session)

    raise web.HTTPFound(f"/?msg={msg}#states-section")


async def handle_dashboard(request: web.Request) -> web.Response:
    is_admin = _is_authenticated(request)
    jatekos = _jatekos(request)
    sajat_uid = jatekos["id"] if jatekos else None
    flash = request.query.get("msg", "")
    only_active = request.query.get("active", "1") == "1"

    async with get_session() as session:
        gs = await session.scalar(select(GameState).limit(1))
        all_countries = (
            await session.scalars(select(Country).order_by(desc(Country.is_active), desc(Country.gdp)))
        ).all()
        all_country_map = {c.id: c for c in all_countries}
        countries = [c for c in all_countries if c.is_active] if only_active else all_countries

        total_countries = len(all_countries)
        active_count = sum(1 for c in all_countries if c.is_active)
        pending_affairs = await session.scalar(
            select(func.count(InternalAffair.id)).where(InternalAffair.status == "pending")
        ) or 0

        states_payload = await _collect_states_payload(session)
        state_count_by_cid: dict[int, int] = {}
        for st in states_payload:
            if st["cid"]:
                state_count_by_cid[st["cid"]] = state_count_by_cid.get(st["cid"], 0) + 1

        pol_map = {}
        if await _table_exists(session, "political_profiles"):
            partnevek = {}
            if await _table_exists(session, "political_parties"):
                for r in (await session.execute(text("SELECT country_id, short, name FROM political_parties"))).all():
                    partnevek[(r[0], r[1])] = r[2]
            for r in (await session.execute(text("SELECT country_id, political_power, ruling_party FROM political_profiles"))).all():
                pol_map[r[0]] = {"pp": r[1], "party": partnevek.get((r[0], r[2]), r[2])}

        mil_map = {}
        if await _table_exists(session, "military_units"):
            for r in (
                await session.execute(
                    text("SELECT country_id, SUM(active_count), SUM(reserve_count), SUM(training_count) FROM military_units GROUP BY country_id")
                )
            ).all():
                mil_map[r[0]] = {"act": r[1] or 0, "res": r[2] or 0, "trn": r[3] or 0}

        wars = []
        if await _table_exists(session, "wars"):
            wars = (
                await session.execute(
                    text("""
                        SELECT w.id, w.name, w.battle_turn, w.attacker_war_score, w.defender_war_score,
                               ca.tag, cb.tag
                        FROM wars w
                        LEFT JOIN countries ca ON w.attacker_id = ca.id
                        LEFT JOIN countries cb ON w.defender_id = cb.id
                        WHERE w.status = 'active'
                        ORDER BY w.id DESC
                    """)
                )
            ).all()

        # nyilvános háborús áttekintés (HOI4-szerűen): oldalak, pontszám, kimerültség, megszállások.
        # Hadseregek és frontra küldött erők nincsenek benne, az hírszerzési adat.
        wars_payload = []
        if await _table_exists(session, "wars"):
            hab_sorok = (await session.execute(text(
                "SELECT id, name, casus_belli, started_round, battle_turn, attacker_war_score, defender_war_score, "
                "attacker_exhaustion, defender_exhaustion, attacker_id, defender_id FROM wars "
                "WHERE status = 'active' ORDER BY id"))).all()
            resztvevok: dict[int, list] = {}
            if hab_sorok and await _table_exists(session, "war_participants"):
                for r in (await session.execute(text(
                        "SELECT war_id, country_id, side, is_leader FROM war_participants ORDER BY war_id, id"))).all():
                    resztvevok.setdefault(r[0], []).append(r)
            megsz: dict[int, list] = {}
            if hab_sorok and await _table_exists(session, "state_occupations"):
                for r in (await session.execute(text(
                        "SELECT so.war_id, s.hoi4_state_id, s.name, so.occupier_id, so.progress, so.is_captured "
                        "FROM state_occupations so JOIN states s ON s.id = so.state_id"))).all():
                    megsz.setdefault(r[0], []).append(r)
            ev0 = gs.start_year if gs else 1921
            evk = gs.game_years_per_round if gs else 1.0
            for w in hab_sorok:
                tag = lambda cid: all_country_map[cid].tag if cid in all_country_map else None
                oldal = {"attacker": [], "defender": []}
                for r in sorted(resztvevok.get(w[0], []), key=lambda r: not r[3]):
                    t = tag(r[1])
                    if t and r[2] in oldal and t not in oldal[r[2]]:
                        oldal[r[2]].append(t)
                for s, fo in (("attacker", w[9]), ("defender", w[10])):
                    t = tag(fo)
                    if t and t not in oldal[s]:
                        oldal[s].insert(0, t)
                    elif t:  # a hadüzenő/megtámadott ország álljon elöl
                        oldal[s].remove(t)
                        oldal[s].insert(0, t)
                tamado = set(oldal["attacker"])
                occ = []
                for r in megsz.get(w[0], []):
                    t = tag(r[3])
                    occ.append({"hid": r[1], "n": r[2], "o": "a" if t in tamado else "d",
                                "p": round(float(r[4] or 0)), "c": bool(r[5])})
                wars_payload.append({
                    "id": w[0], "nev": w[1], "cb": w[2] or "", "ev": round(ev0 + (w[3] or 0) * evk),
                    "utem": w[4] or 0, "pa": round(float(w[5] or 0), 1), "pd": round(float(w[6] or 0), 1),
                    "ka": round(float(w[7] or 0) * 100), "kd": round(float(w[8] or 0) * 100),
                    "a": oldal["attacker"], "d": oldal["defender"], "occ": occ,
                })
        wars_json = json.dumps(wars_payload, ensure_ascii=False).replace("</", "<\\/")

        treaties = (
            await session.scalars(
                select(Treaty).where(Treaty.is_active == True).order_by(desc(Treaty.id)).limit(15)
            )
        ).all()

        recent_logs = (
            await session.scalars(select(RoundLog).where(RoundLog.event_type != "AI_TURN").order_by(desc(RoundLog.id)).limit(15))
        ).all()
        from utils.arculat import arculat_mind, vezeto_szoveg
        arc_mind = await arculat_mind(session, all_countries)
        arculat_json = json.dumps({t: {"z": a["zaszlo"] or "", "v": vezeto_szoveg(a)} for t, a in arc_mind.items()},
                                  ensure_ascii=False).replace("</", "<\\/")

        world_gdp = sum((c.gdp or 0.0) for c in countries)
        cur_round = gs.current_round if gs else 0
        era_name = gs.era_name if gs else "1919–1939"
        start_year = gs.start_year if gs else 1921
        years_per_round = gs.game_years_per_round if gs else 0.5
        round_days = gs.round_duration_days if gs else 1.0
        game_year = start_year + (cur_round * years_per_round)

        rows = []
        for c in countries:
            status_badge = '<span class="badge badge-on">Játékos</span>' if c.is_active else '<span class="badge badge-off">NPC</span>'
            gr = (c.gdp_growth_rate or 0.0) * 100.0
            gr_cls = "pos" if gr >= 0 else "neg"
            pol = pol_map.get(c.id, {})
            pp_str = f"{float(pol.get('pp', 50.0)):.0f} PP"
            party_str = f"<br><small style='color:var(--muted)'>{_esc(pol['party'])}</small>" if pol.get("party") else ""
            mil = mil_map.get(c.id, {"act": 0, "res": 0, "trn": 0})
            sym = c.currency_symbol or "$"
            st_cnt = state_count_by_cid.get(c.id, 0)

            lathato = is_admin or (sajat_uid is not None and str(c.discord_user_id or "") == str(sajat_uid))
            titok = '<td class="muted" title="Csak az ország vezetője és a játékvezető látja">—</td>'
            admin_cols = ""
            if is_admin:
                leader = f"<code>{_esc(c.discord_user_id)}</code>" if c.discord_user_id else "<span class='muted'>—</span>"
                admin_cols = f"""
                    <td>{leader}</td>
                    <td><a class="btn btn-sm" href="/country/{_esc(c.tag)}">Szerkesztés</a></td>
                """

            rows.append(f"""
                <tr>
                  <td>
                    {f'<img src="/kepek/{_esc(arc_mind[c.tag]["zaszlo"])}" alt="" style="height:14px;border:1px solid rgba(0,0,0,.3);vertical-align:-2px;margin-right:6px">' if arc_mind.get(c.tag, {}).get("zaszlo") else f'<span class="swatch" data-tag-swatch="{_esc(c.tag)}"></span>'}
                    <strong>{_esc(c.tag)}</strong> — {_esc(c.name)} {status_badge}
                    {f'<br><small class="muted">{_esc(vezeto_szoveg(arc_mind[c.tag]))}</small>' if arc_mind.get(c.tag, {}).get("nev") else ""}
                  </td>
                  <td><a href="#states-section" onclick="focusCountryStates('{_esc(c.tag)}')" style="color:var(--accent);font-weight:700;text-decoration:none;">{st_cnt} régió</a></td>
                  <td>{_esc(_GOV_HU.get(c.government_type, c.government_type))}<br><small style="color:var(--muted)">{_esc(_ECON_HU.get(c.economic_system, c.economic_system))}</small>{party_str}</td>
                  <td>{_fmt_money(c.gdp, sym)} <span class="{gr_cls}">({gr:+.1f}%)</span></td>
                  {f"""<td>{_fmt_money(c.treasury, sym)}<br><small style="color:var(--muted)">Adósság: {_fmt_money(c.national_debt, sym)}</small></td>
                  <td>{(c.tax_rate or 0)*100:.0f}%</td>
                  <td>{(c.stability or 0)*100:.0f}%</td>
                  <td>{(c.corruption or 0)*100:.0f}%</td>
                  <td><strong>{pp_str}</strong></td>""" if lathato else titok * 5}
                  <td>T:{(c.technology_level or 0):.1f} | I:{(c.infrastructure_level or 0):.1f}</td>
                  {f"<td>{mil['act']} akt. / {mil['res']} tart.</td>" if lathato else titok}
                  {admin_cols}
                </tr>""")

        toggle_link = (
            f'<a class="btn btn-sm" href="/?active=0">Összes ország mutatása ({total_countries})</a>'
            if only_active else
            '<a class="btn btn-sm" href="/?active=1">Csak aktív országok</a>'
        )

        # Ország-opciók a State szűrőhöz és admin átadáshoz
        owner_filter_opts = ['<option value="">Minden ország</option>', '<option value="NINCS">Gazdátlan területek</option>']
        transfer_country_opts = ['<option value="NINCS">— Gazdátlan —</option>']
        for c in sorted(all_countries, key=lambda x: _hu_key(x.name or x.tag)):
            cnt = state_count_by_cid.get(c.id, 0)
            if cnt:
                owner_filter_opts.append(f'<option value="{_esc(c.tag)}">{_esc(c.name)} ({cnt})</option>')
        for c in sorted(all_countries, key=lambda x: x.tag):
            transfer_country_opts.append(
                f'<option value="{_esc(c.tag)}">{_esc(c.tag)} — {_esc(c.name)}</option>'
            )

        admin_panel_html = ""
        if is_admin:
            admin_panel_html = f"""
            {'<div class="flash" style="border-left-color:var(--amber);background:#f3e6c8;color:#5a3f0f">A webes jelszó még az alapértelmezett. Állíts be sajátot a <code>.env</code> fájlban (<code>WEB_ADMIN_PASSWORD</code>), mielőtt a weboldal kívülről is elérhető lesz.</div>' if WEB_PASSWORD == "rpadmin2026" else ''}
            <div class="card">
              <h3 style="margin-top:0;">Játékállapot és körök</h3>
              <form method="post" action="/gamestate/update" class="form-grid" style="align-items:end;">
                <div><label>Körszám</label><input type="number" name="current_round" value="{cur_round}"></div>
                <div><label>Korszak neve</label><input type="text" name="era_name" value="{_esc(era_name)}"></div>
                <div><label>Kezdőév</label><input type="number" name="start_year" value="{start_year}"></div>
                <div><label>Év / kör</label><input type="number" step="0.1" name="game_years_per_round" value="{years_per_round}"></div>
                <div><label>Körhossz (nap)</label><input type="number" step="0.5" name="round_duration_days" value="{round_days}"></div>
                <div><button class="btn" type="submit">Mentés</button></div>
              </form>
              <form method="post" action="/round/close" style="margin-top:12px;" onsubmit="return confirm('Biztosan lezárod a #{cur_round}. kört és lefuttatod a teljes szimulációt?');">
                <button class="btn btn-amber" type="submit">Kör lezárása</button>
              </form>
            </div>"""

        wars_html = "".join(
            f'<div class="log-item"><span class="badge badge-war">HÁBORÚ #{w[0]}</span> <strong>{_esc(w[1])}</strong> — {_esc(w[5])} vs {_esc(w[6])} (Ütem #{w[2]}, Pont: {float(w[3] or 0):.0f}:{float(w[4] or 0):.0f})</div>'
            for w in wars
        )
        treaties_html = "".join(
            f'<div class="log-item"><span class="badge">{_esc(t.treaty_type)}</span> <strong>{_esc(all_country_map.get(t.country_a_id).tag if all_country_map.get(t.country_a_id) else t.country_a_id)}</strong> ↔ <strong>{_esc(all_country_map.get(t.country_b_id).tag if all_country_map.get(t.country_b_id) else t.country_b_id)}</strong>'
            + (f' <small style="color:var(--muted)">(Lejár: #{t.expires_round})</small>' if t.expires_round else '')
            + '</div>'
            for t in treaties
        )
        logs_html = "".join(
            f'<div class="log-item"><strong>[Kör #{lg.round_number}] {_esc(all_country_map.get(lg.country_id).tag if lg.country_id and all_country_map.get(lg.country_id) else "VILÁG")}:</strong> {_esc(lg.description)}</div>'
            for lg in recent_logs
        )

        occupied_count = sum(1 for s in states_payload if s["occ"])
        dl = [f'<span><b>{game_year:.0f}</b>, {cur_round}. kör</span>',
              f'<span><b>{total_countries}</b> ország' + (f', ebből <b>{active_count}</b> játékosé' if active_count else '') + '</span>',
              f'<span><b>{len(states_payload)}</b> régió' + (f', <b>{occupied_count}</b> megszállva' if occupied_count else '') + '</span>']
        if wars_payload:
            dl.append(f'<a href="#" onclick="setMode(\'war\');return false;"><b>{len(wars_payload)}</b> háború folyik</a>')
        if treaties:
            dl.append(f'<span><b>{len(treaties)}</b> érvényes szerződés</span>')
        if pending_affairs and is_admin:
            dl.append(f'<a href="/affairs"><b>{pending_affairs}</b> ügy vár döntésre</a>')
        dateline_html = '<div class="dateline">' + "".join(dl) + '</div>'

        admin_th = "<th>Discord ID</th><th>Művelet</th>" if is_admin else ""
        colspan = 13 if is_admin else 11

        countries_json = json.dumps(
            {c.tag: profile.country_payload(c, pol_map.get(c.id, {}).get("party"), arc_mind.get(c.tag)) for c in all_countries}, ensure_ascii=False
        ).replace("</", "<\\/")
        states_json = json.dumps(states_payload, ensure_ascii=False).replace("</", "<\\/")
        # régió- és országtábla, háborúk, napló: csak a játékvezetőnek
        admin_kartyak = (f"""
        <div class="card" id="states-section">
          <div class="toolbar">
            <h3 style="margin:0;margin-right:auto;">Régiók <span class="count"><span id="stateMatchCount">{len(states_payload)}</span> találat</span></h3>
            <input type="text" id="stateSearch" aria-label="Régió keresése" placeholder="Régió vagy ország neve" oninput="renderStatesTable(1)">
            <select id="stateOwnerFilter" onchange="renderStatesTable(1)">
              {''.join(owner_filter_opts)}
            </select>
            <select id="stateContFilter" onchange="renderStatesTable(1)" style="max-width:175px;">
              <option value="">Minden kontinens</option>
              <option value="1">Európa</option>
              <option value="7">Közel-Kelet</option>
              <option value="6">Ázsia</option>
              <option value="5">Afrika</option>
              <option value="2">Észak-Amerika</option>
              <option value="3">Dél-Amerika</option>
              <option value="4">Óceánia</option>
              <option value="OCC">Csak a megszálltak</option>
            </select>
          </div>
          <div style="overflow-x:auto;">
            <table>
              <thead>
                <tr>
                  <th>Régió</th>
                  <th>Tulajdonos</th>
                  <th>Hol</th>
                  <th class="num">Lakosság</th>
                  <th class="num">Fejlettség</th>
                  <th class="num">Infrastruktúra</th>
                  <th>Nyersanyag</th>
                  {'<th>Átadás (admin)</th>' if is_admin else ''}
                </tr>
              </thead>
              <tbody id="statesTableBody"></tbody>
            </table>
          </div>
          <div class="toolbar" style="margin-top:10px;margin-bottom:0;justify-content:space-between;">
            <span id="statePageInfo" style="color:var(--muted);font-size:0.84rem;"></span>
            <div style="display:flex;gap:6px;">
              <button type="button" class="btn btn-sm btn-ghost" onclick="changeStatePage(-1)">← Előző</button>
              <button type="button" class="btn btn-sm btn-ghost" onclick="changeStatePage(1)">Következő →</button>
            </div>
          </div>
        </div>

        <div class="card">
          <div class="toolbar">
            <h3 style="margin:0;margin-right:auto;">Országok <span class="count">{len(countries)}</span></h3>
            <input type="text" id="searchBox" aria-label="Ország keresése" placeholder="Országnév vagy kód" onkeyup="filterTable()">
            {toggle_link}
            <a class="btn btn-sm" href="/">Frissítés</a>
          </div>
          <div style="overflow-x:auto;">
            <table id="countryTable">
              <thead>
                <tr>
                  <th>Ország</th><th>Terület</th><th>Rendszer / Párt</th><th>GDP (Növ.)</th><th>Kincstár / Adósság</th>
                  <th>Adó</th><th>Stab.</th><th>Korr.</th><th>PP</th><th>Tech / Infra</th><th>Haderő</th>{admin_th}
                </tr>
              </thead>
              <tbody>
                {''.join(rows) if rows else f'<tr><td colspan="{colspan}">Nincs megjeleníthető ország.</td></tr>'}
              </tbody>
            </table>
          </div>
        </div>

        <div class="two-col">
          <div class="card">
            <h3 style="margin-top:0;">Háborúk és szerződések</h3>
            {(wars_html + treaties_html) if (wars_html or treaties_html) else '<div class="log-item">Nincs aktív háború vagy szerződés.</div>'}
          </div>
          <div class="card">
            <h3 style="margin-top:0;">Legutóbbi események</h3>
            {logs_html if logs_html else '<div class="log-item">Még nincs rögzített esemény.</div>'}
          </div>
        </div>

""") if is_admin else ""

        body = f"""
        <section class="map-hero{'' if is_admin else ' egyedul'}" aria-label="Világtérkép">
          <div class="map-wrap">
            <canvas id="worldMap"></canvas>
            <div id="mapTooltip"></div>
            <div class="map-panel">
              <div class="seg map-modes" role="group" aria-label="Térképmód">
                <button type="button" class="btn btn-sm btn-ghost active" data-mode="owner" onclick="setMode('owner', this)">Politikai</button>
                <button type="button" class="btn btn-sm btn-ghost" data-mode="players" onclick="setMode('players', this)">Foglaltság</button>
                <button type="button" class="btn btn-sm btn-ghost" data-mode="subject" onclick="setMode('subject', this)">Alárendeltség</button>
                <button type="button" class="btn btn-sm btn-ghost" data-mode="clique" onclick="setMode('clique', this)">Klikkek</button>
                <button type="button" class="btn btn-sm btn-ghost" data-mode="war" onclick="setMode('war', this)">Háborúk</button>
                <button type="button" class="btn btn-sm btn-ghost" data-mode="resources" onclick="setMode('resources', this)">Nyersanyagok</button>
                <button type="button" class="btn btn-sm btn-ghost" data-mode="ethnic" onclick="setMode('ethnic', this)">Etnikumok</button>
                <button type="button" class="btn btn-sm btn-ghost" data-mode="religion" onclick="setMode('religion', this)">Vallások</button>
                <button type="button" class="btn btn-sm btn-ghost" data-mode="election" onclick="setMode('election', this)">Választások</button>
              </div>
              <div class="map-mobil">
                <select id="mapColorMode" aria-label="Térképmód" onchange="setMode(this.value)">
                  <option value="owner">Politikai</option><option value="players">Foglaltság</option><option value="subject">Alárendeltség</option><option value="clique">Klikkek</option>
                  <option value="war">Háborúk</option><option value="resources">Nyersanyagok</option>
                  <option value="ethnic">Etnikumok</option><option value="religion">Vallások</option>
                  <option value="election">Választások</option>
                </select>
                <select id="mapRegionSel" aria-label="Térképnézet" onchange="setRegion(this.value, document.querySelector('[data-region=&quot;' + this.value + '&quot;]'))">
                  <option value="world">Világ</option><option value="europe">Európa</option><option value="mideast">Közel-Kelet</option>
                  <option value="asia">Ázsia</option><option value="africa">Afrika</option><option value="americas">Amerika</option>
                </select>
              </div>
              <div class="map-panel-row">
                <div class="seg" role="group" aria-label="Térképnézet">
                  <button type="button" class="btn btn-sm btn-ghost active" data-region="world" onclick="setRegion('world', this)">Világ</button>
                  <button type="button" class="btn btn-sm btn-ghost" data-region="europe" onclick="setRegion('europe', this)">Európa</button>
                  <button type="button" class="btn btn-sm btn-ghost" data-region="mideast" onclick="setRegion('mideast', this)">Közel-Kelet</button>
                  <button type="button" class="btn btn-sm btn-ghost" data-region="asia" onclick="setRegion('asia', this)">Ázsia</button>
                  <button type="button" class="btn btn-sm btn-ghost" data-region="africa" onclick="setRegion('africa', this)">Afrika</button>
                  <button type="button" class="btn btn-sm btn-ghost" data-region="americas" onclick="setRegion('americas', this)">Amerika</button>
                </div>
                <select id="resFilter" aria-label="Nyersanyag" onchange="drawMap()" style="display:none;">
                  <option value="all">Minden nyersanyag</option>
                  <option value="steel">Acél</option>
                  <option value="oil">Olaj</option>
                  <option value="aluminium">Alumínium</option>
                  <option value="rubber">Gumi</option>
                  <option value="tungsten">Volfrám</option>
                  <option value="chromium">Króm</option>
                  <option value="coal">Szén</option>
                </select>
              </div>
              <div id="valPanel" class="val-panel" hidden></div>
              <div id="resLegend" style="display:none;flex-wrap:wrap;gap:4px 12px;font-size:0.8rem;color:var(--muted);"></div>
            </div>
            <div id="selectedStateBar" class="map-info">
              <span class="muted">Kattints egy országra az adatlapjáért. Görgővel nagyíthatsz, húzással mozgathatod.</span>
            </div>
          </div>
        </section>
        {admin_panel_html}
        {admin_kartyak}
        <style>{profile.PANEL_CSS}</style>
        {profile.PANEL_HTML}
        <script>
        const IS_ADMIN = {'true' if is_admin else 'false'};
        const ARCULAT = {arculat_json};
        const ALL_STATES = {states_json};
        const WARS = {wars_json};
        const COUNTRIES = {countries_json};
        const PROFILE = {profile.catalog_json()};
        const TRANSFER_OPTIONS_HTML = {json.dumps(''.join(transfer_country_opts))};
        const CONT_NAMES = {{1:'Európa',2:'Észak-Amerika',3:'Dél-Amerika',4:'Óceánia',5:'Afrika',6:'Ázsia',7:'Közel-Kelet'}};
        const TERR_NAMES = {json.dumps(TERRAIN_LABELS_HU, ensure_ascii=False)};

        const HOI4_COLORS = {_map_json('colors.json')};
        const HOI4_NAMES = {_map_json('names.json')};
        const ETHNO = {_map_json('ethno.json')};
        const ETHNO_S = ETHNO.s || {{}}, ETHNO_G = ETHNO.g || {{}}, ETHNO_R = ETHNO.r || {{}}, ETHNO_M = ETHNO.m || {{}};
        // a régió teljes megoszlása: [[kulcs, százalék], ...] csökkenő sorrendben
        function mixOf(st, mode) {{
          const m = ETHNO_M[st.hid];
          if (m) return m[mode === 'ethnic' ? 0 : 1];
          const k = groupOf(st, mode);
          return k ? [[k, 100]] : [];
        }}
        const fmtPct = v => (v >= 10 ? Math.round(v) : v.toFixed(1).replace('.0', '')).toString().replace('.', ',') + '%';
        function mixText(st, mode, max) {{
          const mx = mixOf(st, mode);
          if (!mx.length) return '';
          if (mx.length === 1) return groupInfo(mx[0][0], mode)[0];
          const shown = mx.slice(0, max || 4).map(([k, v]) => `${{groupInfo(k, mode)[0]}} ${{fmtPct(v)}}`).join(' · ');
          return mx.length > (max || 4) ? shown + ' · …' : shown;
        }}
        // etnikai/vallási módban a régió csoportkulcsa ('' ha nincs adat)
        function groupOf(st, mode) {{
          const e = ETHNO_S[st.hid];
          if (!e) return '';
          return mode === 'ethnic' ? e[0] : e[1];
        }}
        function groupInfo(key, mode) {{
          return (mode === 'ethnic' ? ETHNO_G : ETHNO_R)[key] || [key || 'nincs adat', '#6b6b6b'];
        }}
        const MAP_W = 5632, MAP_H = 2048;
        const STATE_BY_HID = {{}};
        for (const st of ALL_STATES) STATE_BY_HID[st.hid] = st;
        let GEO = null, SID = null, terrainImg = null, mapReady = false;
        let view = {{ s: 0.2, x: 0, y: 0 }};
        let selectedStateId = null, highlightedTag = null, mapLabels = [];
        const politic = document.createElement('canvas');
        politic.width = MAP_W; politic.height = MAP_H;
        const pctx = politic.getContext('2d');
        const colorNormCtx = document.createElement('canvas').getContext('2d');

        function tagColor(tag) {{
          if (!tag || tag === 'NINCS') return '#ece6d4';  // gazdátlan föld: halvány, mint a régi atlaszokban
          if (HOI4_COLORS[tag]) return HOI4_COLORS[tag];
          let h = 0;
          for (let i = 0; i < tag.length; i++) h = (h * 37 + tag.charCodeAt(i)) % 360;
          return `hsl(${{h}}, 45%, 55%)`;
        }}
        function toRgb(c) {{
          colorNormCtx.fillStyle = '#000'; colorNormCtx.fillStyle = c;
          const v = colorNormCtx.fillStyle;
          return [parseInt(v.slice(1, 3), 16), parseInt(v.slice(3, 5), 16), parseInt(v.slice(5, 7), 16)];
        }}
        const pack = (r, g, b) => (255 << 24) | (b << 16) | (g << 8) | r;
        const mix = (c, t, k) => [0, 1, 2].map(i => Math.round(c[i] + (t[i] - c[i]) * k));

        document.querySelectorAll('[data-tag-swatch]').forEach(el => {{
          el.style.background = tagColor(el.getAttribute('data-tag-swatch'));
        }});

        function loadImage(src) {{
          return new Promise((ok, fail) => {{ const im = new Image(); im.onload = () => ok(im); im.onerror = fail; im.src = src; }});
        }}

        async function initMap() {{
          try {{
            const [idBlob, tImg, geo] = await Promise.all([
              fetch('/map-assets/stateid.png').then(r => {{ if (!r.ok) throw new Error(r.status); return r.blob(); }}),
              loadImage('/map-assets/terrain.jpg'),
              fetch('/map-assets/geo.json').then(r => r.json()),
            ]);
            const bmp = await createImageBitmap(idBlob, {{ colorSpaceConversion: 'none', premultiplyAlpha: 'none' }});
            const c = document.createElement('canvas');
            c.width = MAP_W; c.height = MAP_H;
            const x = c.getContext('2d', {{ willReadFrequently: true }});
            x.drawImage(bmp, 0, 0);
            const d = x.getImageData(0, 0, MAP_W, MAP_H).data;
            // -1 = víz, 0 = senkiföldje, >0 = HOI4 state ID
            SID = new Int32Array(MAP_W * MAP_H);
            for (let i = 0, p = 0; i < SID.length; i++, p += 4) {{
              const k = d[p + 2];
              SID[i] = (k === 0 || k === 128) ? -1 : (k === 64 ? 0 : (d[p] << 8) | d[p + 1]);
            }}
            GEO = geo.states;
            terrainImg = tImg;
            mapReady = true;
            // álló telefonon az egész világ túl kicsi lenne: ott Európával indulunk
            const kezdo = window.innerWidth < 760 && window.innerHeight > window.innerWidth ? 'europe' : 'world';
            setRegion(kezdo, document.querySelector('[data-region="' + kezdo + '"]'));
            drawMap();
            // a talpas feliratbetű később tölt be; ha megjött, újrarajzoljuk a címkéket
            if (document.fonts) document.fonts.ready.then(() => drawMap());
          }} catch (e) {{
            document.getElementById('mapTooltip').style.display = 'block';
            document.getElementById('mapTooltip').textContent = 'A térképfájlok hiányoznak (data/map). Futtasd: python tools/terkep_sutes.py';
          }}
        }}

        function stateColors(st, mode) {{
          // [alapszín, csíkszín vagy null]
          if (!st) return [toRgb('#6b6b6b'), null];
          if (mode === 'occupation') return [toRgb(st.occ ? (st.occ.captured ? '#c0392b' : '#e08a3c') : '#8a8a80'), null];
          if (mode === 'war') {{
            // HOI4 háborús nézet: a résztvevők a saját színükben, a többi ország halvány papírszín
            const o = HAB_OLDAL || {{}};
            const ur = st.occ && st.occ.captured ? st.occ.tag : st.tag;
            if (!o[ur] && !o[st.tag]) return [toRgb('#e4ddca'), null];
            const own = toRgb(tagColor(st.tag));
            if (st.occ && st.occ.captured) return [toRgb(tagColor(st.occ.tag)), own];
            if (st.occ) return [own, toRgb(tagColor(st.occ.tag))];
            return [own, null];
          }}
          if (mode === 'ethnic' || mode === 'religion') {{
            // a legnagyobb csoport színe; csíkozva a második, ha legalább 20%
            const mx = mixOf(st, mode);
            if (!mx.length) return [toRgb('#6b6b6b'), null];
            const second = mx.length > 1 && mx[1][1] >= 20 ? toRgb(groupInfo(mx[1][0], mode)[1]) : null;
            return [toRgb(groupInfo(mx[0][0], mode)[1]), second];
          }}
          if (mode === 'election') {{
            // csak az amerikai tagállamok színesek: a győztes színe, csíkozva, ha szoros vagy a régió megoszlik
            const v = valRegio(st);
            if (!v) return [toRgb(st.tag === 'NINCS' ? tagColor('NINCS') : '#d8cdb2'), null];
            const c = toRgb(v.szin);
            return [c, v.masik ? toRgb(v.masik) : v.szoros ? mix(c, [255, 255, 255], 0.45) : null];
          }}
          if (mode === 'resources') {{
            const r = st.res || {{}};
            const empty = toRgb('#7d7d74');
            const sel = document.getElementById('resFilter').value;
            if (sel !== 'all') {{
              const v = r[sel] || 0;
              if (v <= 0) return [empty, null];
              const t = Math.min(1, Math.log(1 + v) / Math.log(1 + RES_MAX[sel]));
              return [mix(toRgb('#9a9a90'), toRgb(RES_COLORS[sel]), 0.45 + 0.55 * t), null];
            }}
            // minden nyersanyag: a régió fő nyersanyagának színe, csíkban a második
            const ranked = RES_KEYS.filter(k => (r[k] || 0) > 0).sort((a, b) => r[b] - r[a]);
            if (!ranked.length) return [empty, null];
            const main = toRgb(RES_COLORS[ranked[0]]);
            const second = ranked.length > 1 ? toRgb(RES_COLORS[ranked[1]]) : null;
            return [main, second];
          }}
          const own = toRgb(tagColor(st.tag));
          const WHITE = [255, 255, 255];
          if (mode === 'clique') {{
            // teli: a tömb vezetője, világos: lojalista, csíkos: szövetséges, papírszín csíkkal: semleges hadúr
            const k = (COUNTRIES[st.tag] || {{}}).klikk;
            if (!k) return [toRgb('#bdb6a5'), null];
            if (!k.tomb) return [toRgb('#e6dfcc'), toRgb('#b3aa94')];
            const bc = toRgb(tagColor(KLIKK_VEZER[k.tomb] || st.tag));
            if (k.szerep === 'vezeto') return [bc, null];
            if (k.szerep === 'lojalista') return [mix(bc, WHITE, 0.3), null];
            return [mix(bc, WHITE, 0.5), bc];
          }}
          if (mode === 'players') {{
            // foglalt: saját szín; foglalt ország alattvalója: az úr világosabb színe; szabad: csíkos papírszín
            if ((COUNTRIES[st.tag] || {{}}).player) return [own, null];
            if (st.lord && (COUNTRIES[st.lord] || {{}}).player) return [mix(toRgb(tagColor(st.lord)), WHITE, 0.5), null];
            return [[226, 218, 196], [190, 180, 156]];
          }}
          if (mode === 'subject') {{
            // HOI4 diplomáciai nézet: az úr színe a teljes tömbön, a gyarmat világosabb, a báb csíkos
            if (st.lord) {{
              const lc = toRgb(tagColor(st.lord));
              return st.sub === 'colony' ? [mix(lc, WHITE, 0.5), null] : [mix(lc, WHITE, 0.25), lc];
            }}
            return LORDS.has(st.tag) ? [own, null] : [toRgb('#cfc6b0'), null];
          }}
          if (st.occ && st.occ.captured) return [toRgb(tagColor(st.occ.tag)), own];
          if (st.occ) return [own, toRgb(tagColor(st.occ.tag))];
          // politikai térkép: gyarmat = az úr színének világos árnyalata, báb = saját szín az úr színével csíkozva
          if (st.lord && st.sub === 'colony') return [mix(toRgb(tagColor(st.lord)), WHITE, 0.35), null];
          if (st.lord) return [own, toRgb(tagColor(st.lord))];
          return [own, null];
        }}
        // Választások mód: az adatot az első megnyitáskor kérjük le
        let VAL = null, valNezet = 0;
        const escH = s => String(s).replace(/[&<>"']/g, c => '&#' + c.charCodeAt(0) + ';');
        const szazalek = v => Number(v).toLocaleString('hu-HU', {{ minimumFractionDigits: 1, maximumFractionDigits: 1 }}) + '%';
        const valMod = () => document.getElementById('mapColorMode').value === 'election';
        const valRegio = st => VAL && VAL.nezetek.length ? VAL.nezetek[valNezet].regiok[st.hid] : null;
        async function valBetolt() {{
          const p = document.getElementById('valPanel');
          p.hidden = false;
          if (!VAL) {{
            p.textContent = 'Választási adatok betöltése…';
            try {{
              const r = await fetch('/api/valasztas');
              if (!r.ok) throw new Error(r.status);
              VAL = await r.json();
            }} catch (e) {{ p.textContent = 'A választási adatokat nem sikerült betölteni. Próbáld újra később.'; return; }}
            if (!valMod()) {{ p.hidden = true; return; }}
          }}
          valPanel();
          drawMap();
          valKozelit();
        }}
        function valPanel() {{
          const p = document.getElementById('valPanel');
          if (!VAL.nezetek.length) {{ p.textContent = 'Az Egyesült Államokban most nincs versengő választás.'; return; }}
          const n = VAL.nezetek[valNezet];
          p.innerHTML = `<div class="val-fej"><select id="valEv" aria-label="Melyik választás" onchange="valValt(this.selectedIndex)">
              ${{VAL.nezetek.map((x, i) => `<option${{i === valNezet ? ' selected' : ''}}>${{escH(x.cimke)}}</option>`).join('')}}</select>
              <a href="/valasztasok?orszag=USA&amp;terkep=${{encodeURIComponent(n.k)}}#elnok">Részletek</a></div>
            <div class="val-jel">${{n.jeloltek.map(j => `<div><strong>${{escH(j.nev)}}</strong>${{j.part !== j.nev ? escH(j.part) + '<br>' : ''}}
              <b style="color:${{j.szin}}">${{j.elektor}}</b> elektor, ${{szazalek(j.szaz)}}</div>`).join('')}}</div>
            <div class="val-sav">${{n.jeloltek.map(j => `<span style="width:${{j.elektor * 100 / n.osszes}}%;background:${{j.szin}}"></span>`).join('')}}</div>
            <div class="muted">${{n.kell}} elektor kell a győzelemhez. Csíkos: szoros állam. ${{escH(n.bev)}}</div>`;
        }}
        function valValt(i) {{ valNezet = i; valPanel(); drawMap(); const st = ALL_STATES.find(s => s.id === selectedStateId); if (st) selectState(st); }}
        function valKozelit() {{
          // az Egyesült Államok a panel és az alsó sáv közé
          if (!mapReady || !VAL.nezetek.length) return;
          const g = Object.keys(VAL.nezetek[valNezet].regiok).filter(h => !['463', '629', '686'].includes(h)).map(h => GEO[h]).filter(Boolean);
          const x0 = Math.min(...g.map(a => a[0] - 2 * Math.sqrt(a[3]))), x1 = Math.max(...g.map(a => a[0] + 2 * Math.sqrt(a[3])));
          const y0 = Math.min(...g.map(a => a[1] - 2 * Math.sqrt(a[4]))), y1 = Math.max(...g.map(a => a[1] + 2 * Math.sqrt(a[4])));
          const rect = document.getElementById('worldMap').getBoundingClientRect();
          const pr = document.querySelector('.map-panel').getBoundingClientRect();
          const also = document.getElementById('selectedStateBar').getBoundingClientRect().top - rect.top - 10;
          const oldalt = pr.width < rect.width * 0.5;  // széles képernyőn a panel mellé fér, különben alá
          const bal = oldalt ? pr.right - rect.left + 10 : 10, felso = oldalt ? 10 : pr.bottom - rect.top + 10;
          const w = rect.width - bal - 10, h = Math.max(120, also - felso);
          const rs = document.getElementById('mapRegionSel');
          if (rs) rs.value = 'americas';
          view.s = Math.min(w / (x1 - x0), h / (y1 - y0));
          view.x = (x0 + x1) / 2 - (bal + w / 2) / view.s;
          view.y = (y0 + y1) / 2 - (felso + h / 2) / view.s;
          document.querySelectorAll('[data-region]').forEach(b => b.classList.remove('active'));
          render();
        }}
        function valSzoveg(st) {{
          const v = valRegio(st);
          if (!v) return '';
          if (v.allamok.length > 1) return v.allamok.map(a => `<div><span class="swatch" style="background:${{a.szin}}"></span>${{escH(a.nev)}}: ${{a.elektor}} elektor, ${{escH(a.part)}}${{a.szaz.length ? ' ' + szazalek(a.szaz[0][1]) : ''}}</div>`).join('');
          const a = v.allamok[0];
          return `<div><span class="swatch" style="background:${{a.szin}}"></span><strong>${{a.elektor}} elektor, ${{escH(a.part)}}</strong></div>`
            + a.szaz.map(([p, s]) => `<div>${{escH(p)}}: ${{szazalek(s)}}</div>`).join('');
        }}

        // Háborúk mód (HOI4 háborús áttekintés): -1 = minden háború
        let haboruSel = -1, HAB_OLDAL = null;
        const haboruk = () => haboruSel >= 0 && WARS[haboruSel] ? [WARS[haboruSel]] : WARS;
        function haboruOldalak() {{
          HAB_OLDAL = {{}};
          for (const w of haboruk()) {{ for (const t of w.a) HAB_OLDAL[t] = HAB_OLDAL[t] || 'a'; for (const t of w.d) HAB_OLDAL[t] = HAB_OLDAL[t] || 'd'; }}
        }}
        const orszNev = t => (COUNTRIES[t] || {{}}).name || HOI4_NAMES[t] || t;
        function zaszloKep(t, h) {{
          const a = ARCULAT[t] || {{}};
          return a.z ? `<img src="/kepek/${{a.z}}" alt="" class="hab-z" style="height:${{h}}px">`
                     : `<span class="hab-z" style="display:inline-block;height:${{h}}px;width:${{Math.round(h * 1.5)}}px;background:${{tagColor(t)}}"></span>`;
        }}
        const egeszSzam = v => Math.round(v).toLocaleString('hu-HU');
        function pontSav(w, vekony) {{
          // mint a HOI4-ben: balról a támadók, jobbról a védők háborús pontja, középen a mérleg nyelve
          const ca = tagColor(w.a[0]), cd = tagColor(w.d[0]);
          return `<div class="hab-sav${{vekony ? ' vekony' : ''}}"><span style="width:${{Math.min(100, w.pa) / 2}}%;background:${{ca}}"></span>`
            + `<span style="flex:1"></span><span style="width:${{Math.min(100, w.pd) / 2}}%;background:${{cd}}"></span></div>`;
        }}
        function oldalLista(tags, jobbra) {{
          return tags.map((t, i) => `<div class="hab-orsz${{jobbra ? ' jobb' : ''}}">${{jobbra ? '' : zaszloKep(t, i ? 16 : 24)}}`
            + `<span${{i ? '' : ' class="vezeto"'}}>${{escH(orszNev(t))}}</span>${{jobbra ? zaszloKep(t, i ? 16 : 24) : ''}}</div>`).join('');
        }}
        function haboruPanel() {{
          const p = document.getElementById('valPanel');
          p.hidden = false;
          haboruOldalak();
          if (!WARS.length) {{ p.innerHTML = '<div class="hab-cim">Béke van</div><div class="muted">Most sehol nem folyik háború.</div>'; return; }}
          const opciok = `<option value="-1">Minden háború (${{WARS.length}})</option>`
            + WARS.map((w, i) => `<option value="${{i}}"${{i === haboruSel ? ' selected' : ''}}>${{escH(w.nev)}}</option>`).join('');
          let html = `<div class="val-fej"><select aria-label="Melyik háború" onchange="haboruValt(+this.value)">${{opciok}}</select>`
            + (haboruSel >= 0 ? `<button type="button" class="btn btn-sm btn-ghost" onclick="haboruKozelit()">Mutasd a térképen</button>` : '') + '</div>';
          if (haboruSel < 0) {{
            html += WARS.map((w, i) => `<button type="button" class="hab-sor" onclick="haboruValt(${{i}})">
                <span class="hab-sor-nev">${{escH(w.nev)}}</span>
                <span class="hab-sor-felek"><span>${{w.a.slice(0, 4).map(t => zaszloKep(t, 16)).join('')}} ${{escH(orszNev(w.a[0]))}}</span>
                <span class="muted">${{egeszSzam(w.pa)}} : ${{egeszSzam(w.pd)}}</span>
                <span style="text-align:right">${{escH(orszNev(w.d[0]))}} ${{w.d.slice(0, 4).map(t => zaszloKep(t, 16)).join('')}}</span></span>
                ${{pontSav(w, true)}}</button>`).join('');
          }} else {{
            const w = WARS[haboruSel];
            const reszlet = [w.cb, w.ev + ' óta', w.utem ? w.utem + '. hadműveleti ütem' : 'még nem volt ütközet'].filter(Boolean).map(escH).join(' · ');
            const kezen = o => w.occ.filter(x => x.c && x.o === o);
            const folyik = w.occ.filter(x => !x.c).length;
            const nevek = l => l.slice(0, 5).map(x => escH(x.n)).join(', ') + (l.length > 5 ? ` és még ${{l.length - 5}}` : '');
            const ma = kezen('a'), md = kezen('d');
            html += `<div class="hab-cim">${{escH(w.nev)}}</div><div class="muted">${{reszlet}}</div>
              <div class="hab-felek"><div><div class="hab-fej">Támadók</div>${{oldalLista(w.a)}}</div>
                <div class="hab-fej hab-vs">vs</div>
                <div style="text-align:right"><div class="hab-fej">Védők</div>${{oldalLista(w.d, true)}}</div></div>
              ${{pontSav(w)}}
              <div class="hab-szam"><b>${{egeszSzam(w.pa)}}</b><span>háborús pont</span><b>${{egeszSzam(w.pd)}}</b></div>
              <div class="hab-szam"><b>${{w.ka}}%</b><span>kimerültség</span><b>${{w.kd}}%</b></div>
              <div class="muted" style="margin-top:6px">`
              + (ma.length ? `A támadók kezén ${{ma.length}} régió: ${{nevek(ma)}}. ` : '')
              + (md.length ? `A védők kezén ${{md.length}} régió: ${{nevek(md)}}. ` : '')
              + (folyik ? `${{folyik}} régióért most is folynak a harcok. ` : '')
              + (!ma.length && !md.length && !folyik ? 'Még egyik fél sem foglalt el területet. ' : '')
              + '</div>';
          }}
          html += '<div class="muted" style="margin-top:4px">Piros vonal: a frontvonal. Csíkos régió: megszállt vagy épp ostromolt terület.</div>';
          p.innerHTML = html;
        }}
        function haboruValt(i) {{
          haboruSel = i;
          haboruPanel();
          drawMap();
          if (i >= 0) haboruKozelit();
        }}
        function haboruKozelit() {{
          // a frontvonal menti régiókra nagyít; ha nincs közös határ, a két vezető ország területére
          const w = WARS[haboruSel];
          if (!w || !mapReady) return;
          const ur = st => st.occ && st.occ.captured ? st.occ.tag : st.tag;
          const A = new Set(w.a), D = new Set(w.d);
          let hids = [];
          for (const st of ALL_STATES) {{
            const g = GEO[st.hid], u = ur(st);
            if (!g || !(A.has(u) || D.has(u))) continue;
            const ellenseg = A.has(u) ? D : A;
            if (g[6].some(nb => STATE_BY_HID[nb] && ellenseg.has(ur(STATE_BY_HID[nb])))) hids.push(st.hid);
          }}
          for (const o of w.occ) hids.push(o.hid);
          // közös határ nélkül a megtámadott országra, bőven körülötte
          const tart = hids.length ? 60 : 250;
          if (!hids.length) hids = ALL_STATES.filter(st => st.tag === w.d[0]).map(st => st.hid);
          const g = hids.map(h => GEO[h]).filter(Boolean);
          if (!g.length) return;
          const x0 = Math.min(...g.map(a => a[0] - 2 * Math.sqrt(a[3]))) - tart, x1 = Math.max(...g.map(a => a[0] + 2 * Math.sqrt(a[3]))) + tart;
          const y0 = Math.min(...g.map(a => a[1] - 2 * Math.sqrt(a[4]))) - tart, y1 = Math.max(...g.map(a => a[1] + 2 * Math.sqrt(a[4]))) + tart;
          const rect = document.getElementById('worldMap').getBoundingClientRect();
          const pr = document.querySelector('.map-panel').getBoundingClientRect();
          const also = document.getElementById('selectedStateBar').getBoundingClientRect().top - rect.top - 10;
          const oldalt = pr.width < rect.width * 0.5;
          // keskeny képernyőn a panel alatt kevés hely marad: ott a teljes térképre igazítunk
          const alatta = !oldalt && also - (pr.bottom - rect.top) > rect.height * 0.4;
          const bal = oldalt ? pr.right - rect.left + 10 : 10, felso = oldalt || !alatta ? 10 : pr.bottom - rect.top + 10;
          const sz = rect.width - bal - 10, m = Math.max(120, also - felso);
          view.s = Math.min(sz / (x1 - x0), m / (y1 - y0), 1.5);
          view.x = (x0 + x1) / 2 - (bal + sz / 2) / view.s;
          view.y = (y0 + y1) / 2 - (felso + m / 2) / view.s;
          document.querySelectorAll('[data-region]').forEach(b => b.classList.remove('active'));
          render();
        }}

        const LORDS = new Set(ALL_STATES.filter(s => s.lord).map(s => s.lord));
        const SUB_LABEL = {{colony: 'gyarmata', puppet: 'bábállama'}};
        // kínai hadúri szövetségi tömbök: tömb színe = a vezető klikk színe
        const KLIKK_SZEREP = {{vezeto: 'vezető', lojalista: 'lojalista', szovetseges: 'szövetséges', semleges: 'semleges'}};
        const KLIKK_VEZER = {{}};
        for (const [t, c] of Object.entries(COUNTRIES)) {{
          const k = c.klikk;
          if (k && k.tomb && (k.szerep === 'vezeto' || !KLIKK_VEZER[k.tomb])) KLIKK_VEZER[k.tomb] = t;
        }}
        function klikkFelirat(tag) {{
          const k = (COUNTRIES[tag] || {{}}).klikk;
          if (!k) return '';
          return k.tomb ? `${{k.tomb}} · ${{KLIKK_SZEREP[k.szerep] || k.szerep}}` : 'semleges hadúr';
        }}

        const RES_KEYS = ['steel', 'oil', 'aluminium', 'rubber', 'tungsten', 'chromium', 'coal'];
        const RES_COLORS = {{steel: '#8fa3b8', oil: '#1f1f1f', aluminium: '#d9d9d9', rubber: '#3fa34d',
                             tungsten: '#9b59b6', chromium: '#e67e22', coal: '#c0702a'}};
        const RES_LABELS = {{steel: 'Acél', oil: 'Olaj', aluminium: 'Alumínium', rubber: 'Gumi',
                             tungsten: 'Volfrám', chromium: 'Króm', coal: 'Szén'}};
        const RES_MAX = {{}};
        function updateResUi(mode) {{
          const on = mode === 'resources';
          document.getElementById('resFilter').style.display = on ? '' : 'none';
          const lg = document.getElementById('resLegend');
          if (mode === 'ethnic' || mode === 'religion') {{
            // jelmagyarázat népesség szerint; etnikumoknál a 24 legnagyobb csoport
            const pop = {{}};
            for (const st of ALL_STATES) for (const [k, v] of mixOf(st, mode)) pop[k] = (pop[k] || 0) + (st.pop || 0) * v / 100;
            let keys = Object.keys(pop).sort((a, b) => pop[b] - pop[a]);
            const more = mode === 'ethnic' && keys.length > 24 ? keys.length - 24 : 0;
            if (more) keys = keys.slice(0, 24);
            const sw = c => `<span style="display:inline-block;width:12px;height:12px;border-radius:2px;vertical-align:-2px;margin-right:4px;background:${{c}};border:1px solid #555"></span>`;
            lg.innerHTML = keys.map(k => {{ const [n, c] = groupInfo(k, mode); return `<span>${{sw(c)}}${{n}} (${{(pop[k] / 1e6).toFixed(1)}} M)</span>`; }}).join('')
              + (more ? `<span>és további ${{more}} nép a térképen.</span>` : '')
              + '<span>A régió a legnagyobb csoportja színét kapja; csíkos, ahol a második csoport legalább 20%. Kattints egy régióra a teljes megoszlásért (1921-es becslés).</span>';
            lg.style.display = 'flex';
            return;
          }}
          if (mode === 'players') {{
            const onMap = new Map(ALL_STATES.filter(s => COUNTRIES[s.tag]).map(s => [s.tag, s]));
            let taken = 0, subject = 0;
            for (const [t, s] of onMap) {{
              if (COUNTRIES[t].player) taken++;
              else if (s.lord && COUNTRIES[s.lord].player) subject++;
            }}
            const box = bg => `<span style="display:inline-block;width:12px;height:12px;vertical-align:-2px;margin-right:4px;background:${{bg}};border:1px solid #555"></span>`;
            lg.innerHTML = `<span>${{box('#8a2b24')}}Foglalt, saját színnel: ${{taken}}</span>`
              + `<span>${{box('#c59591')}}Foglalt ország alattvalója, világosabb színnel: ${{subject}}</span>`
              + `<span>${{box('repeating-linear-gradient(135deg,#e2dac4 0 3px,#beb49c 3px 5px)')}}Szabad: ${{onMap.size - taken - subject}}</span>`;
            lg.style.display = 'flex';
            return;
          }}
          if (mode === 'clique') {{
            const onMap = new Set(ALL_STATES.map(x => x.tag));
            const tombok = {{}}, semleges = [];
            for (const [t, c] of Object.entries(COUNTRIES)) {{
              const k = c.klikk;
              if (!k || !onMap.has(t)) continue;
              if (!k.tomb) {{ semleges.push(t); continue; }}
              (tombok[k.tomb] = tombok[k.tomb] || []).push([t, k.szerep]);
            }}
            const sw = c => `<span style="display:inline-block;width:12px;height:12px;border-radius:2px;vertical-align:-2px;margin-right:4px;background:${{c}};border:1px solid #555"></span>`;
            const nm = t => (COUNTRIES[t] || {{}}).name || t;
            const rend = {{vezeto: 0, lojalista: 1, szovetseges: 2}};
            const sor = t => t.sort((a, b) => (rend[a[1]] ?? 3) - (rend[b[1]] ?? 3));
            lg.innerHTML = Object.keys(tombok).map(b => `<span>${{sw(tagColor(KLIKK_VEZER[b]))}}<strong>${{escH(b)}}</strong>: `
                + sor(tombok[b]).map(([t, sz]) => `${{escH(nm(t))}} (${{KLIKK_SZEREP[sz] || escH(sz)}})`).join(', ') + '</span>').join('')
              + (semleges.length ? `<span>${{sw('#e6dfcc')}}<strong>Semleges hadurak</strong>: ${{semleges.map(t => escH(nm(t))).join(', ')}}</span>` : '')
              + '<span>Teli szín: a tömb vezetője. Világos: lojalista. Csíkos: szövetséges.</span>';
            lg.style.display = 'flex';
            return;
          }}
          if (mode === 'subject') {{
            // birodalmak: alattvalók száma és összlakossága
            const subs = {{}}, seen = new Set();
            for (const st of ALL_STATES) {{
              if (!st.lord) continue;
              const b = subs[st.lord] = subs[st.lord] || {{n: 0, pop: 0}};
              b.pop += st.pop || 0;
              if (!seen.has(st.tag)) {{ seen.add(st.tag); b.n++; }}
            }}
            const keys = Object.keys(subs).sort((a, b) => subs[b].pop - subs[a].pop);
            const sw = c => `<span style="display:inline-block;width:12px;height:12px;border-radius:2px;vertical-align:-2px;margin-right:4px;background:${{c}};border:1px solid #555"></span>`;
            const nm = t => {{ const s = ALL_STATES.find(x => x.tag === t); return s && s.cname !== t ? s.cname : (HOI4_NAMES[t] || t); }};
            lg.innerHTML = keys.map(k => `<span>${{sw(tagColor(k))}}${{nm(k)}}: ${{subs[k].n}} alattvaló, ${{fmtPop(subs[k].pop)}} lakos</span>`).join('')
              + '<span>Világos: gyarmat. Csíkos: báb. Szürke: független ország alattvalók nélkül.</span>';
            lg.style.display = 'flex';
            return;
          }}
          lg.style.display = on ? 'flex' : 'none';
          if (!on) return;
          if (!RES_MAX.steel) {{
            for (const k of RES_KEYS) RES_MAX[k] = 1;
            for (const st of ALL_STATES) for (const k of RES_KEYS) RES_MAX[k] = Math.max(RES_MAX[k], (st.res && st.res[k]) || 0);
          }}
          const totals = {{}};
          for (const st of ALL_STATES) for (const k of RES_KEYS) totals[k] = (totals[k] || 0) + ((st.res && st.res[k]) || 0);
          lg.innerHTML = RES_KEYS.map(k => `<span><span style="display:inline-block;width:12px;height:12px;border-radius:3px;vertical-align:-2px;margin-right:4px;background:${{RES_COLORS[k]}};border:1px solid #888"></span>${{RES_LABELS[k]}} (${{Math.round(totals[k])}})</span>`).join('')
            + '<span>Több nyersanyagnál a második a csíkozás.</span>';
        }}

        function rebuildPolitic() {{
          const mode = document.getElementById('mapColorMode').value;
          updateResUi(mode);
          const N = 4096;
          const base = new Uint32Array(N), stripe = new Uint32Array(N), stBorder = new Uint32Array(N);
          const owner = new Int32Array(N).fill(-1);
          const tagIdx = {{}};
          const waste = toRgb('#6b6b6b');
          base[0] = pack(...waste); stBorder[0] = pack(...mix(waste, [0, 0, 0], 0.25));
          for (const st of ALL_STATES) {{
            const h = st.hid;
            if (!(h > 0 && h < N)) continue;
            let [c, s] = stateColors(st, mode);
            if (st.id === selectedStateId) {{ c = mix(c, [255, 255, 255], 0.45); if (s) s = mix(s, [255, 255, 255], 0.45); }}
            else if (highlightedTag && st.tag === highlightedTag && mode !== 'election') {{ c = mix(c, [255, 255, 255], 0.2); if (s) s = mix(s, [255, 255, 255], 0.2); }}
            base[h] = pack(...c);
            stripe[h] = s ? pack(...s) : 0;
            stBorder[h] = mode === 'election' && valRegio(st) ? pack(243, 234, 212) : pack(...mix(c, [0, 0, 0], 0.22));
            const key = (mode === 'ethnic' || mode === 'religion') ? 'g:' + groupOf(st, mode)
              : (mode === 'owner' || mode === 'war') ? (st.occ && st.occ.captured ? st.occ.tag : st.tag) : st.tag;
            if (!(key in tagIdx)) tagIdx[key] = Object.keys(tagIdx).length;
            owner[h] = tagIdx[key];
          }}
          // frontvonal: két, egymással háborúzó fél által irányított régió határa
          let ellen = null;
          if (mode === 'war') {{
            ellen = new Set();
            for (const w of haboruk()) for (const a of w.a) for (const d of w.d)
              if (a in tagIdx && d in tagIdx) {{ ellen.add(tagIdx[a] * 8192 + tagIdx[d]); ellen.add(tagIdx[d] * 8192 + tagIdx[a]); }}
          }}
          const selH = selectedStateId ? (ALL_STATES.find(s => s.id === selectedStateId) || {{}}).hid : -5;
          const img = pctx.createImageData(MAP_W, MAP_H);
          const out = new Uint32Array(img.data.buffer);
          const CB = pack(28, 24, 20), COAST = pack(55, 60, 62), SELB = pack(255, 255, 255), FRONT = pack(214, 32, 24);
          const front = (o, n) => n >= 0 && owner[n] >= 0 && ellen.has(o * 8192 + owner[n]);
          const frontPx = [];
          const W = MAP_W, H = MAP_H;
          for (let y = 0; y < H; y++) {{
            const row = y * W;
            for (let x = 0; x < W; x++) {{
              const i = row + x, s = SID[i];
              if (s < 0) continue;
              const o = owner[s] ?? -1;
              const l = x > 0 ? SID[i - 1] : s, r = x < W - 1 ? SID[i + 1] : s;
              const u = y > 0 ? SID[i - W] : s, dn = y < H - 1 ? SID[i + W] : s;
              if ((l !== s || r !== s || u !== s || dn !== s) && s === selH) {{ out[i] = SELB; continue; }}
              if ((l >= 0 && owner[l] !== o) || (r >= 0 && owner[r] !== o) || (u >= 0 && owner[u] !== o) || (dn >= 0 && owner[dn] !== o)) {{
                if (ellen && (front(o, l) || front(o, r) || front(o, u) || front(o, dn))) {{ out[i] = FRONT; frontPx.push(i); }}
                else out[i] = CB;
                continue;
              }}
              if (l < 0 || r < 0 || u < 0 || dn < 0) {{ out[i] = COAST; continue; }}
              if (r !== s || dn !== s) {{ out[i] = stBorder[s]; continue; }}
              out[i] = (stripe[s] && ((x + y) & 15) < 5) ? stripe[s] : base[s];
            }}
          }}
          // a frontvonalat vastagítjuk, hogy kis nagyításon is látsszon
          for (const i of frontPx) {{
            const x = i % W, y = (i - x) / W;
            for (let dy = -2; dy <= 2; dy++) for (let dx = -2; dx <= 2; dx++) {{
              if (Math.abs(dx) + Math.abs(dy) > 2) continue;
              const xx = x + dx, yy = y + dy;
              if (xx < 0 || yy < 0 || xx >= W || yy >= H) continue;
              const j = yy * W + xx;
              if (SID[j] >= 0) out[j] = FRONT;
            }}
          }}
          pctx.putImageData(img, 0, 0);
          computeLabels(mode);
        }}

        function computeLabels(mode) {{
          mapLabels = [];
          const byTag = {{}};
          for (const st of ALL_STATES) {{
            if (!GEO[st.hid] || st.tag === 'NINCS') continue;
            if (mode === 'election' && st.tag === 'USA') {{
              const v = valRegio(st), g = GEO[st.hid];
              if (v) mapLabels.push({{ szam: true, x: g[0], y: g[1], ang: 0, len: 3 * Math.sqrt(g[3]), thick: 3 * Math.sqrt(g[4]), text: String(v.n) }});
              continue;
            }}
            const grp = mode === 'ethnic' || mode === 'religion';
            if (grp && !groupOf(st, mode)) continue;
            const t = grp ? groupOf(st, mode) : ((mode === 'owner' || mode === 'war') && st.occ && st.occ.captured) ? st.occ.tag : st.tag;
            (byTag[t] = byTag[t] || []).push(st);
          }}
          for (const [tag, list] of Object.entries(byTag)) {{
            const inSet = new Set(list.map(s => s.hid));
            const seen = new Set();
            const clusters = [];
            for (const st of list) {{
              if (seen.has(st.hid)) continue;
              const stack = [st.hid], cl = [];
              seen.add(st.hid);
              while (stack.length) {{
                const h = stack.pop(); cl.push(h);
                for (const nb of GEO[h][6]) if (inSet.has(nb) && !seen.has(nb)) {{ seen.add(nb); stack.push(nb); }}
              }}
              let n = 0, mx = 0, my = 0;
              for (const h of cl) {{ const g = GEO[h]; n += g[2]; mx += g[0] * g[2]; my += g[1] * g[2]; }}
              mx /= n; my /= n;
              let cxx = 0, cyy = 0, cxy = 0;
              for (const h of cl) {{
                const g = GEO[h], dx = g[0] - mx, dy = g[1] - my;
                cxx += g[2] * (g[3] + dx * dx); cyy += g[2] * (g[4] + dy * dy); cxy += g[2] * (g[5] + dx * dy);
              }}
              cxx /= n; cyy /= n; cxy /= n;
              const tr = (cxx + cyy) / 2, det = Math.sqrt(Math.max(0, ((cxx - cyy) / 2) ** 2 + cxy * cxy));
              let ang = 0.5 * Math.atan2(2 * cxy, cxx - cyy);
              if (ang > Math.PI / 2) ang -= Math.PI; if (ang < -Math.PI / 2) ang += Math.PI;
              ang = Math.max(-0.6, Math.min(0.6, ang));
              clusters.push({{ n, x: mx, y: my, ang, len: 3.2 * Math.sqrt(tr + det), thick: 2.6 * Math.sqrt(Math.max(1, tr - det)) }});
            }}
            clusters.sort((a, b) => b.n - a.n);
            const cn = (COUNTRIES[tag] || {{}}).official || list[0].cname;
            const name = ((mode === 'ethnic' || mode === 'religion') ? groupInfo(tag, mode)[0]
              : (!cn || cn === tag) ? (HOI4_NAMES[tag] || tag) : cn).toUpperCase();
            const lines = splitLabel(name);
            clusters.forEach((c, k) => {{ if (k === 0 || c.n > clusters[0].n * 0.3) mapLabels.push({{ ...c, text: name, lines }}); }});
          }}
        }}

        // hosszú hivatalos név két, nagyjából egyforma sorra bontva
        function splitLabel(name) {{
          if (name.length < 14 || !name.includes(' ')) return null;
          const words = name.split(' ');
          let best = null;
          for (let i = 1; i < words.length; i++) {{
            const pair = [words.slice(0, i).join(' '), words.slice(i).join(' ')];
            const len = Math.max(pair[0].length, pair[1].length);
            if (!best || len < best.len) best = {{ len, pair }};
          }}
          return best.pair;
        }}

        function drawLabels(ctx) {{
          ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
          for (const lb of mapLabels) {{
            const L = lb.len * view.s, T = lb.thick * view.s;
            ctx.font = `bold 20px "Cormorant Garamond", Georgia, serif`;
            if ('letterSpacing' in ctx) ctx.letterSpacing = '2px';
            const w20 = ctx.measureText(lb.text).width;
            let size = Math.min(20 * (L * 0.85) / w20, T * 0.75, lb.szam ? 30 : 72), lines = [lb.text];
            if (lb.lines) {{
              const w2 = Math.max(...lb.lines.map(t => ctx.measureText(t).width));
              const size2 = Math.min(20 * (L * 0.85) / w2, T * 0.42, 72);
              if (size2 > size) {{ size = size2; lines = lb.lines; }}
            }}
            if (lb.szam && view.s > 0.3) size = Math.max(size, 11);
            if (size < 7.5) continue;
            for (const off of [-MAP_W, 0, MAP_W]) {{
              const sx = (lb.x + off - view.x) * view.s, sy = (lb.y - view.y) * view.s;
              if (sx < -400 || sx > ctx.canvas.width + 400) continue;
              ctx.save();
              ctx.translate(sx, sy); ctx.rotate(lb.ang);
              ctx.font = `bold ${{size.toFixed(1)}}px "Cormorant Garamond", Georgia, serif`;
              if ('letterSpacing' in ctx) ctx.letterSpacing = `${{(size * 0.12).toFixed(1)}}px`;
              ctx.fillStyle = 'rgba(15, 12, 8, 0.62)';
              if (lb.szam) {{
                ctx.font = `600 ${{(size * 0.8).toFixed(1)}}px "Fira Sans", sans-serif`;
                ctx.letterSpacing = '0px'; ctx.lineWidth = 3; ctx.lineJoin = 'round';
                ctx.strokeStyle = 'rgba(43, 38, 32, 0.6)'; ctx.strokeText(lb.text, 0, 0); ctx.fillStyle = '#fbf3df';
              }}
              lines.forEach((t, i) => ctx.fillText(t, 0, (i - (lines.length - 1) / 2) * size * 0.95));
              ctx.restore();
            }}
          }}
        }}

        let renderQueued = false;
        function render() {{
          if (renderQueued) return;
          renderQueued = true;
          requestAnimationFrame(() => {{ renderQueued = false; renderNow(); }});
        }}
        function renderNow() {{
          const canvas = document.getElementById('worldMap');
          const dpr = window.devicePixelRatio || 1;
          const rect = canvas.getBoundingClientRect();
          if (canvas.width !== Math.round(rect.width * dpr) || canvas.height !== Math.round(rect.height * dpr)) {{
            canvas.width = Math.round(rect.width * dpr); canvas.height = Math.round(rect.height * dpr);
          }}
          const ctx = canvas.getContext('2d');
          ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
          ctx.fillStyle = '#598497';  // a térkép tengerszíne, hogy a sávok ne üssenek el
          ctx.fillRect(0, 0, rect.width, rect.height);
          if (!mapReady) return;
          clampView(rect);
          ctx.imageSmoothingEnabled = view.s < 1.5;
          for (const off of [-MAP_W, 0, MAP_W]) {{
            const sx = (off - view.x) * view.s;
            if (sx > rect.width || sx + MAP_W * view.s < 0) continue;
            ctx.save();
            ctx.translate(sx, -view.y * view.s); ctx.scale(view.s, view.s);
            ctx.drawImage(terrainImg, 0, 0, MAP_W, MAP_H);
            ctx.globalCompositeOperation = 'multiply';
            ctx.drawImage(politic, 0, 0);
            ctx.restore();
          }}
          ctx.globalCompositeOperation = 'source-over';
          ctx.save(); ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
          drawLabels(ctx);
          ctx.restore();
        }}

        function clampView(rect) {{
          const minS = Math.min(rect.height / MAP_H, rect.width / MAP_W);
          view.s = Math.max(minS, Math.min(8, view.s));
          const visH = rect.height / view.s;
          // a Választások mód magas panelje alá az északi perem fölötti tengert is be lehet húzni
          const fent = valMod() ? document.querySelector('.map-panel').offsetHeight / view.s : 0;
          view.y = visH >= MAP_H ? (MAP_H - visH) / 2 : Math.max(-fent, Math.min(MAP_H - visH, view.y));
          view.x = ((view.x % MAP_W) + MAP_W) % MAP_W;
        }}

        function drawMap() {{
          if (!mapReady) return;
          rebuildPolitic();
          render();
        }}

        // Nézetek a HOI4 térkép pixelkoordinátáiban: [x0, y0, x1, y1]
        const CAT_HU = {{ megalopolis: 'világváros', metropolis: 'nagyváros', large_city: 'nagy város', city: 'város', large_town: 'kisváros', town: 'mezőváros', rural: 'vidék', pastoral: 'pásztorvidék', large_island: 'nagy sziget', small_island: 'kis sziget', wasteland: 'pusztaság', enclave: 'enklávé', tiny_island: 'apró sziget' }};
        const REGION_VIEWS = {{
          world: [0, 100, 5632, 1850], europe: [2600, 250, 3550, 800], mideast: [3200, 650, 3850, 1200],
          asia: [3700, 150, 5450, 1550], africa: [2500, 780, 3750, 1920], americas: [600, 60, 2250, 2000]
        }};
        function setRegion(reg, btn) {{
          document.querySelectorAll('[data-region]').forEach(b => b.classList.remove('active'));
          if (btn) btn.classList.add('active');
          const rs = document.getElementById('mapRegionSel');
          if (rs) rs.value = reg;
          if (!mapReady) return;
          const rect = document.getElementById('worldMap').getBoundingClientRect();
          const [x0, y0, x1, y1] = REGION_VIEWS[reg] || REGION_VIEWS.world;
          view.s = Math.min(rect.width / (x1 - x0), rect.height / (y1 - y0));
          view.x = (x0 + x1) / 2 - rect.width / 2 / view.s;
          view.y = (y0 + y1) / 2 - rect.height / 2 / view.s;
          render();
        }}

        const RES_HU = [['steel', 'acél'], ['oil', 'olaj'], ['coal', 'szén'], ['aluminium', 'alumínium'],
                        ['tungsten', 'volfrám'], ['chromium', 'króm'], ['rubber', 'gumi']];
        function fmtNum(v) {{ return Number(v).toLocaleString('hu-HU', {{ maximumFractionDigits: 1 }}); }}
        function fmtPop(p) {{
          if (p >= 1e6) return (p / 1e6).toLocaleString('hu-HU', {{ maximumFractionDigits: 2 }}) + ' millió';
          return Math.round(p / 1e3).toLocaleString('hu-HU') + ' ezer';
        }}
        function formatRes(res) {{
          const parts = RES_HU.filter(([k]) => res[k] > 0).map(([k, n]) => `${{n}} ${{fmtNum(res[k])}}`);
          return parts.length ? parts.join(', ') : '<span class="muted">nincs</span>';
        }}

        function selectState(st) {{
          selectedStateId = st.id;
          highlightedTag = st.tag;
          drawMap();
          const md = document.getElementById('mapColorMode').value;
          if (valMod()) valSav(st);
          else if (md === 'ethnic' || md === 'religion') etnoSav(st, md);
          else openCountryPanel(st);
        }}

        // Választások módban az alsó sávban marad az adat, hogy a panel ne takarja el a térképet
        const SAV_ALAP = document.getElementById('selectedStateBar').innerHTML;
        function valSav(st) {{
          const arc = ARCULAT[st.tag] || {{}};
          const zaszlo = arc.z ? `<img src="/kepek/${{arc.z}}" alt="" style="height:30px;border:1px solid rgba(0,0,0,.3);vertical-align:middle;margin-right:8px">` : `<span class="swatch" style="background:${{tagColor(st.tag)}}"></span>`;
          const bar = document.getElementById('selectedStateBar');
          bar.innerHTML = `
            <div style="display:flex;align-items:center;gap:4px">${{zaszlo}}<div>
              <strong>${{cpEsc(st.n)}}</strong>, ${{cpEsc(st.cname)}}${{arc.v ? `<br><small class="muted">${{cpEsc(arc.v)}}</small>` : ''}}
              <div class="val-allamok">${{valSzoveg(st)}}</div>
            </div></div>
            <div style="display:flex;gap:8px;align-items:center;">
              ${{COUNTRIES[st.tag] ? `<a class="btn btn-sm" href="/valasztasok?orszag=${{encodeURIComponent(st.tag)}}">Választások</a>` : ''}}
              <button type="button" class="btn btn-sm btn-ghost" id="savAdatlap">Adatlap</button>
            </div>`;
          document.getElementById('savAdatlap').onclick = () => openCountryPanel(st);
        }}

        // Etnikumok / Vallások módban: a régió és az egész ország megoszlása sávdiagramon az alsó sávban
        function etnoSav(st, mode) {{
          const sav = (mx) => `<div class="etno-sav" style="display:flex;height:14px;border:1px solid rgba(0,0,0,.35);border-radius:2px;overflow:hidden;margin:3px 0 4px">`
            + mx.map(([k, v]) => `<span title="${{cpEsc(groupInfo(k, mode)[0])}} ${{fmtPct(v)}}" style="width:${{v}}%;background:${{groupInfo(k, mode)[1]}}"></span>`).join('') + '</div>'
            + '<div style="display:flex;flex-wrap:wrap;gap:2px 12px;font-size:.82rem">'
            + mx.map(([k, v]) => `<span><span class="swatch" style="background:${{groupInfo(k, mode)[1]}}"></span>${{cpEsc(groupInfo(k, mode)[0])}} <strong>${{fmtPct(v)}}</strong></span>`).join('') + '</div>';
          const orszag = {{}};
          let ossz = 0;
          for (const s of ALL_STATES) {{
            if (s.tag !== st.tag) continue;
            ossz += s.pop || 0;
            for (const [k, v] of mixOf(s, mode)) orszag[k] = (orszag[k] || 0) + (s.pop || 0) * v / 100;
          }}
          const omx = Object.entries(orszag).map(([k, v]) => [k, ossz ? v * 100 / ossz : 0]).sort((a, b) => b[1] - a[1]).filter(x => x[1] >= 0.5);
          const cim = mode === 'ethnic' ? 'Népek' : 'Vallások';
          document.getElementById('selectedStateBar').innerHTML = `
            <div id="etnoSav" style="flex:1;min-width:0">
              <div><strong>${{cpEsc(st.n)}}</strong> · ${{cim}} (${{fmtPop(st.pop)}} lakos)</div>
              ${{sav(mixOf(st, mode))}}
              <div style="margin-top:6px"><strong>${{cpEsc(st.cname)}}</strong> egésze · ${{cim}} (${{fmtPop(ossz)}} lakos)</div>
              ${{sav(omx)}}
              <div class="muted" style="font-size:.75rem;margin-top:2px">1921 körüli becslés az 1920-as évek népszámlálásai alapján.</div>
            </div>
            <div style="display:flex;gap:8px;align-items:center;"><button type="button" class="btn btn-sm btn-ghost" id="savAdatlap">Adatlap</button></div>`;
          document.getElementById('savAdatlap').onclick = () => openCountryPanel(st);
        }}

        function clearSelection() {{
          selectedStateId = null;
          highlightedTag = null;
          document.getElementById('selectedStateBar').innerHTML = SAV_ALAP;
          drawMap();
        }}

        function focusCountryStates(tag) {{
          if (document.getElementById('stateOwnerFilter')) {{
            document.getElementById('stateOwnerFilter').value = tag;
            document.getElementById('stateSearch').value = '';
            document.getElementById('stateContFilter').value = '';
          }}
          highlightedTag = tag;
          drawMap();
          renderStatesTable(1);
        }}

        const mapCanvas = document.getElementById('worldMap');
        const tooltip = document.getElementById('mapTooltip');

        function stateAt(mx, my) {{
          if (!mapReady) return null;
          let x = Math.floor(mx / view.s + view.x), y = Math.floor(my / view.s + view.y);
          x = ((x % MAP_W) + MAP_W) % MAP_W;
          if (y < 0 || y >= MAP_H) return null;
          const s = SID[y * MAP_W + x];
          return s > 0 ? STATE_BY_HID[s] || null : null;
        }}

        let drag = null;
        mapCanvas.addEventListener('mousedown', e => {{ drag = {{ x: e.clientX, y: e.clientY, moved: false }}; mapCanvas.style.cursor = 'grabbing'; }});
        window.addEventListener('mouseup', () => {{ if (drag) mapCanvas.style.cursor = 'grab'; setTimeout(() => {{ drag = null; }}, 0); }});
        mapCanvas.addEventListener('mousemove', e => {{
          const rect = mapCanvas.getBoundingClientRect();
          const mx = e.clientX - rect.left, my = e.clientY - rect.top;
          if (drag && e.buttons) {{
            const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
            if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
            if (drag.moved) {{
              view.x -= dx / view.s; view.y -= dy / view.s;
              drag.x = e.clientX; drag.y = e.clientY;
              tooltip.style.display = 'none';
              render();
              return;
            }}
          }}
          const st = stateAt(mx, my);
          if (!st) {{ tooltip.style.display = 'none'; return; }}
          const cInfo = COUNTRIES[st.tag];
          const playLine = !cInfo ? '' : cInfo.player ? '<div style="color:var(--red);font-weight:600;">Foglalt ország</div>'
            : st.lord && COUNTRIES[st.lord].player ? '<div style="color:var(--amber);font-weight:600;">Foglalt ország alattvalója</div>'
            : '<div style="color:var(--green);font-weight:600;">Szabad ország</div>';
          const occLine = st.occ ? `<div style="color:var(--red);font-weight:600;">Megszálló: ${{st.occ.beke ? escH(st.occ.name) + " (háború nélkül)" : st.occ.tag + " (" + st.occ.progress + "%)"}}</div>` : '';
          tooltip.innerHTML = `
            <div style="font-weight:700;font-size:0.95rem;">${{st.n}}</div>
            <div><strong style="color:var(--accent)">${{st.cname}}</strong></div>
            ${{st.lord ? `<div>${{st.lordn}} (${{st.lord}}) ${{SUB_LABEL[st.sub] || 'alattvalója'}}</div>` : ''}}
            ${{klikkFelirat(st.tag) ? `<div>Klikk: <strong>${{escH(klikkFelirat(st.tag))}}</strong></div>` : ''}}
            ${{playLine}}
            ${{occLine}}
            ${{valMod() ? valSzoveg(st) : ''}}
            ${{ETHNO_S[st.hid] ? `<div>Etnikum: <strong>${{mixText(st, 'ethnic')}}</strong></div><div>Vallás: <strong>${{mixText(st, 'religion')}}</strong></div>` : ''}}
            <div style="color:var(--muted);font-size:0.78rem;">${{fmtPop(st.pop)}} lakos · ${{formatRes(st.res)}}</div>
          `;
          tooltip.style.left = Math.min(rect.width - 260, mx + 14) + 'px';
          tooltip.style.top = Math.min(rect.height - 95, my + 14) + 'px';
          tooltip.style.display = 'block';
        }});
        mapCanvas.addEventListener('mouseleave', () => {{ tooltip.style.display = 'none'; }});
        mapCanvas.addEventListener('click', e => {{
          if (drag && drag.moved) return;
          const rect = mapCanvas.getBoundingClientRect();
          const st = stateAt(e.clientX - rect.left, e.clientY - rect.top);
          if (st) selectState(st);
        }});
        mapCanvas.addEventListener('wheel', e => {{
          e.preventDefault();
          const rect = mapCanvas.getBoundingClientRect();
          const mx = e.clientX - rect.left, my = e.clientY - rect.top;
          const wx = mx / view.s + view.x, wy = my / view.s + view.y;
          view.s *= Math.exp(-e.deltaY * 0.0015);
          clampView(rect);
          view.x = wx - mx / view.s; view.y = wy - my / view.s;
          document.querySelectorAll('[data-region]').forEach(b => b.classList.remove('active'));
          render();
        }}, {{ passive: false }});

        // Lapozható State tulajdonosi táblázat (mind az 1 081 State-hez)
        let statePage = 1;
        const STATE_PAGE_SIZE = 25;
        let filteredStates = ALL_STATES;

        function renderStatesTable(resetPage) {{
          if (!document.getElementById('statesTableBody')) return;
          if (resetPage) statePage = 1;
          const q = document.getElementById('stateSearch').value.trim().toLowerCase();
          const ownerF = document.getElementById('stateOwnerFilter').value;
          const contF = document.getElementById('stateContFilter').value;

          filteredStates = ALL_STATES.filter(st => {{
            if (ownerF && st.tag !== ownerF) return false;
            if (contF === 'OCC' && !st.occ) return false;
            if (contF && contF !== 'OCC' && String(st.cont) !== contF) return false;
            if (q) {{
              const hay = `${{st.n}} ${{st.k}} ${{st.hid}} ${{st.tag}} ${{st.cname}}`.toLowerCase();
              if (!hay.includes(q)) return false;
            }}
            return true;
          }});

          document.getElementById('stateMatchCount').textContent = filteredStates.length;
          const totalPages = Math.max(1, Math.ceil(filteredStates.length / STATE_PAGE_SIZE));
          statePage = Math.min(Math.max(1, statePage), totalPages);
          const start = (statePage - 1) * STATE_PAGE_SIZE;
          const slice = filteredStates.slice(start, start + STATE_PAGE_SIZE);

          const tbody = document.getElementById('statesTableBody');
          tbody.innerHTML = slice.map(st => {{
            const occBadge = st.occ
              ? `<br><span class="badge badge-war">Megszállva: ${{st.occ.tag}} ${{st.occ.beke ? "(háború nélkül)" : "(" + st.occ.progress + "%)"}}</span>`
              : '';
            const adminCell = IS_ADMIN ? `
              <td>
                <form method="post" action="/state/transfer" style="display:flex;gap:5px;margin:0;">
                  <input type="hidden" name="state_id" value="${{st.id}}">
                  <select name="target_tag" style="width:auto;padding:3px 6px;font-size:0.78rem;">${{TRANSFER_OPTIONS_HTML}}</select>
                  <button class="btn btn-sm" type="submit">OK</button>
                </form>
              </td>` : '';
            return `
              <tr onclick="selectState(ALL_STATES.find(x => x.id === ${{st.id}}))" style="cursor:pointer;">
                <td><strong>${{st.n}}</strong>${{IS_ADMIN ? ` <small class="muted">#${{st.hid}}</small>` : ''}}${{st.cat ? `<br><small class="muted">${{CAT_HU[st.cat] || st.cat}}</small>` : ""}}</td>
                <td><span class="swatch" style="background:${{tagColor(st.tag)}}"></span>${{st.cname}}${{occBadge}}</td>
                <td>${{CONT_NAMES[st.cont] || st.cont}}<br><small class="muted">${{TERR_NAMES[st.terr] || st.terr}}</small></td>
                <td class="num">${{fmtPop(st.pop)}}</td>
                <td class="num">${{fmtNum(st.dev)}}</td>
                <td class="num">${{fmtNum(st.inf)}}</td>
                <td>${{formatRes(st.res)}}</td>
                ${{adminCell}}
              </tr>`;
          }}).join('') || `<tr><td colspan="${{IS_ADMIN ? 8 : 7}}">Nincs a szűrésnek megfelelő régió.</td></tr>`;

          document.getElementById('statePageInfo').textContent =
            filteredStates.length ? `${{start + 1}}–${{start + slice.length}}, összesen ${{filteredStates.length}}` : '';
        }}

        function changeStatePage(delta) {{
          statePage += delta;
          renderStatesTable(false);
        }}

        function filterTable() {{
          const q = document.getElementById('searchBox').value.toLowerCase();
          for (const row of document.querySelectorAll('#countryTable tbody tr')) {{
            row.style.display = row.innerText.toLowerCase().includes(q) ? '' : 'none';
          }}
        }}

        {profile.PANEL_JS}
        function setMode(mode, btn) {{
          document.getElementById('mapColorMode').value = mode;
          btn = btn || document.querySelector('[data-mode="' + mode + '"]');
          document.querySelectorAll('[data-mode]').forEach(b => b.classList.toggle('active', b === btn));
          if (mode === 'election') {{ drawMap(); valBetolt(); return; }}
          if (mode === 'war') {{ haboruPanel(); drawMap(); return; }}
          if (!document.getElementById('valPanel').hidden || (document.getElementById('etnoSav') && mode !== 'ethnic' && mode !== 'religion'))
            document.getElementById('selectedStateBar').innerHTML = SAV_ALAP;
          document.getElementById('valPanel').hidden = true;
          drawMap();
        }}
        // a térkép a fejléc alatt a képernyő teljes magasságát kitölti
        function sizeMap() {{
          const w = document.querySelector('.map-hero .map-wrap');
          if (!w) return;
          const top = w.getBoundingClientRect().top + window.scrollY;
          w.style.height = Math.max(420, window.innerHeight - top) + 'px';
        }}
        sizeMap();
        window.addEventListener('resize', () => {{ sizeMap(); render(); }});
        initMap();
        renderStatesTable(1);
        </script>"""
    return _render_page("Térkép", body, is_admin=is_admin, flash=flash, dateline=dateline_html)


async def handle_api_valasztas(request: web.Request) -> web.Response:
    """A világtérkép Választások módjának adatai."""
    from utils.web_usa import vilagterkep_adat
    async with get_session() as session:
        return web.json_response(await vilagterkep_adat(session))


async def handle_gamestate_update(request: web.Request) -> web.Response:
    data = await request.post()
    async with _ADMIN_WRITE_LOCK:
        async with get_session() as session:
            gs = await session.scalar(select(GameState).limit(1))
            if not gs:
                gs = GameState()
                session.add(gs)
            try:
                gs.current_round = _parse_int(data.get("current_round"), gs.current_round or 0, min_val=0, max_val=100_000)
                gs.era_name = str(data.get("era_name", gs.era_name or "1919–1939")).strip()[:80] or "1919–1939"
                gs.start_year = _parse_int(data.get("start_year"), gs.start_year or 1921, min_val=1, max_val=9999)
                gs.game_years_per_round = _parse_finite_float(
                    data.get("game_years_per_round"), gs.game_years_per_round or 0.5, min_val=0.05, max_val=100.0
                )
                gs.round_duration_days = _parse_finite_float(
                    data.get("round_duration_days"), gs.round_duration_days or 1.0, min_val=0.1, max_val=3650.0
                )
            except (ValueError, TypeError):
                raise web.HTTPFound("/?msg=Hibas+szamformatum")
    raise web.HTTPFound("/?msg=Vilagallapot+frissitve")


async def handle_round_close(request: web.Request) -> web.Response:
    if _ROUND_CLOSE_LOCK.locked():
        raise web.HTTPFound("/?msg=Mar+folyamatban+van+egy+korzaras")

    from simulation.round_manager import RoundManager

    async with _ROUND_CLOSE_LOCK:
        async with _ADMIN_WRITE_LOCK:
            try:
                async with get_session() as session:
                    res = await RoundManager().close_round(session)
                    if "error" in res:
                        raise web.HTTPFound(f"/?msg=Hiba:+{res['error']}")
                    closed_rnd = res.get("round")
            except web.HTTPException:
                raise
            except Exception as exc:
                logger.exception("Hiba a webes korzaras soran: %s", exc)
                raise web.HTTPFound("/?msg=Hiba+tortent+a+korzaras+soran")
    raise web.HTTPFound(f"/?msg=Kor+%23{closed_rnd}+sikeresen+lezarva")


async def handle_country_edit(request: web.Request) -> web.Response:
    tag = request.match_info["tag"].upper()
    flash = request.query.get("msg", "")

    async with get_session() as session:
        country = await session.scalar(select(Country).where(Country.tag == tag))
        if not country:
            return _render_page("Nem található", "<div class='card'>Nincs ilyen ország.</div>", is_admin=True)

        if request.method == "POST":
            data = await request.post()
            async with _ADMIN_WRITE_LOCK:
                async with get_session() as write_session:
                    c_edit = await write_session.scalar(select(Country).where(Country.tag == tag))
                    if not c_edit:
                        raise web.HTTPFound("/?msg=Orszag+nem+talalhato")
                    try:
                        c_edit.name = str(data.get("name", c_edit.name)).strip()[:100] or c_edit.name
                        uid_raw = str(data.get("discord_user_id", "")).strip()
                        if uid_raw == "":
                            c_edit.discord_user_id = None
                        elif uid_raw.isdigit() and 15 <= len(uid_raw) <= 22:
                            c_edit.discord_user_id = int(uid_raw)
                        else:
                            raise ValueError("Érvénytelen Discord ID formátum.")

                        c_edit.is_active = data.get("is_active") == "on"
                        c_edit.government_type = str(data.get("government_type", c_edit.government_type)).strip()[:40]
                        c_edit.economic_system = str(data.get("economic_system", c_edit.economic_system)).strip()[:40]

                        await profile.apply_profile_form(write_session, c_edit, data)

                        c_edit.gdp = _parse_finite_float(data.get("gdp"), c_edit.gdp or 0.0, min_val=0.0, max_val=1e16)
                        c_edit.treasury = _parse_finite_float(
                            data.get("treasury"), c_edit.treasury or 0.0, min_val=-1e16, max_val=1e16
                        )
                        c_edit.national_debt = _parse_finite_float(
                            data.get("national_debt"), c_edit.national_debt or 0.0, min_val=0.0, max_val=1e16
                        )

                        c_edit.tax_rate = (
                            _parse_finite_float(
                                data.get("tax_rate_pct"), (nz(c_edit.tax_rate, 0.25)) * 100.0, min_val=0.0, max_val=100.0
                            )
                            / 100.0
                        )
                        c_edit.stability = (
                            _parse_finite_float(
                                data.get("stability_pct"), (nz(c_edit.stability, 0.5)) * 100.0, min_val=0.0, max_val=100.0
                            )
                            / 100.0
                        )
                        c_edit.corruption = (
                            _parse_finite_float(
                                data.get("corruption_pct"), (nz(c_edit.corruption, 0.3)) * 100.0, min_val=0.0, max_val=100.0
                            )
                            / 100.0
                        )
                        c_edit.literacy_rate = (
                            _parse_finite_float(
                                data.get("literacy_pct"), (c_edit.literacy_rate or 0.5) * 100.0, min_val=0.0, max_val=100.0
                            )
                            / 100.0
                        )

                        c_edit.technology_level = _parse_finite_float(
                            data.get("technology_level"), c_edit.technology_level or 3.0, min_val=0.0, max_val=10.0
                        )
                        c_edit.infrastructure_level = _parse_finite_float(
                            data.get("infrastructure_level"), c_edit.infrastructure_level or 3.0, min_val=0.0, max_val=10.0
                        )
                        c_edit.intel_level = _parse_int(data.get("intel_level"), c_edit.intel_level or 1, min_val=1, max_val=100)
                        c_edit.counter_intel_level = _parse_int(
                            data.get("counter_intel_level"), c_edit.counter_intel_level or 1, min_val=1, max_val=100
                        )

                        lord_tag = str(data.get("overlord_tag", "")).strip().upper()
                        sub_type = str(data.get("subject_type", "")).strip()
                        if not lord_tag or sub_type not in ("colony", "puppet"):
                            c_edit.overlord_id = None
                            c_edit.subject_type = None
                        else:
                            lord_c = await write_session.scalar(select(Country).where(Country.tag == lord_tag))
                            if not lord_c or lord_c.id == c_edit.id or lord_c.overlord_id == c_edit.id:
                                raise ValueError("Érvénytelen úr.")
                            c_edit.overlord_id = lord_c.id
                            c_edit.subject_type = sub_type
                        c_edit.autonomy = _parse_finite_float(
                            data.get("autonomy"), c_edit.autonomy or 0.0, min_val=0.0, max_val=100.0
                        )
                        c_edit.tribute_rate = (
                            _parse_finite_float(
                                data.get("tribute_pct"), (c_edit.tribute_rate or 0.0) * 100.0, min_val=0.0, max_val=50.0
                            )
                            / 100.0
                        )

                        if "political_power" in data and await _table_exists(write_session, "political_profiles"):
                            pp_val = _parse_finite_float(data["political_power"], 50.0, min_val=0.0, max_val=200.0)
                            await write_session.execute(
                                text("UPDATE political_profiles SET political_power = :pp WHERE country_id = :cid"),
                                {"pp": pp_val, "cid": c_edit.id},
                            )
                        if "ruling_party" in data and await _table_exists(write_session, "political_profiles"):
                            party_args = {"party": str(data["ruling_party"]).strip()[:80] or "Nemzeti Kormány", "cid": c_edit.id}
                            updated = await write_session.execute(
                                text("UPDATE political_profiles SET ruling_party = :party WHERE country_id = :cid"), party_args
                            )
                            if updated.rowcount == 0:  # még nem futott kör, nincs politikai profilja
                                await write_session.execute(
                                    text("""
                                        INSERT INTO political_profiles
                                            (country_id, political_power, ruling_party, opposition_strength, last_emergency_round)
                                        VALUES (:cid, 50.0, :party, 0.2, -10)
                                    """),
                                    party_args,
                                )
                    except (ValueError, TypeError):
                        raise web.HTTPFound(f"/country/{tag}?msg=Hibas+bemeneti+adat")

            raise web.HTTPFound(f"/country/{tag}?msg=Valtoztatasok+elmentve")

        mods = (
            await session.scalars(
                select(Modifier).where(Modifier.country_id == country.id, Modifier.is_active == True)
            )
        ).all()

        owned_states = (
            await session.scalars(
                select(State).where(State.country_id == country.id).order_by(State.hoi4_state_id.asc())
            )
        ).all()

        pp_field = party_field = ""
        if await _table_exists(session, "political_profiles"):
            row = (
                await session.execute(
                    text("SELECT political_power, ruling_party FROM political_profiles WHERE country_id = :cid"),
                    {"cid": country.id},
                )
            ).first()
            if row is not None:
                pp_field = f'<div><label>Politikai erő (PP)</label><input type="number" step="0.5" name="political_power" value="{float(row[0]):.1f}"></div>'
            partok = {}
            if await _table_exists(session, "political_parties"):
                partok = {r[0]: r[1] for r in (await session.execute(
                    text("SELECT short, name FROM political_parties WHERE country_id = :cid ORDER BY support DESC"), {"cid": country.id})).all()}
            # ahol vannak pártok, a rövidítés tárolódik (a választás is azt írja)
            party_field = (f'<div><label>Kormánypárt</label><select name="ruling_party" form="countryForm">'
                           f'{profile.options_html(partok, row[1] if row else None, None if row else "Nincs megadva")}</select></div>') if partok else \
                f'<div><label>Kormánypárt</label><input type="text" name="ruling_party" form="countryForm" maxlength="80" value="{_esc(row[1] if row else '')}"></div>'

        mod_rows = []
        for m in mods:
            mod_rows.append(f"""
                <tr>
                  <td>{m.id}</td>
                  <td>{_esc(m.name)}</td>
                  <td><code>{_esc(m.modifier_type)}</code></td>
                  <td>{m.value:+.4f}</td>
                  <td>{m.expires_round if m.expires_round is not None else 'Állandó'}</td>
                  <td>
                    <form method="post" action="/country/{_esc(tag)}/modifier/delete" style="margin:0;">
                      <input type="hidden" name="mod_id" value="{m.id}">
                      <button class="btn btn-danger btn-sm" type="submit">Törlés</button>
                    </form>
                  </td>
                </tr>""")

        state_badges = " ".join(
            f'<span class="badge" style="margin:2px;">#{s.hoi4_state_id} {_esc(s.name)} ({_fmt_pop(s.current_population or s.base_population)})</span>'
            for s in owned_states
        ) or "<span style='color:var(--muted)'>Nincs hozzárendelt régió.</span>"

        checked = "checked" if country.is_active else ""
        lord_obj = await session.get(Country, country.overlord_id) if country.overlord_id else None
        subs = (
            await session.scalars(
                select(Country).where(Country.overlord_id == country.id).order_by(Country.total_population.desc())
            )
        ).all()
        _sl = {"colony": "gyarmat", "puppet": "báb"}
        sub_opts = "".join(
            f'<option value="{v}" {"selected" if (country.subject_type or "") == v else ""}>{lbl}</option>'
            for v, lbl in (("", "független"), ("colony", "gyarmat"), ("puppet", "báb"))
        )
        subs_html = ", ".join(
            f'<a href="/country/{_esc(sc.tag)}">{_esc(sc.name)}</a> ({_sl.get(sc.subject_type or "", "?")})' for sc in subs
        )
        subject_card = f"""
        <div class="card">
          <h3 style="margin-top:0;">Alárendeltség</h3>
          {f'<p>Alattvalói ({len(subs)}): {subs_html}</p>' if subs else ''}
          <div class="form-grid">
            <div><label>Viszony</label><select name="subject_type" form="countryForm">{sub_opts}</select></div>
            <div><label>Ura (tag)</label><input type="text" name="overlord_tag" form="countryForm" value="{_esc(lord_obj.tag if lord_obj else '')}" placeholder="pl. ENG"></div>
            <div><label>Autonómia (0–100)</label><input type="number" step="1" min="0" max="100" name="autonomy" form="countryForm" value="{country.autonomy or 0:.0f}"></div>
            <div><label>Adó az úrnak (%)</label><input type="number" step="1" min="0" max="50" name="tribute_pct" form="countryForm" value="{(country.tribute_rate or 0)*100:.0f}"></div>
          </div>
          <p style="color:var(--muted);margin-bottom:0;">A mentés gomb a fenti űrlapon menti ezt is. 100-as autonómiánál az alattvaló békésen kiválhat.</p>
        </div>"""
        from utils.arculat import arculat
        arc = await arculat(session, country)
        profile_card = f"""
        <div class="card">
          <h3 style="margin-top:0;">Adatlap a térképen</h3>
          <div class="form-grid">
            <div><label>Hivatalos név (a térképen)</label><input type="text" name="official_name" form="countryForm" maxlength="120" value="{_esc(country.official_name)}" placeholder="pl. Magyar Királyság"></div>
            <div><label>Vezető neve</label><input type="text" name="leader_name" form="countryForm" maxlength="80" value="{_esc(arc["nev"] or country.leader_name)}"></div>
            <div><label>Vezető címe</label><input type="text" name="leader_title" form="countryForm" maxlength="80" value="{_esc(arc["cim"] or country.leader_title)}" placeholder="pl. Kormányzó"></div>
            <div><label>Vezető képe (https link)</label><input type="url" name="leader_image" form="countryForm" maxlength="500" pattern="https://.*" value="{_esc(country.leader_image)}"></div>
            <div><label>Ideológia</label><select name="ideology" form="countryForm">{profile.options_html(profile.IDEOLOGIES, country.ideology, "A játékbeli rendszer szerint")}</select></div>
            {party_field}
            <div><label>Államforma</label><select name="state_form" form="countryForm">{profile.options_html(profile.STATE_FORMS, country.state_form, "Nincs megadva")}</select></div>
            <div><label>Államvallás</label><select name="state_religion" form="countryForm">{profile.options_html(profile.RELIGIONS, country.state_religion, "Nincs megadva")}</select></div>
          </div>
          <p style="color:var(--muted);margin-bottom:10px;">Ezek csak a megjelenítést változtatják, a szimulációt nem.</p>
          <button class="btn" type="submit" form="countryForm">Adatlap mentése</button>
        </div>"""
        body = f"""
        <div style="margin-bottom:12px;"><a href="/" style="color:var(--accent);text-decoration:none;">← Vissza az országlistához és térképhez</a></div>
        <div class="card">
          <h2 style="margin-top:0;">{_esc(country.name)} <span class="count">{_esc(country.tag)}</span></h2>
          <form method="post" action="/country/{_esc(tag)}" id="countryForm">
            <div class="form-grid">
              <div><label>Ország neve</label><input type="text" name="name" value="{_esc(country.name)}"></div>
              <div><label>Játékos Discord ID</label><input type="text" name="discord_user_id" value="{_esc(country.discord_user_id or '')}" placeholder="Üres = NPC"></div>
              <div><label>Játékbeli rendszer (bónuszokhoz)</label><select name="government_type">{profile.options_html(profile.GAME_SYSTEMS, country.government_type)}</select></div>
              <div><label>Gazdasági rendszer</label><select name="economic_system">{profile.options_html(profile.ECONOMIES, country.economic_system)}</select></div>

              <div><label>GDP ($)</label><input type="number" step="any" name="gdp" value="{country.gdp or 0}"></div>
              <div><label>Kincstár ($)</label><input type="number" step="any" name="treasury" value="{country.treasury or 0}"></div>
              <div><label>Államadósság ($)</label><input type="number" step="any" name="national_debt" value="{country.national_debt or 0}"></div>
              <div><label>Adókulcs (%)</label><input type="number" step="0.5" min="0" max="100" name="tax_rate_pct" value="{(country.tax_rate or 0)*100:.1f}"></div>

              <div><label>Stabilitás (%)</label><input type="number" step="0.5" min="0" max="100" name="stability_pct" value="{(country.stability or 0)*100:.1f}"></div>
              <div><label>Korrupció (%)</label><input type="number" step="0.5" min="0" max="100" name="corruption_pct" value="{(country.corruption or 0)*100:.1f}"></div>
              <div><label>Írástudás (%)</label><input type="number" step="0.5" min="0" max="100" name="literacy_pct" value="{(country.literacy_rate or 0)*100:.1f}"></div>
              <div><label>Technológia (0–10)</label><input type="number" step="0.1" min="0" max="10" name="technology_level" value="{country.technology_level or 3.0:.2f}"></div>

              <div><label>Infrastruktúra (0–10)</label><input type="number" step="0.1" min="0" max="10" name="infrastructure_level" value="{country.infrastructure_level or 3.0:.2f}"></div>
              <div><label>Hírszerzés (1–100)</label><input type="number" min="1" max="100" name="intel_level" value="{country.intel_level or 1}"></div>
              <div><label>Elhárítás (1–100)</label><input type="number" min="1" max="100" name="counter_intel_level" value="{country.counter_intel_level or 1}"></div>
              {pp_field}
            </div>
            <div style="margin-top:14px;">
              <label style="display:inline-flex;align-items:center;gap:8px;cursor:pointer;color:var(--text);">
                <input type="checkbox" name="is_active" {checked} style="width:auto;"> Aktív játszható ország
              </label>
            </div>
            <div style="margin-top:16px;">
              <button class="btn" type="submit">Változtatások mentése</button>
            </div>
          </form>
        </div>

        {profile_card}

        {subject_card}

        <div class="card">
          <h3 style="margin-top:0;">Régiói <span class="count">{len(owned_states)}</span></h3>
          <div style="line-height:1.9;">{state_badges}</div>
        </div>

        <div class="card">
          <h3 style="margin-top:0;">Módosítók <span class="count">{len(mods)}</span></h3>
          <table>
            <thead><tr><th>ID</th><th>Név</th><th>Típus</th><th>Érték</th><th>Lejárat</th><th></th></tr></thead>
            <tbody>{''.join(mod_rows) if mod_rows else '<tr><td colspan="6">Nincs aktív módosító.</td></tr>'}</tbody>
          </table>

          <h4 style="margin-bottom:8px;">Új módosító</h4>
          <form method="post" action="/country/{_esc(tag)}/modifier/add" class="form-grid" style="align-items:end;">
            <div><label>Megnevezés</label><input type="text" name="name" placeholder="pl. Ipari támogatás" required></div>
            <div>
              <label>Típus</label>
              <select name="modifier_type">
                <option value="GROWTH">GROWTH (GDP növekedés)</option>
                <option value="TRADE">TRADE (Kereskedelem)</option>
                <option value="TAX_EFFICIENCY">TAX_EFFICIENCY (Adóhatékonyság)</option>
                <option value="MILITARY">MILITARY (Katonai erő)</option>
                <option value="STABILITY">STABILITY (Stabilitás)</option>
                <option value="TECH_RESEARCH">TECH_RESEARCH (Kutatás)</option>
                <option value="INFRASTRUCTURE">INFRASTRUCTURE (Infrastruktúra)</option>
              </select>
            </div>
            <div><label>Érték (pl. 0.03 = +3%)</label><input type="number" step="0.005" name="value" value="0.02" required></div>
            <div><label>Időtartam (kör, üres = állandó)</label><input type="number" min="1" name="duration" placeholder="pl. 3"></div>
            <div><button class="btn" type="submit">Hozzáadás</button></div>
          </form>
        </div>"""
    return _render_page(f"{country.name} ({tag})", body, is_admin=True, flash=flash)


async def handle_modifier_add(request: web.Request) -> web.Response:
    tag = request.match_info["tag"].upper()
    data = await request.post()
    mod_type = str(data.get("modifier_type", "GROWTH")).strip()
    if mod_type not in ALLOWED_MODIFIER_TYPES:
        raise web.HTTPFound(f"/country/{tag}?msg=Ervenytelen+modosito+tipus")

    try:
        mod_val = _parse_finite_float(data.get("value"), 0.0, min_val=-5.0, max_val=5.0)
        dur_raw = str(data.get("duration", "")).strip()
        dur_int = _parse_int(dur_raw, 0, min_val=1, max_val=500) if dur_raw != "" else None
    except (ValueError, TypeError):
        raise web.HTTPFound(f"/country/{tag}?msg=Hibas+szamformatum")

    mod_name = str(data.get("name", "Admin módosító")).strip()[:80] or "Admin módosító"

    async with _ADMIN_WRITE_LOCK:
        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.tag == tag))
            if country:
                gs = await session.scalar(select(GameState).limit(1))
                cur_rnd = gs.current_round if gs else 0
                exp_rnd = (cur_rnd + dur_int) if dur_int is not None else None
                session.add(
                    Modifier(
                        country_id=country.id,
                        name=mod_name,
                        modifier_type=mod_type,
                        value=mod_val,
                        description="Web Admin felületről hozzáadva",
                        applied_round=cur_rnd,
                        expires_round=exp_rnd,
                        is_active=True,
                    )
                )
    raise web.HTTPFound(f"/country/{tag}?msg=Modosito+hozzaadva")


async def handle_modifier_delete(request: web.Request) -> web.Response:
    tag = request.match_info["tag"].upper()
    data = await request.post()
    try:
        mod_id = _parse_int(data.get("mod_id"), 0, min_val=1)
    except (ValueError, TypeError):
        raise web.HTTPFound(f"/country/{tag}?msg=Hibas+modosito+ID")

    async with _ADMIN_WRITE_LOCK:
        async with get_session() as session:
            country = await session.scalar(select(Country).where(Country.tag == tag))
            mod = await session.get(Modifier, mod_id)
            if country and mod and mod.country_id == country.id:
                mod.is_active = False
    raise web.HTTPFound(f"/country/{tag}?msg=Modosito+torolve")


async def handle_research(request: web.Request) -> web.Response:
    """Nyilvános kutatási fa: egy ország kutatott, futó és elérhető technológiái."""
    from simulation.tech_tree import (TECHS, FOLDERS, BRANCHES, layout, effect_text, is_available,
                                      cost_and_rp, branch_progress, tech_name)
    from cogs.research import ResearchedTech, TechProject, current_game_year
    tag = (request.query.get("orszag") or "").upper()
    is_admin = _is_authenticated(request)
    jatekos = _jatekos(request)
    async with get_session() as session:
        countries = (await session.scalars(select(Country).order_by(Country.name))).all()
        sajat = next((c for c in countries if jatekos and str(c.discord_user_id or "") == str(jatekos["id"])), None)
        if not is_admin:
            if not sajat:
                return _render_page("Kutatás", _belepes_kartya(
                    "A kutatási fát az ország vezetője látja",
                    "Lépj be a Discord-fiókoddal, és megjelenik az országod kutatási fája."
                    if not jatekos else "A Discord-fiókodhoz még nincs ország rendelve. Kérd meg a játékvezetőt."
                ), is_admin=False)
            countries = [sajat]
        country = next((c for c in countries if c.tag == tag), None)
        if not country:
            country = sajat or next((c for c in countries if c.discord_user_id), None) or next((c for c in countries if c.tag == "HUN"), countries[0])
        have = set((await session.scalars(select(ResearchedTech.tech_key).where(ResearchedTech.country_id == country.id))).all())
        running = {p.tech_key: p for p in (await session.scalars(select(TechProject).where(TechProject.country_id == country.id))).all()}
        year = await current_game_year(session)
    gdp = float(country.gdp or 0)
    sym = country.currency_symbol or "$"

    opts = "".join(f'<option value="{_esc(c.tag)}"{" selected" if c.id == country.id else ""}>{_esc(c.name)} ({_esc(c.tag)})</option>'
                   for c in countries)

    async with get_session() as session:
        from cogs.research import calculate_daily_rp, get_max_research_slots
        c2 = await session.get(Country, country.id)
        rp_rate = await calculate_daily_rp(session, c2)
        slots = get_max_research_slots(c2)
    per_slot = max(1.0, rp_rate / max(1, max(len(running), slots)))

    def icon_url(k):
        v = f"{country.tag}/{k}.png"
        if v in TECH_ICON_FILES:
            return "/tech-icons/" + v
        return "/tech-icons/" + k + ".png" if f"{k}.png" in TECH_ICON_FILES else ""

    CW, RH, NW, NH, TOP, LEFT = 166, 100, 150, 84, 14, 64
    tabs, panes = [], []
    for i, (fk, fname) in enumerate(FOLDERS.items()):
        pos = layout(fk)
        if not pos:
            continue
        ncol = max(c for c, _ in pos.values()) + 1
        nrow = max(r for _, r in pos.values()) + 1
        width, height = LEFT + ncol * CW + 10, TOP + nrow * RH + 10
        done_n = sum(1 for k in pos if k in have)
        tabs.append(f'<button type="button" class="hz-tab{" active" if i == 0 else ""}" data-folder="{fk}" '
                    f'onclick="showFolder(\'{fk}\', this)">{_esc(fname)}<small>{done_n}/{len(pos)}</small></button>')
        row_year = {}
        for k, (c, r) in pos.items():
            row_year[r] = min(row_year.get(r, 9999), TECHS[k]["year"])
        deco, lines, nodes = [], [], []
        for r in range(nrow):
            yy = TOP + r * RH
            deco.append(f'<div class="hz-row{" alt" if r % 2 else ""}" style="top:{yy - 8}px;height:{RH}px"></div>')
            deco.append(f'<div class="hz-year" style="top:{yy + NH / 2 - 10}px">{row_year.get(r, "")}</div>')
        for k, (c, r) in pos.items():
            t = TECHS[k]
            x, y = LEFT + c * CW, TOP + r * RH
            for rq in t["req"]:
                if rq in pos:
                    pc, pr = pos[rq]
                    x1, y1 = LEFT + pc * CW + NW / 2, TOP + pr * RH + NH
                    x2, y2 = x + NW / 2, y
                    my = y2 - 8
                    cls = "done" if rq in have else ""
                    lines.append(f'<path class="{cls}" d="M{x1} {y1} V{my} H{x2} V{y2}"/>')
            pct = 0.0
            turns = ""
            if k in have:
                st, note = "done", "Kész"
            elif k in running:
                p = running[k]
                pct = min(100, (p.progress_rp or 0) / p.required_rp * 100)
                left_rp = max(0.0, p.required_rp - (p.progress_rp or 0))
                n = max(1, -(-left_rp // per_slot))
                st, note, turns = "running", f"Folyamatban: {pct:.0f}%, még kb. {n:.0f} kör", f"{n:.0f} kör"
            elif any(xk in have for xk in t["xor"]):
                st, note = "blocked", "Kizárva: " + ", ".join(tech_name(xk) for xk in t["xor"] if xk in have)
            elif is_available(k, have):
                cc = cost_and_rp(k, year, gdp)
                early = f" (+{(cc['ahead_mult'] - 1) * 100:.0f}% korai)" if cc["years_ahead"] else ""
                n = max(1, -(-cc["required_rp"] // per_slot))
                st, note, turns = "avail", f"Kutatható: {cc['required_rp']:.0f} RP, {_fmt_money(cc['cost'], sym)}{early}, kb. {n:.0f} kör", f"{n:.0f} kör"
            else:
                st, note = "locked", "Előbb kell: " + " vagy ".join(tech_name(rq) for rq in t["req"])
            tip = f"{t['name']} ({t['year']})\n{effect_text(t['fx'])}\n{note}"
            if t["xor"]:
                tip += "\nKizárja: " + ", ".join(tech_name(xk) for xk in t["xor"])
            img = icon_url(k)
            img_html = f'<img src="{img}" alt="" loading="lazy">' if img else ""
            xor_mark = '<span class="hz-xor">⇄</span>' if t["xor"] else ""
            bar = f'<span class="hz-bar"><span style="width:{pct:.0f}%"></span></span>' if st == "running" else ""
            badge = f'<span class="hz-turns">{turns}</span>' if turns else ""
            check = '<span class="hz-check" aria-hidden="true">✓</span>' if st == "done" else ""
            nodes.append(f'<div class="hz-node {st}" style="left:{x}px;top:{y}px" title="{_esc(tip)}" tabindex="0">'
                         f'<span class="hz-name">{_esc(t["name"])}{xor_mark}</span>'
                         f'<span class="hz-img">{img_html}</span>{badge}{check}{bar}</div>')
        panes.append(f'<div class="hz-pane" data-pane="{fk}" style="{"" if i == 0 else "display:none"}">'
                     f'<div class="hz-canvas" style="width:{width}px;height:{height}px">{"".join(deco)}'
                     f'<svg class="hz-lines" width="{width}" height="{height}" aria-hidden="true">{"".join(lines)}</svg>'
                     f'{"".join(nodes)}</div></div>')

    body = f"""
    <style>
      .hz-frame {{ display: grid; grid-template-columns: 190px 1fr; border: 2px solid #2b2d27; box-shadow: 0 0 0 1px #6d6a5c, 0 6px 16px rgba(0,0,0,.25);
        background: #3a3c34; margin: 6px 0 10px; }}
      .hz-side {{ background: linear-gradient(#45473e, #34362f); border-right: 2px solid #22241f; padding: 8px 6px; display: flex; flex-direction: column; gap: 4px; }}
      .hz-side h3 {{ color: #e6dfc8; font-size: 1.15rem; margin: 2px 6px 8px; }}
      .hz-tab {{ display: flex; justify-content: space-between; align-items: center; gap: 6px; width: 100%; min-height: 36px; padding: 6px 10px;
        background: #55584c; color: #ece6d2; border: 1px solid #23251f; border-radius: 2px; font: 500 .86rem var(--font-body); cursor: pointer; text-align: left;
        box-shadow: inset 0 1px 0 rgba(255,255,255,.12); }}
      .hz-tab small {{ color: #c9c2a8; font-variant-numeric: tabular-nums; }}
      .hz-tab:hover {{ background: #646859; }}
      .hz-tab.active {{ background: #b59b55; color: #1f1c14; border-color: #e0c77c; }}
      .hz-tab.active small {{ color: #3b321c; }}
      .hz-tab:focus-visible {{ outline: 2px solid #e0c77c; outline-offset: 1px; }}
      .hz-scroll {{ overflow: auto; max-height: 78vh; background: #bdb8a6; }}
      .hz-canvas {{ position: relative; }}
      .hz-row {{ position: absolute; left: 0; right: 0; background: rgba(255,255,255,.07); border-top: 1px solid rgba(60,58,48,.18); }}
      .hz-row.alt {{ background: rgba(0,0,0,.035); }}
      .hz-year {{ position: absolute; left: 10px; font-family: var(--font-head); font-weight: 700; font-size: 1.15rem; color: #4a473c; }}
      .hz-lines {{ position: absolute; inset: 0; }}
      .hz-lines path {{ fill: none; stroke: #5e5b4f; stroke-width: 3; }}
      .hz-lines path.done {{ stroke: #3f6a33; }}
      .hz-node {{ position: absolute; width: {NW}px; height: {NH}px; background: linear-gradient(#5a5d51, #3d4037); border: 2px solid #23251f;
        box-shadow: inset 0 0 0 1px rgba(255,255,255,.12), 0 2px 3px rgba(0,0,0,.35); cursor: help; overflow: hidden; }}
      .hz-node:focus-visible {{ outline: 3px solid #e0c77c; outline-offset: 1px; }}
      .hz-name {{ display: block; height: 22px; padding: 3px 6px 0; background: rgba(20,21,18,.72); color: #f0ead6; font-size: .74rem; font-weight: 600;
        white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
      .hz-img {{ display: flex; align-items: center; justify-content: center; height: {NH - 26}px; padding: 2px 6px; }}
      .hz-img img {{ max-width: 100%; max-height: 100%; object-fit: contain; filter: drop-shadow(0 2px 2px rgba(0,0,0,.45)); }}
      .hz-xor {{ color: #ffcf6e; margin-left: 4px; }}
      .hz-turns {{ position: absolute; right: 3px; bottom: 3px; background: rgba(20,21,18,.75); color: #f0ead6; font-size: .68rem; font-weight: 600; padding: 0 5px; }}
      .hz-check {{ position: absolute; right: 4px; bottom: 2px; color: #b9e39b; font-weight: 700; font-size: .95rem; text-shadow: 0 1px 2px #000; }}
      .hz-bar {{ position: absolute; left: 0; right: 0; bottom: 0; height: 5px; background: #1b2a35; }}
      .hz-bar span {{ display: block; height: 100%; background: #5fa8e0; }}
      .hz-node.done {{ background: linear-gradient(#5f7f4b, #3e5a30); border-color: #2b3f20; }}
      .hz-node.avail {{ border-color: #e0c77c; box-shadow: inset 0 0 0 1px rgba(255,240,190,.35), 0 0 8px 1px rgba(224,199,124,.6); }}
      .hz-node.running {{ background: linear-gradient(#4d7394, #2f4f6b); border-color: #8cc4ee; }}
      .hz-node.locked {{ filter: grayscale(.85) brightness(.85); opacity: .8; }}
      .hz-node.blocked {{ filter: grayscale(1) brightness(.7); opacity: .5; }}
      .hz-node.blocked .hz-name {{ text-decoration: line-through; }}
      .hz-legend {{ display: flex; flex-wrap: wrap; gap: 6px 18px; font-size: .85rem; color: var(--muted); margin: 4px 0; }}
      .hz-legend i {{ display: inline-block; width: 18px; height: 12px; margin-right: 6px; vertical-align: middle; border: 1px solid #23251f; }}
      @media (max-width: 760px) {{ .hz-frame {{ grid-template-columns: 1fr; }} .hz-side {{ flex-direction: row; flex-wrap: wrap; }} .hz-tab {{ width: auto; }} }}
    </style>
    <div class="card">
      <div class="toolbar" style="justify-content:space-between">
        <h2 style="margin:0">Kutatás <span class="count">{_esc(country.name)}, {year} · {rp_rate:.0f} RP/kör · {slots} kutatóhely</span></h2>
        {f"""<form method="get" action="/kutatas" style="margin:0">
          <label for="orszag" style="position:absolute;left:-9999px">Ország</label>
          <select id="orszag" name="orszag" onchange="this.form.submit()" style="width:auto;min-width:260px">{opts}</select>
        </form>""" if opts.count("<option") > 1 else ""}
      </div>
      <div class="hz-frame">
        <div class="hz-side"><h3>Technológiák</h3>{"".join(tabs)}</div>
        <div class="hz-scroll">{"".join(panes)}</div>
      </div>
      <div class="hz-legend">
        <span><i style="background:linear-gradient(#5f7f4b,#3e5a30)"></i>kész</span>
        <span><i style="background:#4b4e44;border-color:#e0c77c;box-shadow:0 0 5px #e0c77c"></i>most kutatható</span>
        <span><i style="background:linear-gradient(#4d7394,#2f4f6b)"></i>folyamatban</span>
        <span><i style="background:#7c7c76;opacity:.8"></i>előfeltétel hiányzik</span>
        <span><i style="background:#555;opacity:.5"></i>kizárva</span>
        <span><b style="color:#b8860b">⇄</b> választós: a párja kizáródik</span>
      </div>
      <p class="muted" style="font-size:.88rem">Vidd az egeret egy technológia fölé a hatásért, az árért és a becsült körszámért.
        Kutatni Discordon lehet: <code>/research start</code>.</p>
    </div>
    <script>
      function showFolder(f, btn) {{
        document.querySelectorAll('[data-pane]').forEach(p => p.style.display = p.dataset.pane === f ? '' : 'none');
        document.querySelectorAll('[data-folder]').forEach(b => b.classList.toggle('active', b === btn));
      }}
    </script>"""
    return _render_page("Kutatás", body, is_admin=is_admin)


async def handle_affairs_and_logs(request: web.Request) -> web.Response:
    flash = request.query.get("msg", "")
    async with get_session() as session:
        countries = {c.id: c for c in (await session.scalars(select(Country))).all()}
        affairs = (await session.scalars(select(InternalAffair).order_by(desc(InternalAffair.id)).limit(25))).all()
        logs = (await session.scalars(select(RoundLog).where(RoundLog.event_type != "AI_TURN").order_by(desc(RoundLog.id)).limit(30))).all()

        affair_rows = []
        for a in affairs:
            c = countries.get(a.country_id)
            ctag = c.tag if c else str(a.country_id)
            badge_cls = "badge-warn" if a.status == "pending" else ("badge-on" if a.status == "approved" else "badge-off")
            affair_rows.append(f"""
                <tr>
                  <td>#{a.id}</td>
                  <td><strong>{_esc(ctag)}</strong> (Kör #{a.round_number})</td>
                  <td><strong>{_esc(a.title)}</strong><br><small style="color:var(--muted);">{_esc((a.description or '')[:140])}</small></td>
                  <td><span class="badge {badge_cls}">{_esc(a.status)}</span></td>
                  <td>
                    <form method="post" action="/affairs/status" style="display:flex;gap:6px;margin:0;">
                      <input type="hidden" name="affair_id" value="{a.id}">
                      <select name="status" style="width:auto;">
                        <option value="approved" {'selected' if a.status=='approved' else ''}>approved</option>
                        <option value="partial" {'selected' if a.status=='partial' else ''}>partial</option>
                        <option value="rejected" {'selected' if a.status=='rejected' else ''}>rejected</option>
                        <option value="pending" {'selected' if a.status=='pending' else ''}>pending</option>
                      </select>
                      <button class="btn btn-sm" type="submit">OK</button>
                    </form>
                  </td>
                </tr>""")

        log_rows = []
        for lg in logs:
            c = countries.get(lg.country_id) if lg.country_id else None
            ctag = c.tag if c else "VILÁG"
            log_rows.append(f"""
                <tr>
                  <td>#{lg.round_number}</td>
                  <td><strong>{_esc(ctag)}</strong></td>
                  <td><code>{_esc(lg.event_type)}</code></td>
                  <td>{_esc(lg.description)}</td>
                </tr>""")

        body = f"""
        <div class="card">
          <h3 style="margin-top:0;">Belpolitikai ügyek <span class="count">az utolsó 25</span></h3>
          <table>
            <thead><tr><th>ID</th><th>Ország</th><th>Cím és leírás</th><th>Státusz</th><th>Gyors bírálat</th></tr></thead>
            <tbody>{''.join(affair_rows) if affair_rows else '<tr><td colspan="5">Nincs rögzített ügy.</td></tr>'}</tbody>
          </table>
        </div>
        <div class="card">
          <h3 style="margin-top:0;">Eseménynapló <span class="count">az utolsó 30</span></h3>
          <table>
            <thead><tr><th>Kör</th><th>Ország</th><th>Típus</th><th>Leírás</th></tr></thead>
            <tbody>{''.join(log_rows) if log_rows else '<tr><td colspan="4">Nincs naplóbejegyzés.</td></tr>'}</tbody>
          </table>
        </div>"""
    return _render_page("Ügyek és napló", body, is_admin=True, flash=flash)


async def handle_affair_status(request: web.Request) -> web.Response:
    data = await request.post()
    try:
        affair_id = _parse_int(data.get("affair_id"), 0, min_val=1)
    except (ValueError, TypeError):
        raise web.HTTPFound("/affairs?msg=Hibas+ugy+ID")

    new_status = str(data.get("status", "pending")).strip()
    if new_status not in ALLOWED_AFFAIR_STATUSES:
        raise web.HTTPFound("/affairs?msg=Ervenytelen+statusz")

    async with _ADMIN_WRITE_LOCK:
        async with get_session() as session:
            affair = await session.get(InternalAffair, affair_id)
            if affair:
                affair.status = new_status
    raise web.HTTPFound("/affairs?msg=Ugy+statusza+frissitve")


ELECTIONS_CSS = """
<style>
  .el-head { display: grid; grid-template-columns: 1fr auto auto; align-items: end; gap: 14px 28px; padding-bottom: 14px; border-bottom: 1px solid var(--ink); }
  .el-cim { display: flex; align-items: center; gap: 16px; min-width: 0; }
  .el-cim h2 { margin: 0; font-size: 2.4rem; line-height: 1.05; }
  .el-zaszlo { height: 62px; width: auto; border: 1px solid rgba(0,0,0,.35); box-shadow: 2px 2px 0 rgba(43,38,32,.18); }
  .el-felirat { font-size: .74rem; letter-spacing: .14em; text-transform: uppercase; color: var(--accent); font-weight: 600; }
  .el-allamforma { color: var(--muted); font-size: .92rem; margin-top: 2px; }
  .el-vezeto { display: flex; align-items: center; gap: 10px; }
  .el-vezeto img { width: 48px; height: 60px; object-fit: cover; object-position: top; border: 1px solid rgba(0,0,0,.35); filter: sepia(.25); }
  .el-vezeto small { display: block; font-size: .74rem; letter-spacing: .08em; text-transform: uppercase; color: var(--muted); }
  .el-vezeto b { font-family: var(--font-head); font-size: 1.2rem; color: var(--ink); }
  .el-valaszto { margin: 0; display: flex; flex-direction: column; gap: 3px; }
  .el-valaszto label { font-size: .74rem; letter-spacing: .08em; text-transform: uppercase; color: var(--muted); }
  .el-valaszto select { width: auto; min-width: 240px; }
  .el-meta { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, max-content)); gap: 6px 36px; margin: 12px 0 18px; }
  .el-meta dt { font-size: .72rem; letter-spacing: .08em; text-transform: uppercase; color: var(--muted); }
  .el-meta dd { margin: 0; font-weight: 600; color: var(--ink); font-variant-numeric: tabular-nums; }
  .el-meta dd small { font-weight: 500; color: var(--accent); }
  @media (max-width: 860px) { .el-head { grid-template-columns: 1fr; align-items: start; } .el-cim h2 { font-size: 1.9rem; } .el-valaszto select { width: 100%; } }
  .el-grid { display: grid; grid-template-columns: minmax(300px, 520px) 1fr; gap: 24px; align-items: start; }
  .el-hemi { width: 100%; height: auto; display: block; }
  .el-hemi-cap { text-align: center; font-size: .85rem; color: var(--muted); margin-top: 2px; }
  .el-bar { display: flex; height: 22px; border: 1px solid var(--ink); margin: 6px 0 4px; }
  .el-bar span { display: block; height: 100%; }
  .el-table td, .el-table th { padding: 6px 8px; }
  .el-sw { display: inline-block; width: 11px; height: 11px; margin-right: 7px; vertical-align: -1px; border: 1px solid rgba(0,0,0,.35); }
  .el-gov { font-size: .75rem; font-weight: 600; color: var(--green); border: 1px solid var(--green); padding: 0 5px; margin-left: 6px; white-space: nowrap; }
  .el-banned td { color: var(--muted); text-decoration: line-through; }
  .el-ev { display: grid; grid-template-columns: 70px 1fr; gap: 16px; padding: 10px 0; border-bottom: 1px dotted var(--border-strong); }
  .el-ev:last-child { border-bottom: none; }
  .el-evszam { font-family: var(--font-head); font-size: 1.6rem; font-weight: 700; color: var(--ink); line-height: 1; font-variant-numeric: lining-nums; }
  .el-evlista { display: flex; flex-wrap: wrap; gap: 2px 0; font-size: .93rem; }
  .el-evlista a { color: var(--text); text-decoration: none; padding: 2px 0; }
  .el-evlista a:not(:last-child)::after { content: "·"; color: var(--border-strong); margin: 0 9px; }
  .el-evlista a:hover { color: var(--accent); text-decoration: underline; }
  .el-evlista a[aria-current] { color: var(--accent); font-weight: 600; }
  .el-pending { border-left: 4px solid var(--amber); background: #f3e6c8; padding: 10px 14px; margin-bottom: 14px; }
  .el-pending form { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-top: 8px; }
  .el-pending input[type=text] { max-width: 320px; }
  .el-parl { margin: 0; }
  .el-parl figcaption { font-size: .9rem; color: var(--muted); margin-bottom: 4px; }
  .el-parl figcaption b { color: var(--ink); font-family: "Cormorant Garamond", serif; font-size: 1.15rem; }
  .el-govbar { position: relative; display: flex; height: 20px; margin: 4px 0 8px; font-size: .75rem; font-weight: 600; }
  .el-govbar span { display: flex; align-items: center; padding: 0 6px; white-space: nowrap; overflow: hidden; }
  .el-govbar span:first-child { background: #3d6b45; color: #fff; }
  .el-govbar span:last-child { background: #d9d1c0; color: #2b2620; justify-content: flex-end; }
  .el-govbar i { position: absolute; top: -3px; bottom: -3px; border-left: 2px dashed #2b2620; }
  .el-legend { display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: .84rem; }
  .el-legend b { font-variant-numeric: tabular-nums; }
  .el-leader { display: flex; gap: 12px; align-items: center; }
  .el-leader img.zaszlo { height: 44px; border: 1px solid rgba(0,0,0,.3); }
  .el-leader img.portre { width: 52px; height: 64px; object-fit: cover; object-position: top; border: 1px solid rgba(0,0,0,.3); }
  .el-leader small { display: block; color: var(--muted); }
  .el-tri { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 24px 32px; }
  .el-grid > * { min-width: 0; overflow-x: auto; }
  @media (max-width: 860px) { .el-grid { grid-template-columns: 1fr; } }
</style>
"""


def _hemicycle_svg(groups: list, cim: str = "") -> str:
    """Parlamenti félkör. groups = [(szín, mandátum, címke[, kormányon-e])], balról jobbra.
    A pártok ékekben ülnek, középen szaggatott vonal jelöli a többség határát."""
    groups = [g if len(g) == 4 else (g[0], g[1], g[2], False) for g in groups]
    total = sum(n for _, n, _, _ in groups)
    if total <= 0:
        return ""
    rows = max(2, min(16, int(math.ceil(math.sqrt(total / 2.6)))))
    r_in, r_out = 0.38, 1.0
    radii = [r_in + (r_out - r_in) * i / max(1, rows - 1) for i in range(rows)]
    counts = [int(round(total * r / sum(radii))) for r in radii]
    counts[-1] += total - sum(counts)
    seats = []
    for r, n in zip(radii, counts):
        for k in range(n):
            a = math.pi * (1 - k / (n - 1)) if n > 1 else math.pi / 2
            seats.append((a, r))
    seats.sort(key=lambda s: (-round(s[0], 6), -s[1]))
    gap_r = (r_out - r_in) / max(1, rows - 1)
    gap_a = min(math.pi * r_in / max(1, counts[0] - 1), gap_r)
    dot = 0.42 * min(gap_r, gap_a) if rows > 1 else 0.04
    szinek, cimkek, kormany = [], [], []
    for col, n, lbl, gov in groups:
        szinek += [col] * n
        cimkek += [lbl] * n
        kormany += [gov] * n
    korok = []
    for (a, r), c, l, g in zip(seats, szinek, cimkek, kormany):
        x, y = math.cos(a) * r, -math.sin(a) * r
        korok.append(f'<circle cx="{x:.4f}" cy="{y:.4f}" r="{dot:.4f}" fill="{c}"'
                     + ('' if g else ' fill-opacity="0.9"') + f'><title>{_esc(l)}</title></circle>')
    felso = r_out + dot + 0.03
    title = ", ".join(f"{lbl}: {n}" for _, n, lbl, _ in groups if n)
    tobbseg = total // 2 + 1
    return (f'<svg class="el-hemi" viewBox="-1.08 {-felso - 0.02:.3f} 2.16 {felso + 0.1:.3f}" role="img" aria-label="{_esc(cim or title)}">'
            f'<line x1="0" y1="{-r_in + 0.06:.3f}" x2="0" y2="{-felso:.3f}" stroke="#2b2620" stroke-width="0.006" stroke-dasharray="0.02 0.015"/>'
            f'{"".join(korok)}'
            f'<text x="0" y="-0.12" text-anchor="middle" font-size="0.2" font-family="Cormorant Garamond, serif" '
            f'font-weight="700" fill="#2b2620">{total}</text>'
            f'<text x="0" y="0.0" text-anchor="middle" font-size="0.065" font-family="Fira Sans, sans-serif" '
            f'fill="#6b6253">többséghez {tobbseg}</text></svg>')


def _parlament_blokk(groups: list, cim: str, alcim: str = "") -> str:
    """Félkör + kormány/ellenzék sáv + jelmagyarázat. groups mint a _hemicycle_svg-nél."""
    groups = [g if len(g) == 4 else (g[0], g[1], g[2], False) for g in groups]
    total = sum(n for _, n, _, _ in groups) or 1
    gov = sum(n for _, n, _, g in groups if g)
    sav = ""
    if gov:
        sav = (f'<div class="el-govbar"><span style="width:{gov * 100 / total:.2f}%">Kormány {gov}</span>'
               f'<span style="width:{(total - gov) * 100 / total:.2f}%">Ellenzék {total - gov}</span>'
               f'<i style="left:50%"></i></div>')
    jel = "".join(f'<span><i class="el-sw" style="background:{c}"></i>{_esc(l)} <b>{n}</b>'
                  + ('<small class="el-gov">kormány</small>' if g else "") + '</span>'
                  for c, n, l, g in sorted(groups, key=lambda g: -g[1]) if n)
    return (f'<figure class="el-parl"><figcaption><b>{_esc(cim)}</b>' + (f' · {alcim}' if alcim else "")
            + f'</figcaption>{_hemicycle_svg(groups, cim)}{sav}<div class="el-legend">{jel}</div></figure>')


KAMARA_NEV = {"ENG": "Alsóház", "GER": "Birodalmi Gyűlés", "FRA": "Képviselőház", "ITA": "Képviselőház",
              "HUN": "Nemzetgyűlés", "AUS": "Nemzeti Tanács", "CZE": "Képviselőház", "POL": "Szejm", "ROM": "Képviselőház",
              "YUG": "Alkotmányozó Nemzetgyűlés", "BUL": "Nemzetgyűlés", "SWE": "Második Kamara", "NOR": "Storting",
              "DEN": "Folketing", "HOL": "Második Kamara", "BEL": "Képviselőház", "SWI": "Nemzeti Tanács",
              "FIN": "Eduskunta", "EST": "Riigikogu", "LAT": "Alkotmányozó Gyűlés", "LIT": "Alkotmányozó Szejm",
              "JAP": "Képviselőház", "CAN": "Alsóház", "AST": "Képviselőház", "NZL": "Képviselőház",
              "SAF": "Képviselőház", "IRE": "Dáil Éireann", "SPR": "Cortes", "POR": "Képviselőház", "GRE": "Parlament",
              "TUR": "Nagy Nemzetgyűlés", "ICE": "Althing"}


def _vezeto_html(a: dict) -> str:
    z = f'<img class="zaszlo" src="/kepek/{_esc(a["zaszlo"])}" alt="">' if a.get("zaszlo") else ""
    p = f'<img class="portre" src="/kepek/{_esc(a["portre"])}" alt="">' if a.get("portre") else ""
    nev = (f'<div><small>{_esc(a.get("cim") or "")}</small><b>{_esc(a.get("nev") or "")}</b></div>'
           if a.get("nev") else "")
    return f'<div class="el-leader">{z}{p}{nev}</div>' if (z or p or nev) else ""


async def _usa_blokk(session, country, parties, is_admin: bool = False, nezet: str = "") -> str:
    """Az USA külön választási része: elnökválasztás tagállamonként (utils/web_usa.py), képviselőház, szenátus."""
    from simulation import usa_valasztas as U
    from utils.web_usa import elnok_blokk
    from database.models import Election
    from simulation.elections import ANNOUNCED
    nevek = {p.short: p.name for p in parties}
    szin = {p.short: U.part_szin(p.short) for p in parties}
    utolso = await session.scalar(select(Election).where(Election.country_id == country.id, Election.status == ANNOUNCED)
                                  .order_by(Election.id.desc()).limit(1))
    utolso_adat = await U.reszletek(session, utolso)
    szenatorok = await U.szenatus_alapallapot(session)
    await U.haz_alapallapot(session, country.id)
    year = await _game_year_now(session)
    elnok_html = await elnok_blokk(session, country, parties, year, is_admin, nezet)

    haz_sor = sorted([p for p in parties if (p.seats or 0) > 0], key=lambda p: 0 if p.short == "DEM" else (2 if p.short == "REP" else 1))
    elnok_part = next((p.short for p in parties if p.in_government), "")
    haz = _parlament_blokk([(szin[p.short], p.seats, p.name, p.short == elnok_part) for p in haz_sor],
                           "Képviselőház", f"{U.HAZ} hely, kétévente") if haz_sor else \
        '<p class="muted">A képviselőház összetétele az első játékbeli választás után jelenik meg.</p>'
    szen = {}
    for s in szenatorok:
        szen[s.part] = szen.get(s.part, 0) + 1
    szen_blokk = _parlament_blokk([(szin.get(k, "#888"), szen[k], nevek.get(k, k), k == elnok_part)
                                   for k in sorted(szen, key=lambda k: 0 if k == "DEM" else 2)],
                                  "Szenátus", f"{U.SZENATUS} hely, kétévente a harmada")
    kov_osztaly = U.szenatusi_osztaly(year if year % 2 == 0 else year + 1)
    valt = ""
    if utolso_adat and utolso_adat.get("szenatus_valasztas", {}).get("helyek"):
        atb = [h for h in utolso_adat["szenatus_valasztas"]["helyek"] if h["regi"] != h["uj"]]
        valt = ('<p class="muted" style="font-size:.84rem">Legutóbb (' + str(utolso_adat["ev"]) + '): '
                + (", ".join(f'{_esc(U.ALLAMOK[h["allam"]][0])} → {_esc(nevek.get(h["uj"], h["uj"]))}' for h in atb)
                   if atb else "egyik szenátusi hely sem cserélt gazdát") + '.</p>')
    return (f'{elnok_html}<div class="card"><h3 style="margin-top:0">Kongresszus <span class="count">következő választás: '
            f'{year if year % 2 == 0 else year + 1}, a szenátusban a {kov_osztaly}. osztály</span></h3>'
            f'<div class="el-tri"><div>{haz}</div><div>{szen_blokk}{valt}</div></div></div>')


async def _game_year_now(session) -> int:
    from simulation.elections import game_year
    return await game_year(session)


async def _valasztasi_tenyezok(session, country, system, parties, year: int) -> str:
    """Mi mozgatja most a választókat, és mennyit változnának a pártok, ha zárulna a kör."""
    from simulation.valasztasi_tenyezok import BELSO, KULSO, _pont, helyzet, leiras
    elo = [p for p in parties if not p.is_banned]
    gs = await session.scalar(select(GameState).limit(1))
    most = bool(system.next_election_year and system.next_election_year <= year)
    hatasok, valt = await helyzet(session, country, elo, gs.current_round if gs else 0, most)
    oszlopok = ""
    for oldal, cim in ((BELSO, "Belső tényezők"), (KULSO, "Külső tényezők")):
        sorok = [x for x in (leiras(h, elo) for h in hatasok if h.oldal == oldal) if x]
        oszlopok += (f'<div><h4 style="margin:0 0 6px">{cim}</h4><ul style="margin:0;padding-left:18px;line-height:1.6">'
                     + ("".join(f"<li>{_esc(x)}</li>" for x in sorok) or "<li>nincs</li>") + "</ul></div>")
    varhato = ", ".join(f"{_esc(p.short or p.name)} {_pont(valt[p.id])}" for p in sorted(elo, key=lambda p: -valt[p.id]))
    return (f'<h3 style="margin:22px 0 10px">Mi mozgatja a választókat</h3><div class="el-grid">{oszlopok}</div>'
            f'<p class="muted" style="font-size:.86rem">Ha most zárulna a kör, ennyit változnának (százalékpont): {varhato}.</p>')


async def handle_elections(request: web.Request) -> web.Response:
    import json as _json
    from database.models import Election, ElectoralSystem, PoliticalParty
    from simulation.elections import ANNOUNCED, PENDING, egypart, elections_possible, game_year, ideology_color, ideology_name

    is_admin = _is_authenticated(request)
    tag = (request.query.get("orszag") or "").upper()
    async with get_session() as session:
        countries = (await session.scalars(select(Country))).all()
        systems = {s.country_id: s for s in (await session.scalars(select(ElectoralSystem))).all()}
        year = await game_year(session)
        by_id = {c.id: c for c in countries}
        electoral = sorted([c for c in countries if elections_possible(c, systems.get(c.id))], key=lambda c: _hu_key(c.name or c.tag))
        others = sorted([c for c in countries if c not in electoral], key=lambda c: _hu_key(c.name or c.tag))
        country = next((c for c in countries if c.tag == tag), None) or next((c for c in electoral if c.tag == "HUN"), None) \
            or (electoral[0] if electoral else (countries[0] if countries else None))
        if country is None:
            return web.Response(text=_render_page("Választások", '<section class="panel"><h2>Választások</h2>'
                                '<p>Még nincsenek országok az adatbázisban.</p></section>', is_admin),
                                content_type="text/html")
        system = systems.get(country.id)
        parties = (await session.scalars(select(PoliticalParty).where(PoliticalParty.country_id == country.id)
                                          .order_by(PoliticalParty.support.desc()))).all()
        last = await session.scalar(select(Election).where(Election.country_id == country.id, Election.status == ANNOUNCED)
                                    .order_by(Election.id.desc()).limit(1))
        pending = (await session.scalars(select(Election).where(Election.status == PENDING))).all()
        from cogs.internal_affairs import PoliticalProfile
        prof = await session.scalar(select(PoliticalProfile).where(PoliticalProfile.country_id == country.id))
        from utils.arculat import arculat
        arc = await arculat(session, country)
        usa_html = await _usa_blokk(session, country, parties, is_admin, request.query.get("terkep", "")) if country.tag == "USA" else ""
        tenyezo_html = await _valasztasi_tenyezok(session, country, system, parties, year) if elections_possible(country, system) else ""

    opts = ('<optgroup label="Választásos országok">' + "".join(
        f'<option value="{_esc(c.tag)}"{" selected" if c.id == country.id else ""}>{_esc(c.name)}</option>' for c in electoral)
        + '</optgroup><optgroup label="Választás nélkül">' + "".join(
        f'<option value="{_esc(c.tag)}"{" selected" if c.id == country.id else ""}>{_esc(c.name)}</option>' for c in others)
        + '</optgroup>')

    has = elections_possible(country, system)
    def tény(cimke, ertek):
        return f'<div><dt>{cimke}</dt><dd>{ertek}</dd></div>'
    meta = []
    if has:
        nxt = system.next_election_year
        meta.append(tény("Következő választás", (str(nxt) if nxt else "jóváhagyásra vár")
                         + (" <small>előrehozott</small>" if system.early_kind else "")))
        meta.append(tény("Mandátum", str(system.seats_total)))
        meta.append(tény("Rendszer", f"{_esc(system.system)}, {system.cycle_years} évente"))
        if system.suffrage:
            meta.append(tény("Választójog", _esc(system.suffrage)))
    else:
        meta.append(tény("Kormányzó erő", _esc(prof.ruling_party if prof else "–")))

    def pos(i):
        from simulation.politika_1921 import IDEOLOGIES
        return IDEOLOGIES.get(i, ("", 0.0, ""))[1]

    main = ""
    if has:
        live = [p for p in parties if not p.is_banned]
        bar = "".join(f'<span title="{_esc(p.name)}: {p.support:.1f}%" style="width:{p.support:.2f}%;background:{ideology_color(p.ideology)}"></span>'
                      for p in sorted(live, key=lambda p: pos(p.ideology)))
        trs = "".join(
            f'<tr class="{"el-banned" if p.is_banned else ""}"><td><span class="el-sw" style="background:{ideology_color(p.ideology)}"></span>'
            f'<strong>{_esc(p.name)}</strong> <small class="muted">{_esc(p.short)}</small>'
            + ('<span class="el-gov">kormány</span>' if p.in_government else "") + '</td>'
            f'<td>{_esc(ideology_name(p.ideology))}</td>'
            f'<td class="num">{"betiltva" if p.is_banned else f"{p.support:.1f}%".replace(".", ",")}</td>'
            f'<td class="num">{p.seats or "–"}</td></tr>' for p in parties)
        if last:
            rows = _json.loads(last.results_json or "[]")
            gov = set(_json.loads(last.government_json or "[]"))
            groups = [(ideology_color(r["ideology"]), r["seats"], r["name"] or r["short"], r["party_id"] in gov)
                      for r in sorted(rows, key=lambda r: pos(r["ideology"])) if r["seats"]]
            hemi = _parlament_blokk(groups, KAMARA_NEV.get(country.tag, "Parlament"),
                                    f'a {last.year}-es választás után, részvétel {last.turnout * 100:.0f}%')
        else:
            seats_now = [(ideology_color(p.ideology), p.seats, p.name, p.in_government)
                         for p in sorted(live, key=lambda p: pos(p.ideology)) if p.seats]
            hemi = (_parlament_blokk(seats_now, KAMARA_NEV.get(country.tag, "Parlament"), "a játék kezdetén")
                    if seats_now else '<p class="muted">A játék kezdete óta még nem volt választás; a parlament összetétele '
                    'az első választás után jelenik meg itt.</p>')
        main = (f'<div class="el-grid"><div>{hemi}</div><div>'
                f'<h4 style="margin:0">Mostani támogatottság</h4><div class="el-bar">{bar}</div>'
                f'<table class="el-table"><thead><tr><th>Párt</th><th>Irányzat</th><th class="num">Támogatottság</th>'
                f'<th class="num">Mandátum</th></tr></thead><tbody>{trs}</tbody></table></div></div>')
    elif egypart(country, system, parties):
        ap = egypart(country, system, parties)
        meta.append(tény("Rendszer", "egypártrendszer"))
        if ap.seats:
            main = _parlament_blokk([(ideology_color(ap.ideology), ap.seats, ap.name, True)],
                                    "Tanács" if ap.ideology == "komm" else "Parlament", "egypártrendszer")
        main += (f'<p><strong>{_esc(ap.name)}</strong> <small class="muted">{_esc(ap.short)}</small>'
                 f'<span class="el-gov">állampárt</span></p>')
        tiltott = ", ".join(_esc(p.name) for p in parties if p.is_banned)
        if tiltott:
            main += f'<p class="muted">Betiltott pártok: {tiltott}.</p>'
    else:
        main = '<p class="muted">Ebben az országban nincs versengő választás. Ha államformát vált demokráciára, a következő évben választást tart.</p>'

    pend_html = ""
    if is_admin and pending:
        items = []
        for el in pending:
            c = by_id.get(el.country_id)
            rows = _json.loads(el.results_json or "[]")
            top = ", ".join(f"{_esc(r['short'])} {r['share']:.1f}%" for r in rows[:5])
            items.append(f'<div style="margin-top:8px"><strong>{_esc(c.name)}</strong> {el.year}: {top}'
                         f'<form method="post" action="/valasztasok/jovahagy"><input type="hidden" name="tag" value="{_esc(c.tag)}">'
                         f'<input type="text" name="eredmeny" placeholder="Átírás, pl. {_esc(rows[0]["short"]) if rows else "PÁRT"}:45" aria-label="Eredmény átírása">'
                         f'<button class="btn btn-sm" type="submit">Kihirdetés</button></form></div>')
        pend_html = ('<div class="el-pending"><strong>Jóváhagyásra váró választások.</strong> Ha a következő körzárásig nem '
                     'hirdeted ki, a bot a kiszámolt eredménnyel kihirdeti.' + "".join(items) + '</div>')

    upcoming = sorted([(systems[c.id].next_election_year, c) for c in electoral if systems[c.id].next_election_year],
                      key=lambda x: (x[0], _hu_key(x[1].name)))
    evek: dict = {}
    for y, c in upcoming:
        if y <= year + 2:
            evek.setdefault(y, []).append(c)
    up_html = "".join(
        f'<div class="el-ev"><div class="el-evszam">{y}</div><div class="el-evlista">'
        + "".join(f'<a href="/valasztasok?orszag={_esc(c.tag)}"{" aria-current=page" if c.id == country.id else ""}>{_esc(c.name)}</a>'
                  for c in cs)
        + '</div></div>' for y, cs in sorted(evek.items()))

    if usa_html:
        main = main.replace('<div class="el-grid"><div>', '<div class="el-grid" style="grid-template-columns:1fr"><div style="display:none">', 1)
    zaszlo = f'<img class="el-zaszlo" src="/kepek/{_esc(arc["zaszlo"])}" alt="">' if arc.get("zaszlo") else ""
    vez = ""
    if arc.get("nev"):
        portre = f'<img src="/kepek/{_esc(arc["portre"])}" alt="">' if arc.get("portre") else ""
        vez = f'<div class="el-vezeto">{portre}<div><small>{_esc(arc.get("cim") or "")}</small><b>{_esc(arc["nev"])}</b></div></div>'
    body = (ELECTIONS_CSS + pend_html + '<div class="card"><div class="el-head">'
            f'<div class="el-cim">{zaszlo}<div><div class="el-felirat">Választások</div>'
            f'<h2>{_esc(country.name)}</h2><div class="el-allamforma">{_esc(system.regime if system else "")}</div></div></div>'
            f'{vez}'
            '<form method="get" action="/valasztasok" class="el-valaszto"><label for="orszag">Másik ország</label>'
            f'<select id="orszag" name="orszag" onchange="this.form.submit()">{opts}</select></form></div>'
            f'<dl class="el-meta">{"".join(meta)}</dl>{main}{tenyezo_html}</div>{usa_html}'
            f'<div class="card"><h3 style="margin-top:0">Közelgő választások <span class="count">{year}–{year + 2}</span></h3>'
            f'<div class="el-list">{up_html or "<span class=muted>Nincs kiírt választás.</span>"}</div>'
            '<p class="muted" style="font-size:.86rem;margin-bottom:0">A választás a kör végén zajlik. Discordon: '
            '<code>/valasztas info</code>, <code>/valasztas kampany</code>, <code>/valasztas elorehozott</code>, '
            '<code>/valasztas part_alapitas</code>.</p></div>')
    return _render_page("Választások", body, is_admin=is_admin)


async def handle_election_approve(request: web.Request) -> web.Response:
    from database.models import Election
    from simulation.elections import PENDING, announce
    data = await request.post()
    tag = str(data.get("tag", "")).upper()
    override = str(data.get("eredmeny", "")).strip() or None
    async with get_session() as session:
        c = await session.scalar(select(Country).where(Country.tag == tag))
        el = c and await session.scalar(select(Election).where(Election.country_id == c.id, Election.status == PENDING))
        if el:
            try:
                await announce(session, el, "web (játékvezető)", override)
                await session.commit()
            except ValueError as exc:
                return _render_page("Választások", f'<div class="card"><p>Hiba: {_esc(str(exc))}</p>'
                                    f'<a class="btn" href="/valasztasok?orszag={_esc(tag)}">Vissza</a></div>', is_admin=True)
    raise web.HTTPFound(f"/valasztasok?orszag={tag}")


async def handle_usa_szerkeszt(request: web.Request) -> web.Response:
    """Játékvezetői űrlapok az amerikai elnökválasztáshoz (a köztes réteg csak GM-et enged ide)."""
    from utils.web_usa import szerkeszt
    data = await request.post()
    try:
        async with _ADMIN_WRITE_LOCK:
            async with get_session() as session:
                await szerkeszt(session, data)
    except ValueError as exc:
        return _render_page("Választások", f'<div class="card"><p>Hiba: {_esc(str(exc))}</p>'
                            '<a class="btn" href="/valasztasok?orszag=USA">Vissza</a></div>', is_admin=True)
    raise web.HTTPFound("/valasztasok?orszag=USA#elnok")


_BELEPES_HIBAK = {
    "nincs_beallitva": "A Discordos belépés még nincs beállítva a szerveren (DISCORD_CLIENT_SECRET hiányzik). Szólj a játékvezetőnek.",
    "megszakadt": "A belépés megszakadt vagy lejárt. Próbáld újra.",
    "discord": "A Discord nem fogadta el a belépést. Próbáld újra pár perc múlva.",
}


def _belepes_kartya(cim: str, szoveg: str, hiba: str = "") -> str:
    hiba_html = f'<div class="flash" style="border-left-color:#a33;background:#f3dede;color:#5a1f1f">{_esc(hiba)}</div>' if hiba else ""
    dc = ('<svg class="ic" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" '
          'stroke-linecap="round" stroke-linejoin="round"><path d="M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4"/>'
          '<path d="M10 17l5-5-5-5"/><path d="M15 12H3"/></svg>')
    gomb = (f'<a class="btn belepes-gomb" href="/auth/discord">{dc}Belépés Discorddal</a>'
            if not _jatekos_ctx() else "")
    return f"""
    <div class="belepes">
      <div class="belepes-felirat">Last Time</div>
      {hiba_html}
      <h2>{_esc(cim)}</h2>
      <p>{_esc(szoveg)}</p>
      {gomb}
      <p class="belepes-apro">A belépéshez csak a Discord-azonosítódat kérjük el, az üzeneteidet és a szervereidet nem.</p>
      <p class="belepes-apro"><a href="/">Vissza a térképre</a> · <a href="/valasztasok">Választások</a></p>
    </div>"""


def _jatekos_ctx() -> Optional[dict]:
    return (wj.AKTUALIS.get() or {}).get("jatekos")


async def handle_orszagom(request: web.Request) -> web.Response:
    """A belépett játékos saját országának teljes adatlapja."""
    from utils.formatters import format_currency
    from utils.cimkek import GOV_LABELS_HU, ECON_LABELS_HU
    jatekos = _jatekos(request)
    is_admin = _is_authenticated(request)
    hiba = _BELEPES_HIBAK.get(request.query.get("hiba", ""), "")
    if hiba and request.query.get("kod"):
        kod = request.query["kod"]
        magyarazat = {
            "invalid_client": "rossz DISCORD_CLIENT_SECRET vagy DISCORD_CLIENT_ID a szerver .env fájljában",
            "invalid_grant": "a visszairányítási cím nem egyezik a Developer Portalon beállítottal, vagy lejárt a kód",
            "access_denied": "a belépést a Discord oldalán megszakítottad",
            "nincs_suti": "a böngésző nem tartotta meg a sütit; próbáld újra ugyanabban az ablakban",
            "halozat": "a szerver nem érte el a Discordot",
        }.get(kod, "")
        hiba += f" (hibakód: {kod}" + (f": {magyarazat}" if magyarazat else "") + ")"
    if not jatekos and not (is_admin and request.query.get("orszag")):
        return _render_page("Belépés", _belepes_kartya(
            "Belépés Discorddal",
            "Lépj be a Discord-fiókoddal, és látod az országod adatlapját és techfáját. Ehhez a játékvezetőnek már "
            "hozzád kell rendelnie egy országot.",
            hiba), is_admin=is_admin)
    # a játékos a saját országa adatlapját látja; másik országot (?orszag=) csak a játékvezető nyithat meg

    async with get_session() as session:
        kert = (request.query.get("orszag") or "").upper()
        country = None
        if is_admin and kert:
            country = await session.scalar(select(Country).where(Country.tag == kert))
        if country is None and jatekos:
            for c in (await session.scalars(select(Country).where(Country.discord_user_id.isnot(None)))).all():
                if str(c.discord_user_id) == str(jatekos["id"]):
                    country = c
                    break
        if country is None:
            szoveg = (f"Szia, {jatekos['nev']}! " if jatekos else "") + \
                "A Discord-fiókodhoz még nincs ország rendelve. A játékvezető a /rp-gm assign paranccsal adhat országot."
            if is_admin:
                szoveg += " Játékvezetőként bármelyik országot megnézheted: /orszagom?orszag=HUN"
            return _render_page("Országom", _belepes_kartya("Még nincs országod", szoveg), is_admin=is_admin)

        gs = await session.scalar(select(GameState).limit(1))
        cur_round = gs.current_round if gs else 0
        ev = int((gs.start_year if gs else 1921) + cur_round * (gs.game_years_per_round if gs else 1))
        regiok = await session.scalar(select(func.count(State.id)).where(State.country_id == country.id)) or 0
        pp, part = 50.0, ""
        if await _table_exists(session, "political_profiles"):
            r = (await session.execute(text("SELECT political_power, ruling_party FROM political_profiles WHERE country_id=:c"),
                                       {"c": country.id})).first()
            if r:
                pp, part = float(r[0] or 0), r[1] or ""
            if part and await _table_exists(session, "political_parties"):
                teljes = await session.scalar(text("SELECT name FROM political_parties WHERE country_id=:c AND short=:s LIMIT 1"),
                                              {"c": country.id, "s": part})
                part = teljes or part
        egysegek = []
        if await _table_exists(session, "military_units"):
            egysegek = (await session.execute(text(
                "SELECT unit_code, active_count, reserve_count, training_count FROM military_units "
                "WHERE country_id=:c AND (active_count>0 OR reserve_count>0 OR training_count>0) ORDER BY active_count DESC"),
                {"c": country.id})).all()
        hcs_sorok = []
        if await _table_exists(session, "hadseregcsoportok"):
            hcs_sorok = (await session.execute(text(
                "SELECT h.id, h.nev, w.name, w.status, e.kulcs, e.darab FROM hadseregcsoportok h "
                "LEFT JOIN wars w ON w.id = h.war_id "
                "LEFT JOIN hadseregcsoport_egysegek e ON e.csoport_id = h.id AND e.darab > 0 "
                "WHERE h.country_id=:c ORDER BY h.id"), {"c": country.id})).all()
            if hcs_sorok and await _table_exists(session, "military_variants"):
                valtozat_nev = {f"v:{k}": n for k, n in (await session.execute(text(
                    "SELECT variant_code, custom_name FROM military_variants WHERE country_id=:c"), {"c": country.id})).all()}
            else:
                valtozat_nev = {}
        modositok = (await session.scalars(select(Modifier).where(
            Modifier.country_id == country.id, Modifier.is_active == True).order_by(desc(Modifier.id)))).all()
        ugyek = (await session.scalars(select(InternalAffair).where(
            InternalAffair.country_id == country.id).order_by(desc(InternalAffair.id)).limit(10))).all()
        mind = {c.id: c for c in (await session.scalars(select(Country))).all()}
        szerzodesek = (await session.scalars(select(Treaty).where(
            Treaty.is_active == True, (Treaty.country_a_id == country.id) | (Treaty.country_b_id == country.id)))).all()
        haboruk = []
        if await _table_exists(session, "wars"):
            haboruk = (await session.execute(text(
                "SELECT name, attacker_id, defender_id, attacker_war_score, defender_war_score FROM wars "
                "WHERE status='active' AND (attacker_id=:c OR defender_id=:c)"), {"c": country.id})).all()
        naplo = (await session.scalars(select(RoundLog).where(RoundLog.country_id == country.id)
                                       .order_by(desc(RoundLog.id)).limit(10))).all()
        from utils.arculat import arculat
        arc = await arculat(session, country)

        # gazdaság: szektorok termelése és a nyersanyagok körönként
        szektorok = (await session.scalars(select(Sector).where(Sector.country_id == country.id))).all()
        nyers, arak, ciklus, hadi_hasznal = {}, {}, "", {}
        ny_helyzet, ny_szoveg, piac_sorok = {}, "", []
        try:
            from cogs.trade import get_full_resource_breakdown, becsult_arak, RESOURCE_META
            nyers = await get_full_resource_breakdown(session, country.id)
            arak, ciklus = await becsult_arak(session)
            from simulation import piac, szukseglet
            ny_helyzet = await szukseglet.helyzet(session, country, nyers)
            ny_szoveg = szukseglet.osszegzes(ny_helyzet)
            piac_sorok = [(a, mind[a.country_id]) for a in await piac.nyitottak(session, cur_round)
                          if a.country_id in mind]
        except Exception as exc:
            logger.warning("Nyersanyag-bontás nem sikerült (%s): %s", country.tag, exc)
            RESOURCE_META = {}
        try:
            import simulation.hadiipar as hi
            hall = await session.get(hi.HadiiparAllapot, country.id)
            if hall is not None:  # csak megnézzük, nem hozunk létre hadiipart a lap megnyitásával
                hadi_hasznal = (await hi.terv(session, country, hall))["hasznalt"]
        except Exception as exc:
            logger.warning("Hadiipari terv nem sikerült (%s): %s", country.tag, exc)

    sym = country.currency_symbol or "$"
    gr = (country.gdp_growth_rate or 0.0) * 100

    def stat(cim, ertek, al=""):
        return (f'<div><div class="stat-label">{_esc(cim)}</div><div class="stat-val">{ertek}</div>'
                + (f'<div class="stat-sub">{al}</div>' if al else "") + "</div>")

    statok = "".join([
        stat("Kincstár", _esc(format_currency(country.treasury or 0, sym)), "Adósság: " + _esc(format_currency(country.national_debt or 0, sym))),
        stat("GDP", _esc(format_currency(country.gdp or 0, sym)), f'<span class="{"pos" if gr >= 0 else "neg"}">{gr:+.1f}% növekedés</span>'),
        stat("Adókulcs", f"{(country.tax_rate or 0) * 100:.0f}%"),
        stat("Stabilitás", f"{(country.stability or 0) * 100:.0f}%", f"Korrupció: {(country.corruption or 0) * 100:.0f}%"),
        stat("Politikai erő", f"{pp:.0f} PP", _esc(part)),
        stat("Lakosság", _fmt_pop(country.total_population), f"{regiok} régió"),
        stat("Technológia", f"{country.technology_level or 0:.1f}", f"Infrastruktúra: {country.infrastructure_level or 0:.1f}"),
        stat("Hírszerzés", f"{country.intel_level or 0}. szint", f"Elhárítás: {country.counter_intel_level or 0}. szint"),
    ])

    try:
        from cogs.military import UNIT_CATALOG
    except Exception:
        UNIT_CATALOG = {}
    haderő_sorok = "".join(
        f'<tr><td>{_esc(UNIT_CATALOG.get(u[0], {}).get("name", u[0]))}</td><td class="num">{u[1] or 0}</td>'
        f'<td class="num">{u[2] or 0}</td><td class="num">{u[3] or 0}</td></tr>' for u in egysegek)
    haderő = (f'<table><thead><tr><th>Alakulat</th><th class="num">Aktív</th><th class="num">Tartalék</th>'
              f'<th class="num">Kiképzés alatt</th></tr></thead><tbody>{haderő_sorok}</tbody></table>'
              if egysegek else '<div class="log-item">Nincs hadra fogható alakulat.</div>')

    csoportok_html = ""
    if hcs_sorok:
        csop: dict = {}
        for hid, hnev, wnev, wstat, kulcs, db in hcs_sorok:
            g = csop.setdefault(hid, {"nev": hnev, "front": wnev if wstat == "active" else None, "tart": []})
            if kulcs:
                nev = (valtozat_nev.get(kulcs, kulcs) if kulcs.startswith("v:")
                       else UNIT_CATALOG.get(kulcs[2:], {}).get("name", kulcs[2:]))
                g["tart"].append(f"{db}× {_esc(nev)}")
        csoportok_html = (
            '<h4 style="margin:14px 0 6px">Hadseregcsoportok</h4><table><thead><tr><th>Csoport</th><th>Hol áll</th>'
            '<th>Összetétel</th></tr></thead><tbody>' + "".join(
                f'<tr><td><strong>{_esc(g["nev"])}</strong></td>'
                f'<td>{("Front: " + _esc(g["front"])) if g["front"] else "Otthon"}</td>'
                f'<td>{"<br>".join(g["tart"]) or "<span class=muted>üres</span>"}</td></tr>' for g in csop.values())
            + '</tbody></table>')

    mod_html = "".join(
        f'<div class="log-item"><strong>{_esc(m.name)}</strong> <span class="muted">({m.value * 100:+.1f}%'
        + (f", lejár: {m.expires_round}. kör" if m.expires_round else "") + ")</span></div>"
        for m in modositok) or '<div class="log-item">Nincs érvényes módosító.</div>'

    STATUSZ = {"pending": "Elbírálásra vár", "approved": "Jóváhagyva", "partial": "Részben jóváhagyva", "rejected": "Elutasítva"}
    ugy_html = "".join(
        f'<div class="log-item"><span class="badge">{STATUSZ.get(u.status, u.status)}</span> <strong>{_esc(u.title)}</strong>'
        f' <span class="muted">({u.round_number}. kör)</span>'
        + (f'<br><small class="muted">Játékvezető: {_esc(u.gm_notes)}</small>' if u.gm_notes else "") + "</div>"
        for u in ugyek) or '<div class="log-item">Még nem nyújtottál be belügyet.</div>'

    try:
        from cogs.diplomacy import TREATY_CONFIG
    except Exception:
        TREATY_CONFIG = {}

    def masik(t):
        cid = t.country_b_id if t.country_a_id == country.id else t.country_a_id
        return mind[cid].name if cid in mind else "?"

    kulpol = "".join(
        f'<div class="log-item"><span class="badge badge-war">Háború</span> <strong>{_esc(h[0])}</strong>: '
        f'{_esc(mind[h[1]].name if h[1] in mind else "?")} {float(h[3] or 0):.0f} – {float(h[4] or 0):.0f} {_esc(mind[h[2]].name if h[2] in mind else "?")}</div>'
        for h in haboruk)
    kulpol += "".join(
        f'<div class="log-item"><span class="badge">{_esc(TREATY_CONFIG.get(t.treaty_type, {}).get("label", t.treaty_type).split(" (")[0])}</span> '
        f'{_esc(masik(t))}' + (f' <span class="muted">(lejár: {t.expires_round}. kör)</span>' if t.expires_round else "") + "</div>"
        for t in szerzodesek)
    kulpol = kulpol or '<div class="log-item">Nincs háború és érvényes szerződés.</div>'
    naplo_html = "".join(f'<div class="log-item"><strong>{lg.round_number}. kör:</strong> {_esc(lg.description)}</div>'
                         for lg in naplo) or '<div class="log-item">Még nincs bejegyzés.</div>'

    from cogs.economy_actions import SECTOR_LABELS_HU
    gdp_v = max(1.0, float(country.gdp or 0))
    szek_osszeg = sum(float(x.output or 0) for x in szektorok)
    szek_sorok = "".join(
        f'<tr><td>{_esc(SECTOR_LABELS_HU.get(x.name, x.name))}</td>'
        f'<td class="num">{_esc(format_currency(x.output or 0, sym))}</td>'
        f'<td class="num">{(x.output or 0) / gdp_v * 100:.0f}%</td>'
        f'<td class="num">{(x.efficiency or 0.5) * 100:.0f}%</td>'
        f'<td class="num">{(x.employment or 0) * 100:.0f}%</td></tr>'
        for x in sorted(szektorok, key=lambda x: -(x.output or 0)))
    szektor_html = (
        '<table><thead><tr><th>Szektor</th><th class="num">Termelés / év</th><th class="num">A GDP-ből</th>'
        '<th class="num">Hatékonyság</th><th class="num">Foglalkoztatás</th></tr></thead>'
        f'<tbody>{szek_sorok}</tbody><tfoot><tr><td><strong>Összesen</strong></td>'
        f'<td class="num"><strong>{_esc(format_currency(szek_osszeg, sym))}</strong></td>'
        f'<td class="num">{szek_osszeg / gdp_v * 100:.0f}%</td><td></td><td></td></tr></tfoot></table>'
        + ('<p class="muted" style="font-size:.82rem;margin:6px 0 0">Az összeg most több a GDP-nél: a kör közbeni '
           'szektorberuházások kör végén épülnek be, körönként legfeljebb a GDP 10%-áig.</p>'
           if szek_osszeg > gdp_v * 1.005 else '')
    ) if szektorok else '<div class="log-item">Nincs szektoradat.</div>'

    ny_sorok, ny_ertek = "", 0.0
    for r, meta in RESOURCE_META.items():
        b = nyers.get(r)
        if not b:
            continue
        kiterm = b["raw"] + b["dev_bonus"]
        megsz = b.get("megszallas") or 0
        szerz = b["import_qty"] - b["export_qty"]
        ertek = b["total"] * arak.get(r, meta.get("base_price", 0))
        ny_ertek += ertek
        hasznal = hadi_hasznal.get(r)
        x = ny_helyzet.get(r)
        kell = "–" if not x else f'{x["kell"]}' + (
            f' <small class="muted">({x["ipar"]} ipar, {x["hadsereg"]} hadsereg)</small>' if x["hadsereg"] else "")
        allas = "–" if not x else (f'<span class="neg">hiányzik {x["hiany"]}</span>' if x["hianyos"]
                                   else f'<span class="pos">{x["felesleg"]} eladható</span>' if x["felesleg"] else "elég")
        ny_sorok += (
            f'<tr><td>{_esc(meta["short"])}</td>'
            f'<td class="num">{kiterm:.0f}' + (f' <small class="muted">({int(b["level"])}. szintű bánya)</small>' if b["level"] else "")
            + (f' <small class="muted">({megsz:+.0f} megszállás)</small>' if megsz else "")
            + (f' <small class="muted">(+{b["synthetic"]:.0f} szintetikus)</small>' if b["synthetic"] else "") + '</td>'
            f'<td class="num">{f"{szerz:+.0f}" if szerz else "–"}</td>'
            f'<td class="num"><strong>{b["total"]:.0f}</strong></td>'
            f'<td class="num">{kell}</td><td class="num">{allas}</td>'
            f'<td class="num">{f"{hasznal:.0f}" if hasznal is not None else "–"}</td>'
            f'<td class="num">{_esc(format_currency(ertek, sym))}</td></tr>')
    nyers_html = (
        (f'<p style="margin:0 0 10px">{_esc(ny_szoveg)}</p>' if ny_szoveg else "") + '<table><thead><tr><th>Nyersanyag</th><th class="num">Kitermelés</th><th class="num">Szerződések</th>'
        '<th class="num">Elérhető</th><th class="num">Kell</th><th class="num">Állás</th>'
        '<th class="num">Fegyvergyártás</th>'
        '<th class="num">Becsült érték</th></tr></thead>'
        f'<tbody>{ny_sorok}</tbody><tfoot><tr><td colspan="7"><strong>Összesen</strong></td>'
        f'<td class="num"><strong>{_esc(format_currency(ny_ertek, sym))}</strong></td></tr></tfoot></table>'
        f'<p class="muted" style="font-size:.82rem;margin:6px 0 0">Minden szám körönkénti (évi) mennyiség. A nyersanyag '
        f'nem fogy el és nem halmozódik: ennyit használhatsz fel egy körben. A becsült érték a mostani '
        f'világgazdasági helyzetben ({_esc(ciklus)}) számolt ár, csak támpont a szállítási szerződésekhez.</p>'
    ) if ny_sorok else '<div class="log-item">Nincs nyersanyagadat.</div>'

    def _hasznos(a):
        x = ny_helyzet.get(a.resource)
        return 0 if not x or a.country_id == country.id else min(
            a.mennyiseg, x["hiany"] if a.irany == "elad" else x["felesleg"])

    def _piac_tabla(irany, cim):
        lista = sorted((p for p in piac_sorok if p[0].irany == irany), key=lambda p: (
            -_hasznos(p[0]), p[0].egysegar if irany == "elad" else -p[0].egysegar, -p[0].mennyiseg))
        if not lista:
            return f'<h4 style="margin:14px 0 6px">{cim}</h4><div class="log-item">Nincs hirdetés.</div>'
        hany: dict = {}
        rovid = []
        for a, o in lista:   # nyersanyagonként a három legjobb, hogy mindegyik beférjen
            hany[a.resource] = hany.get(a.resource, 0) + 1
            if hany[a.resource] <= 3:
                rovid.append((a, o))
        tr = "".join(
            f'<tr><td>{_esc(RESOURCE_META[a.resource]["short"])}{" <small class=pos>neked való</small>" if _hasznos(a) else ""}</td>'
            f'<td>{_esc(o.name)}</td><td class="num">{a.mennyiseg}</td>'
            f'<td class="num">{_esc(format_currency(a.egysegar, "$"))}</td><td class="num">{a.futamido} kör</td></tr>'
            for a, o in rovid)
        tobb = (f'<p class="muted" style="font-size:.82rem;margin:6px 0 0">Még {len(lista) - len(rovid)} hirdetés a Discordon.</p>'
                if len(lista) > len(rovid) else "")
        return (f'<h4 style="margin:14px 0 6px">{cim} ({len(lista)})</h4><div style="overflow-x:auto;"><table><thead><tr>'
                '<th>Nyersanyag</th><th>Ország</th><th class="num">Körönként</th><th class="num">Egységár</th>'
                f'<th class="num">Futamidő</th></tr></thead><tbody>{tr}</tbody></table></div>{tobb}')

    piac_html = (_piac_tabla("elad", "Eladó") + _piac_tabla("keres", "Keresik")
                 + '<p class="muted" style="font-size:.82rem;margin:8px 0 0">Elfogadni és hirdetni Discordon lehet: '
                   '<code>/trade piac</code>, <code>/trade hirdet</code>.</p>')

    udv = f'Belépve: {_esc(jatekos["nev"])}' if jatekos else "Játékvezetői nézet"
    body = f"""
    <div class="card">
      <div class="toolbar">
        <h2 style="margin:0;margin-right:auto;">{_esc(country.name)}</h2>
        {_vezeto_html(arc)}
        <span class="muted">{udv}</span>
        <a class="btn btn-sm" href="/kutatas?orszag={_esc(country.tag)}">Kutatások</a>
        <a class="btn btn-sm" href="/valasztasok?orszag={_esc(country.tag)}">Választások</a>
      </div>
      <p class="muted" style="margin-top:0">{_esc(GOV_LABELS_HU.get(country.government_type, country.government_type))},
        {_esc(ECON_LABELS_HU.get(country.economic_system, country.economic_system)).lower()} · {ev}, {cur_round}. kör</p>
      <div class="grid">{statok}</div>
    </div>
    <div class="card"><h3>Gazdasági szektorok</h3><div style="overflow-x:auto;">{szektor_html}</div></div>
    <div class="card"><h3>Nyersanyagok körönként</h3><div style="overflow-x:auto;">{nyers_html}</div></div>
    <div class="card"><h3>Nyersanyagpiac</h3>{piac_html}</div>
    <div class="card"><h3>Haderő</h3><div style="overflow-x:auto;">{haderő}{csoportok_html}</div></div>
    <div class="two-col">
      <div class="card"><h3>Külpolitika</h3>{kulpol}</div>
      <div class="card"><h3>Érvényes módosítók</h3>{mod_html}</div>
    </div>
    <div class="two-col">
      <div class="card"><h3>Belügyek</h3>{ugy_html}</div>
      <div class="card"><h3>Az ország naplója</h3>{naplo_html}</div>
    </div>
    <p class="muted" style="font-size:0.82rem">Ezeket a számokat rajtad és a játékvezetőn kívül senki nem látja a weboldalon.
      A vezetőt és a zászlót Discordon a <code>/orszag vezeto</code> és az <code>/orszag zaszlo</code> paranccsal cserélheted.
      <a href="/kepek-forrasa">A képek forrása</a></p>"""
    return _render_page(country.name, ELECTIONS_CSS + body, is_admin=is_admin)


async def handle_kep_forrasok(request: web.Request) -> web.Response:
    """A zászlók és portrék forrása és licence (Wikimedia Commons)."""
    try:
        with open(os.path.join(KEPEK_DIR, "forras.json"), encoding="utf-8") as f:
            forras = json.load(f)
    except (OSError, ValueError):
        forras = {}
    sorok = "".join(
        f'<tr><td><img src="/kepek/{_esc(k)}" alt="" style="height:28px"></td><td>{_esc(k.split("/")[1].split(".")[0])}</td>'
        f'<td>{_esc(v.get("szerzo") or "ismeretlen")}</td><td>{_esc(v.get("licenc"))}</td>'
        f'<td><a href="{_esc(v.get("lap"))}" rel="noopener" target="_blank">Commons</a></td></tr>'
        for k, v in sorted(forras.items()))
    body = (f'<div class="card"><h2 style="margin-top:0">A képek forrása</h2>'
            f'<p class="muted">A zászlók és az 1921-es vezetők portréi a Wikimedia Commonsról valók. A játékosok által '
            f'feltöltött képek nem szerepelnek itt.</p><div style="overflow-x:auto"><table><thead><tr><th></th><th>Ország</th>'
            f'<th>Szerző</th><th>Licenc</th><th></th></tr></thead><tbody>{sorok}</tbody></table></div></div>')
    return _render_page("A képek forrása", body, is_admin=_is_authenticated(request))


def create_web_app(bot: Optional[commands.Bot] = None) -> web.Application:
    app = web.Application(middlewares=[auth_middleware])
    if bot is not None:
        app[BOT_KEY] = bot
    app.router.add_get("/health", handle_health)
    app.router.add_get("/api/state", handle_api_state)
    app.router.add_get("/api/states", handle_api_states)
    app.router.add_get("/api/player/{tag}", handle_player)
    app.router.add_get("/api/player/{tag}/avatar", handle_player_avatar)
    app.router.add_get("/login", handle_login)
    app.router.add_post("/login", handle_login)
    app.router.add_get("/", handle_dashboard)
    if os.path.isdir(MAP_ASSETS_DIR):
        app.router.add_static("/map-assets", MAP_ASSETS_DIR)
    app.router.add_post("/gamestate/update", handle_gamestate_update)
    app.router.add_post("/round/close", handle_round_close)
    app.router.add_post("/state/transfer", handle_state_transfer)
    app.router.add_get("/country/{tag}", handle_country_edit)
    app.router.add_post("/country/{tag}", handle_country_edit)
    app.router.add_post("/country/{tag}/modifier/add", handle_modifier_add)
    app.router.add_post("/country/{tag}/modifier/delete", handle_modifier_delete)
    app.router.add_get("/affairs", handle_affairs_and_logs)
    app.router.add_get("/kutatas", handle_research)
    app.router.add_get("/valasztasok", handle_elections)
    app.router.add_get("/api/valasztas", handle_api_valasztas)
    app.router.add_post("/valasztasok/jovahagy", handle_election_approve)
    app.router.add_post("/valasztasok/usa", handle_usa_szerkeszt)
    if os.path.isdir(TECH_ICONS_DIR):
        app.router.add_static("/tech-icons/", TECH_ICONS_DIR)
    app.router.add_post("/affairs/status", handle_affair_status)
    app.router.add_get("/orszagom", handle_orszagom)
    app.router.add_get("/kepek-forrasa", handle_kep_forrasok)
    if os.path.isdir(KEPEK_DIR):
        app.router.add_static("/kepek/", KEPEK_DIR)
    app.router.add_get("/auth/discord", wj.handle_discord_belepes)
    app.router.add_get("/auth/callback", wj.handle_discord_visszateres)
    app.router.add_get("/logout", handle_logout)
    app.router.add_post("/logout", handle_logout)
    return app


class WebAdminCog(commands.Cog):
    """Runs the unified public dashboard & admin panel inside the bot's asyncio loop."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.runner: Optional[web.AppRunner] = None

    async def cog_load(self) -> None:
        app = create_web_app(self.bot)
        wj.BOT = self.bot
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, WEB_HOST, WEB_PORT)
        try:
            await site.start()
            logger.info(f"Egyseges Web felulet elindult: http://{WEB_HOST}:{WEB_PORT}")
        except OSError as exc:
            logger.error(f"Nem sikerult elinditani a Web szervert a {WEB_PORT} porton: {exc}")

    async def cog_unload(self) -> None:
        if self.runner:
            await self.runner.cleanup()
            self.runner = None


async def setup(bot: commands.Bot):
    await bot.add_cog(WebAdminCog(bot))


if __name__ == "__main__":
    async def _standalone():
        await init_db()
        app = create_web_app()
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, WEB_HOST, WEB_PORT)
        await site.start()
        print(f"Egyseges Web felulet onallo modban fut: http://{WEB_HOST}:{WEB_PORT}")
        await asyncio.Event().wait()

    asyncio.run(_standalone())
"""Az országpanel (térkép jobb oldala) katalógusai, stílusa és kliensoldali kódja.

Az adatok a countries tábla mezőiből jönnek; itt csak a választható értékek
(név, ikon, szín, leírás) és a megjelenítés van. Új államforma, ideológia vagy
vallás felvételéhez elég egy sort hozzáadni a megfelelő szótárhoz.
"""
import html
import json
from typing import Optional

# 24×24-es vonalas ikonok
ICONS = {
    "crown": '<path d="M3 17 4.5 7.5 8.5 11 12 4.5 15.5 11 19.5 7.5 21 17Z" fill="currentColor" fill-opacity=".25"/><path d="M3 20.5h18"/>',
    "crown_law": '<path d="M5 10.5 6 5l3 2.5 3-4 3 4L18 5l1 5.5Z" fill="currentColor" fill-opacity=".25"/><rect x="6" y="13" width="12" height="8.5" rx="1"/><path d="M9 16h6M9 18.6h4"/>',
    "crown_sword": '<path d="M6 9.5 7 5l2.5 2L12 3.5 14.5 7 17 5l1 4.5Z" fill="currentColor" fill-opacity=".25"/><path d="M12 12v10M9 14.5h6"/>',
    "imperial": '<path d="M4 18c0-6 3.5-9 8-9s8 3 8 9Z" fill="currentColor" fill-opacity=".25"/><path d="M12 18V3M10 5.5h4M3.5 21h17"/>',
    "turban": '<path d="M4 14c0-6 3.5-9 8-9s8 3 8 9c-5 3-11 3-16 0Z" fill="currentColor" fill-opacity=".25"/><path d="M5 11c5 1 9-1 12-5M6 16v2c0 2 3 3.500 6 3.500s6-1.500 6-3.500v-2"/>',
    "columns": '<path d="M2.500 9.500 12 4l9.500 5.500Z" fill="currentColor" fill-opacity=".25"/><path d="M5 10v9M9.500 10v9M14.500 10v9M19 10v9M3 21h18"/>',
    "lectern": '<circle cx="12" cy="5" r="2.500"/><path d="M7 12c0-2.500 2-4 5-4s5 1.500 5 4"/><path d="M5 12h14l-2 9H7Z" fill="currentColor" fill-opacity=".25"/>',
    "star": '<path d="m12 2.500 2.900 6.200 6.600.7-5 4.500 1.400 6.600L12 17.200l-5.900 3.300 1.400-6.600-5-4.500 6.600-.7Z" fill="currentColor" fill-opacity=".85"/>',
    "banner": '<path d="M5 22V2.500"/><path d="M5 3.500h14l-3 4 3 4H5" fill="currentColor" fill-opacity=".3"/>',
    "swords": '<path d="M4.500 3.500 16 15M19.500 3.500 8 15M13 18l5-5M11 18l-5-5M16 16l4.500 4.500M8 16l-4.500 4.500"/>',
    "dome": '<path d="M5 21v-7a7 7 0 0 1 14 0v7" fill="currentColor" fill-opacity=".2"/><path d="M3 21h18M12 7V2M10 4h4"/>',
    "anchor": '<circle cx="12" cy="4.500" r="2"/><path d="M12 6.500V21M8 10.500h8M4 14c0 4 3.600 7 8 7s8-3 8-7"/>',
    "ballot": '<rect x="4" y="11" width="16" height="10" rx="1" fill="currentColor" fill-opacity=".2"/><path d="M8 11V4.500h8V11M10 7.500h4M8.500 15h7"/>',
    "torch": '<path d="M8.500 10.500h7l-2 4h-3ZM12 14.500V22"/><path d="M12 9.500c-2.400-1.600-2.400-4 0-7 2.400 3 2.400 5.400 0 7Z" fill="currentColor" fill-opacity=".5"/>',
    "shield": '<path d="M12 2.500 20 5.500v6c0 5-3.500 8.600-8 9.800-4.500-1.200-8-4.800-8-9.800v-6Z" fill="currentColor" fill-opacity=".2"/><path d="M12 7v10M8 11h8"/>',
    "rose": '<circle cx="12" cy="8" r="4.600" fill="currentColor" fill-opacity=".25"/><path d="M12 5.400c-1.600 1-1.600 3.200 0 4.200 1.600-1 1.600-3.200 0-4.200M12 12.600V22M12 17.500c-2-2-4.200-2.200-5.400-1 1.500 1.100 3.400 1.500 5.400 1M12 16c2-2 4.200-2.200 5.400-1-1.500 1.100-3.400 1.500-5.400 1"/>',
    "fasces": '<path d="M9.500 3.500v17M12 3.500v17M14.500 3.500v17M8.500 8h7M8.500 17h7"/><path d="M14.500 4.500c3.500-.5 5.500 1.800 5.500 4.500-2.800.2-4.800-1-5.500-2.600" fill="currentColor" fill-opacity=".35"/>',
    "anarchy": '<circle cx="12" cy="12" r="9"/><path d="M6.500 20 12 3.500 17.500 20M8 14.500h8"/>',
    "coins": '<ellipse cx="9" cy="6.500" rx="6" ry="2.500"/><path d="M3 6.500v4C3 11.900 5.700 13 9 13"/><ellipse cx="15" cy="13.500" rx="6" ry="2.500" fill="currentColor" fill-opacity=".25"/><path d="M9 13.500V18c0 1.400 2.700 2.500 6 2.500s6-1.100 6-2.500v-4.500"/>',
    "scales": '<path d="M12 3v18M7.500 21h9M4 7h16"/><path d="M4 7 1.500 13a2.700 2.700 0 0 0 5 0ZM20 7l-2.500 6a2.700 2.700 0 0 0 5 0Z" fill="currentColor" fill-opacity=".25"/>',
    "factory": '<path d="M2.500 21V11l5 3v-3l5 3v-3l5 3V3.500H21V21Z" fill="currentColor" fill-opacity=".25"/><path d="M6 17.500h2M11 17.500h2"/>',
    "cross": '<path d="M12 2v20M6.500 8h11" stroke-width="2.400"/>',
    "cross_orthodox": '<path d="M12 2v20M9 5h6M6 9.500h12M9 16.500l6 2.600" stroke-width="2"/>',
    "cross_book": '<path d="M12 2v10M8.800 5.200h6.400" stroke-width="2.200"/><path d="M3 14c3-1 6-1 9 1 3-2 6-2 9-1v6c-3-1-6-1-9 1-3-2-6-2-9-1Z" fill="currentColor" fill-opacity=".25"/>',
    "crescent": '<path d="M14.500 3.500a8.500 8.500 0 1 0 0 17 7 7 0 1 1 0-17Z" fill="currentColor" fill-opacity=".35"/><path d="m18 8.200.9 1.900 2.100.3-1.500 1.500.4 2.100-1.900-1-1.900 1 .4-2.100-1.500-1.500 2.100-.3Z" fill="currentColor"/>',
    "hexagram": '<path d="m12 2.500 8.200 14.200H3.800ZM12 21.500 3.800 7.300h16.400Z"/>',
    "wheel": '<circle cx="12" cy="12" r="8.500"/><circle cx="12" cy="12" r="2.200" fill="currentColor"/><path d="M12 3.500v17M3.500 12h17M6 6l12 12M18 6 6 18"/>',
    "lotus": '<path d="M12 5.500c2.200 3.200 2.200 7.400 0 11.500-2.200-4.100-2.200-8.300 0-11.500Z" fill="currentColor" fill-opacity=".35"/><path d="M12 17c-3.300 0-7-2.200-8-6.200 3.200 0 6.200 2.200 8 6.200ZM12 17c3.300 0 7-2.200 8-6.200-3.200 0-6.200 2.200-8 6.200ZM5 20.500h14"/>',
    "torii": '<path d="M2.500 5.500c6 1 13 1 19 0M4.500 10h15M7 6.200v15.300M17 6.200v15.300M12 6.500V10" stroke-width="2"/>',
    "yinyang": '<circle cx="12" cy="12" r="9"/><path d="M12 3a4.500 4.500 0 0 1 0 9 4.500 4.500 0 0 0 0 9 9 9 0 0 0 0-18Z" fill="currentColor" fill-opacity=".5"/>',
    "sun": '<circle cx="12" cy="12" r="4" fill="currentColor" fill-opacity=".3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.900 4.900 7 7M17 17l2.100 2.100M4.900 19.100 7 17M17 7l2.100-2.100"/>',
    "barred": '<circle cx="12" cy="12" r="9"/><path d="m5.600 5.600 12.800 12.800"/>',
    "document": '<rect x="5" y="3" width="14" height="18" rx="1" fill="currentColor" fill-opacity=".15"/><path d="M8.500 8h7M8.500 12h7M8.500 16h4"/>',
    "unknown": '<circle cx="12" cy="12" r="9"/><path d="M9.500 9.500a2.500 2.500 0 1 1 3.500 2.300c-.6.300-1 .9-1 1.600v.6M12 17h.01"/>',
}


def _item(name, icon, color, desc="", **extra):
    return {"name": name, "icon": icon, "color": color, "desc": desc, **extra}


# countries.state_form — csak megjelenítés, a szimulációt nem befolyásolja
STATE_FORMS = {
    "absolute_monarchy": _item("Abszolút monarchia", "crown", "#9a6b1f", "Minden hatalom az uralkodó kezében van.", crown=True),
    "constitutional_monarchy": _item("Alkotmányos monarchia", "crown_law", "#9a6b1f", "Az uralkodó hatalmát alkotmány és parlament korlátozza.", crown=True),
    "regency": _item("Királyság kormányzóval", "crown_sword", "#9a6b1f", "A trón üres vagy az uralkodó akadályoztatva van, kormányzó vezeti az államot.", crown=True),
    "empire": _item("Császárság", "imperial", "#8c5a12", "Császár uralma alatt álló birodalom.", crown=True),
    "islamic_monarchy": _item("Szultánság vagy emírség", "turban", "#2f6b3c", "Iszlám uralkodó vezette monarchia.", crown=True),
    "parliamentary_republic": _item("Parlamentáris köztársaság", "columns", "#3d5f86", "A kormány a választott parlamentnek felelős."),
    "presidential_republic": _item("Elnöki köztársaság", "lectern", "#3d5f86", "Az elnök egyszerre államfő és a végrehajtó hatalom feje."),
    "soviet_republic": _item("Tanácsköztársaság", "star", "#a32820", "Tanácsokra épülő, a kommunista párt vezette állam."),
    "one_party_state": _item("Egypárti állam", "banner", "#6b4a2b", "Egyetlen párt birtokolja a politikai hatalmat."),
    "military_rule": _item("Katonai uralom", "swords", "#59623a", "A hadsereg vagy egy hadúr gyakorolja a hatalmat."),
    "theocracy": _item("Teokrácia", "dome", "#6d4f8c", "Az államot vallási vezető irányítja."),
    "dominion": _item("Domínium", "crown_law", "#7d3540", "Önkormányzattal bíró ország a brit korona alatt.", crown=True),
    "colonial": _item("Gyarmati igazgatás", "anchor", "#4a6670", "Az anyaország által kinevezett vezetés kormányozza."),
}

# countries.ideology — ha üres, a játékbeli rendszer (government_type) látszik
IDEOLOGIES = {
    "democracy": _item("Parlamentáris demokrácia", "ballot", "#3d6ea5", "Szabad választások és többpártrendszer."),
    "liberalism": _item("Liberalizmus", "torch", "#b88a1e", "Egyéni szabadságjogok és korlátozott állam."),
    "conservatism": _item("Konzervativizmus", "shield", "#34597d", "A hagyományos rend és tekintély védelme."),
    "social_democracy": _item("Szociáldemokrácia", "rose", "#c0504d", "Munkásjogok és társadalmi reform demokratikus úton."),
    "communism": _item("Kommunizmus", "star", "#a32820", "A termelőeszközök köztulajdona, tanácsrendszer."),
    "fascism": _item("Fasizmus", "fasces", "#5f4327", "Vezérelv, totális állam és harcos nacionalizmus."),
    "nationalism": _item("Nacionalizmus", "banner", "#a5592a", "A nemzet érdeke mindenek felett."),
    "authoritarian": _item("Autoriter kormányzás", "crown_sword", "#6b5a2e", "Erős végrehajtó hatalom, korlátozott ellenzék."),
    "monarchism": _item("Monarchizmus", "crown", "#9a6b1f", "A hatalom alapja az uralkodó és a dinasztia."),
    "militarism": _item("Militarizmus", "swords", "#59623a", "A politikát a hadsereg irányítja."),
    "clericalism": _item("Vallási uralom", "dome", "#6d4f8c", "A politikát a vallási törvények határozzák meg."),
    "anarchism": _item("Anarchizmus", "anarchy", "#333333", "Állam helyett önszerveződő közösségek."),
}

# countries.economic_system — ezeket a kulcsokat a szimuláció is használja
ECONOMIES = {
    "free_market": _item("Szabadpiaci kapitalizmus", "coins", "#9a6b1f", "Magántulajdon és szabad piac."),
    "hybrid": _item("Vegyes gazdaság", "scales", "#4a6670", "Piacgazdaság jelentős állami irányítással."),
    "planned": _item("Állami tervgazdaság", "factory", "#8a2b24", "A termelést központi tervek irányítják."),
}

# countries.government_type — a játékmechanika négy rendszere
GAME_SYSTEMS = {
    "democracy": "Parlamentáris demokrácia",
    "fascism": "Fasizmus",
    "communism": "Kommunizmus",
    "authoritarian": "Autoriter kormányzás / monarchia",
    "monarchy": "Monarchia",
}

# countries.state_religion
RELIGIONS = {
    "catholic": _item("Római katolikus", "cross", "#a8841f"),
    "protestant": _item("Protestáns", "cross_book", "#3d6ea5"),
    "anglican": _item("Anglikán", "cross_book", "#7d3540"),
    "orthodox": _item("Ortodox keresztény", "cross_orthodox", "#7b4397"),
    "sunni": _item("Szunnita iszlám", "crescent", "#2f7d46"),
    "shia": _item("Síita iszlám", "crescent", "#17604a"),
    "jewish": _item("Zsidó", "hexagram", "#3f7fa8"),
    "buddhist": _item("Buddhista", "wheel", "#b0642a"),
    "hindu": _item("Hindu", "lotus", "#c26a22"),
    "shinto": _item("Sintó", "torii", "#b8404a"),
    "confucian": _item("Konfuciánus / kínai népi", "yinyang", "#a33c3c"),
    "traditional": _item("Hagyományos népi vallás", "sun", "#8a6b4a"),
    "none": _item("Nincs államvallás", "document", "#6e6352", "Az állam egyik felekezetet sem emeli hivatalossá."),
    "atheist": _item("Államilag ateista", "barred", "#4a4a4a", "Az állam fellép a vallás befolyása ellen."),
}

TEXT_FIELDS = {"official_name": 120}
CHOICE_FIELDS = {"state_form": STATE_FORMS, "ideology": IDEOLOGIES, "state_religion": RELIGIONS}


def clean_image_url(raw) -> Optional[str]:
    """Üres → None; csak https kép-link fogadható el."""
    url = str(raw or "").strip()
    if not url:
        return None
    if not url.startswith("https://") or len(url) > 500 or any(ch.isspace() for ch in url):
        raise ValueError("A kép linkje https:// kezdetű legyen.")
    return url


async def apply_profile_form(session, country, data) -> None:
    """A szerkesztőűrlap panelmezőit az országra írja; hibás értékre ValueError."""
    for field, limit in TEXT_FIELDS.items():
        if field in data:
            setattr(country, field, str(data[field]).strip()[:limit] or None)
    for field, catalog in CHOICE_FIELDS.items():
        if field in data:
            value = str(data[field]).strip()
            if value and value not in catalog:
                raise ValueError(f"Ismeretlen érték: {field}")
            setattr(country, field, value or None)
    regi_kep = country.leader_image
    if "leader_image" in data:
        country.leader_image = clean_image_url(data["leader_image"])
    if "leader_name" not in data and "leader_title" not in data:
        return
    # a vezető ugyanoda íródik, ahova a /orszag vezeto parancs ír; üresen az 1921-es alapadat tér vissza
    from database.models import OrszagArculat
    from utils.arculat import arculat
    most = await arculat(session, country)
    nev, cim = (str(data.get(k, "")).strip() for k in ("leader_name", "leader_title"))
    uj_nev, uj_cim = nev[:80] != (most["nev"] or country.leader_name or ""), cim[:60] != (most["cim"] or country.leader_title or "")[:60]
    if not (uj_nev or uj_cim):
        return
    sor = await session.get(OrszagArculat, country.id)
    if not sor:
        sor = OrszagArculat(country_id=country.id)
        session.add(sor)
    if uj_nev:
        sor.vezeto_nev, sor.portre, country.leader_name = nev[:80] or None, None, None
        if country.leader_image == regi_kep:  # a korábbi vezető képe
            country.leader_image = None
    if uj_cim:
        sor.vezeto_cim, country.leader_title = cim[:60] or None, None


def options_html(catalog: dict, current: Optional[str], empty: Optional[str] = None) -> str:
    """<option>-ök; a katalógusban nem szereplő meglévő értéket is megtartja."""
    current = current or ""
    items = [(k, v["name"] if isinstance(v, dict) else v) for k, v in catalog.items()]
    if empty is not None:
        items.insert(0, ("", empty))
    if current and current not in catalog:
        items.append((current, current))
    return "".join(
        f'<option value="{html.escape(k)}"{" selected" if k == current else ""}>{html.escape(n)}</option>' for k, n in items
    )


def _klikk(country):
    from simulation.kina_klikkek import klikk_info
    info = klikk_info(country)
    return {"tomb": info[0], "szerep": info[1]} if info else None


def country_payload(country, party: Optional[str], arc: Optional[dict] = None) -> dict:
    """Egy ország nyilvános panel-adatai (Discord-azonosító nélkül)."""
    arc = arc or {}
    kep = lambda rel: f"/kepek/{rel}" if rel else None
    return {
        "name": country.name,
        "flag": kep(arc.get("zaszlo")),
        "official": country.official_name or country.name,
        "leader": arc.get("nev") or country.leader_name,
        "title": arc.get("cim") or country.leader_title,
        "image": country.leader_image or kep(arc.get("portre")),
        "form": country.state_form,
        "ideology": country.ideology or (country.government_type or "").lower(),
        "economy": (country.economic_system or "").lower(),
        "religion": country.state_religion,
        "party": party,
        "player": country.discord_user_id is not None,
        "klikk": _klikk(country),
    }


def catalog_json() -> str:
    return json.dumps(
        {"icons": ICONS, "form": STATE_FORMS, "ideology": IDEOLOGIES, "economy": ECONOMIES, "religion": RELIGIONS},
        ensure_ascii=False,
    ).replace("</", "<\\/")


PANEL_HTML = """
<aside id="countryPanel" role="dialog" aria-labelledby="cpName" aria-hidden="true" tabindex="-1">
  <button type="button" id="cpClose" aria-label="Panel bezárása">Bezárás <kbd>Esc</kbd></button>
  <div id="cpBody"></div>
</aside>"""


PANEL_CSS = """
#countryPanel { position: fixed; inset: 0 0 0 auto; width: min(430px, 100vw); z-index: 50; overflow-y: auto; overscroll-behavior: contain;
  background: var(--card); border-left: 3px double var(--ink); box-shadow: -14px 0 34px rgba(43,38,32,.28);
  transform: translateX(105%); visibility: hidden; transition: transform .42s cubic-bezier(.2,.85,.25,1), visibility 0s .42s; }
#countryPanel.open { transform: none; visibility: visible; transition: transform .42s cubic-bezier(.2,.85,.25,1), visibility 0s; }
#countryPanel:focus { outline: none; }
#cpClose { position: sticky; top: 10px; float: right; margin: 10px 10px 0 0; z-index: 2; min-height: 34px; padding: 4px 10px; cursor: pointer;
  font: 500 .82rem var(--font-body); color: var(--ink); background: var(--card); border: 1px solid var(--ink); border-radius: 2px; }
#cpClose:hover { background: var(--ink); color: var(--card); }
#cpClose kbd { font: inherit; font-size: .74rem; border: 1px solid currentColor; padding: 0 4px; margin-left: 4px; }
.cp-head { padding: 22px 22px 18px; border-top: 10px solid var(--cp-color); border-bottom: 1px solid var(--ink); }
.cp-status { display: inline-block; font-size: .8rem; font-weight: 600; padding: 2px 9px; border: 1px solid currentColor; }
.cp-status.taken { color: var(--red); } .cp-status.free { color: var(--green); } .cp-status.subject { color: var(--amber); }
.cp-head h2 { display: block; margin: 12px 0 2px; font-size: 1.95rem; line-height: 1.05; overflow-wrap: anywhere; }
.cp-head p { margin: 0; color: var(--muted); }
.cp-flag { display: block; height: 52px; width: auto; margin-top: 12px; border: 1px solid rgba(0,0,0,.4); box-shadow: 2px 2px 0 rgba(43,38,32,.18); }
.cp-row { display: flex; align-items: center; gap: 16px; padding: 16px 22px; border-bottom: 1px solid var(--border); }
.cp-row > div:last-child { min-width: 0; }
.cp-label { font-size: .8rem; color: var(--muted); }
.cp-value { font-family: var(--font-head); font-weight: 700; font-size: 1.32rem; line-height: 1.15; color: var(--ink); overflow-wrap: anywhere; }
.cp-value.empty { color: var(--muted); font-style: italic; font-weight: 600; }
.cp-note { font-size: .86rem; color: var(--muted); margin-top: 2px; }
.cp-note b { color: var(--text); }
.cp-face { position: relative; flex: none; display: grid; place-items: center; color: #fff; background: color-mix(in srgb, var(--cp-color) 68%, #000);
  font-family: var(--font-head); font-weight: 700; text-shadow: 0 1px 2px rgba(0,0,0,.6); }
.cp-face img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; border-radius: inherit; }
.cp-face.player { width: 58px; height: 58px; border-radius: 50%; border: 2px solid var(--ink); font-size: 1.4rem; background: var(--ink); }
.cp-face.player.vacant { background: transparent; color: var(--green); border: 2px dashed var(--green); text-shadow: none; }
.cp-face.leader { width: 92px; height: 112px; font-size: 2.1rem; border: 3px solid var(--card); outline: 2px solid var(--gold); }
.cp-leader { position: relative; flex: none; padding: 2px; }
.cp-leader.crowned { padding-top: 24px; }
.cp-leader > svg { position: absolute; top: -4px; left: 50%; margin-left: -19px; width: 38px; height: 34px; color: var(--gold); z-index: 1; }
.cp-icon { flex: none; width: 58px; height: 58px; display: grid; place-items: center; color: #fff; background: var(--item); border-radius: 50%;
  box-shadow: inset 0 0 0 3px var(--item), inset 0 0 0 4px rgba(255,255,255,.6); }
.cp-icon svg { width: 30px; height: 30px; }
.cp-row.ideology { background: color-mix(in srgb, var(--item) 13%, transparent); }
.cp-row.ideology .cp-icon { width: 92px; height: 72px; border-radius: 2px; }
.cp-row.ideology .cp-icon svg { width: 44px; height: 44px; }
.cp-region { padding: 16px 22px 24px; font-size: .9rem; }
.cp-region h3 { margin: 0 0 8px; font-size: 1.2rem; }
.cp-region dl { display: grid; grid-template-columns: auto 1fr; gap: 4px 14px; margin: 0 0 14px; }
.cp-region dt { color: var(--muted); } .cp-region dd { margin: 0; }
.cp-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.cp-actions form { display: flex; gap: 6px; margin: 0; width: 100%; }
#countryPanel.open .cp-in { animation: cpIn .4s cubic-bezier(.2,.85,.25,1) both; animation-delay: calc(var(--i) * 55ms + 120ms); }
@keyframes cpIn { from { opacity: 0; transform: translateX(26px); } }
"""


# A lap fő szkriptje után fut; onnan használja: tagColor, formatRes, fmtPop, fmtNum, CONT_NAMES,
# IS_ADMIN, TRANSFER_OPTIONS_HTML, SUB_LABEL, clearSelection.
PANEL_JS = r"""
const cpPanel = document.getElementById('countryPanel');
let cpReturnFocus = null, cpRequest = 0;
const cpEsc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const cpIcon = k => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${PROFILE.icons[k] || PROFILE.icons.unknown}</svg>`;
const cpInitials = n => (String(n || '').match(/[\p{L}\d]+/gu) || ['?']).map(w => w[0]).slice(0, 2).join('').toUpperCase();
const cpImg = src => src ? `<img src="${cpEsc(src)}" alt="" referrerpolicy="no-referrer" onerror="this.remove()">` : '';

function cpCard(kind, label, key, i, note) {
  const it = PROFILE[kind][key] || (key ? {name: key, icon: 'unknown', color: '#6e6352'} : null);
  return `<div class="cp-row cp-in ${kind}" style="--i:${i};--item:${it ? it.color : '#a8987a'}">
    <div class="cp-icon">${cpIcon(it ? it.icon : 'unknown')}</div>
    <div><div class="cp-label">${label}</div>
      <div class="cp-value ${it ? '' : 'empty'}">${it ? cpEsc(it.name) : 'Nincs megadva'}</div>
      ${note || ''}${it && it.desc ? `<div class="cp-note">${cpEsc(it.desc)}</div>` : ''}</div></div>`;
}

function cpRegion(st) {
  const admin = IS_ADMIN ? `<form method="post" action="/state/transfer">
      <input type="hidden" name="state_id" value="${st.id}">
      <select name="target_tag" aria-label="Új tulajdonos">${TRANSFER_OPTIONS_HTML}</select>
      <button type="submit" class="btn btn-sm">Átadás</button></form>` : '';
  const edit = IS_ADMIN && COUNTRIES[st.tag] ? `<a class="btn btn-sm" href="/country/${encodeURIComponent(st.tag)}">Ország szerkesztése</a>` : '';
  return `<section class="cp-region cp-in" style="--i:7"><h3>Kijelölt régió: ${cpEsc(st.n)}</h3>
    <dl>${st.occ ? `<dt>Megszálló</dt><dd class="neg">${cpEsc(st.occ.name)} (${st.occ.progress}%)</dd>` : ''}
      <dt>Kontinens</dt><dd>${cpEsc(CONT_NAMES[st.cont] || st.cont)}</dd>
      <dt>Lakosság</dt><dd>${fmtPop(st.pop)} fő</dd>
      <dt>Fejlettség</dt><dd>${fmtNum(st.dev)}, infrastruktúra: ${fmtNum(st.inf)}</dd>
      <dt>Nyersanyag</dt><dd>${formatRes(st.res)}</dd></dl>
    <div class="cp-actions"><button type="button" class="btn btn-sm btn-ghost" id="cpRegions">${IS_ADMIN ? 'Az ország régiói' : 'Kiemelés a térképen'}</button>${COUNTRIES[st.tag] ? `<a class="btn btn-sm btn-ghost" href="/valasztasok?orszag=${encodeURIComponent(st.tag)}">Választások</a>` : ''}${edit}${admin}</div></section>`;
}

function openCountryPanel(st) {
  const c = COUNTRIES[st.tag], body = document.getElementById('cpBody'), request = ++cpRequest;
  cpPanel.style.setProperty('--cp-color', tagColor(st.tag));
  if (!c) {
    body.innerHTML = `<div class="cp-head cp-in" style="--i:0"><span class="cp-status free">Gazdátlan</span>
      <h2 id="cpName">${cpEsc(st.n)}</h2><p>Egyik országhoz sem tartozik.</p></div>${cpRegion(st)}`;
  } else {
    const form = PROFILE.form[c.form], lord = st.lord && COUNTRIES[st.lord];
    const status = c.player ? ['taken', 'Foglalt ország'] : lord && lord.player ? ['subject', 'Foglalt ország alattvalója'] : ['free', 'Szabad ország'];
    const sub = [c.official !== c.name ? c.name : '', lord ? `${lord.name} ${SUB_LABEL[st.sub] || 'alattvalója'}` : ''].filter(Boolean).join(', ');
    body.innerHTML = `
      <div class="cp-head cp-in" style="--i:0"><span class="cp-status ${status[0]}">${status[1]}</span>
        ${c.flag ? `<img class="cp-flag" src="${cpEsc(c.flag)}" alt="">` : ''}
        <h2 id="cpName">${cpEsc(c.official)}</h2>${sub ? `<p>${cpEsc(sub)}</p>` : ''}</div>
      <div class="cp-row cp-in" style="--i:1"><div class="cp-face player ${c.player ? '' : 'vacant'}" id="cpAvatar">${c.player ? '…' : '+'}</div>
        <div><div class="cp-label">Játékos</div><div class="cp-value ${c.player ? '' : 'empty'}" id="cpPlayer">${c.player ? 'Betöltés…' : 'Még senki sem irányítja'}</div></div></div>
      <div class="cp-row cp-in" style="--i:2"><div class="cp-leader ${form && form.crown ? 'crowned' : ''}">${form && form.crown ? cpIcon('crown') : ''}
          <div class="cp-face leader">${cpEsc(cpInitials(c.leader))}${cpImg(c.image)}</div></div>
        <div><div class="cp-label">Az ország vezetője</div><div class="cp-value ${c.leader ? '' : 'empty'}">${cpEsc(c.leader || 'Nincs megadva')}</div>
          ${c.title ? `<div class="cp-note">${cpEsc(c.title)}</div>` : ''}</div></div>
      ${cpCard('ideology', 'Hatalmon lévő ideológia', c.ideology, 3, c.party ? `<div class="cp-note">Kormánypárt: <b>${cpEsc(c.party)}</b></div>` : '')}
      ${cpCard('form', 'Államforma', c.form, 4)}
      ${cpCard('economy', 'Gazdasági rendszer', c.economy, 5)}
      ${cpCard('religion', 'Hivatalos államvallás', c.religion, 6)}
      ${cpRegion(st)}`;
    if (c.player) {
      const show = p => {
        if (request !== cpRequest) return;
        document.getElementById('cpPlayer').textContent = p.name || 'Ismeretlen játékos';
        document.getElementById('cpAvatar').innerHTML = cpEsc(cpInitials(p.name)) + (p.avatar ? cpImg(`/api/player/${encodeURIComponent(st.tag)}/avatar`) : '');
      };
      fetch(`/api/player/${encodeURIComponent(st.tag)}`).then(r => r.ok ? r.json() : {}).then(show).catch(() => show({}));
    }
  }
  document.getElementById('cpRegions').onclick = () => {
    closeCountryPanel(true);
    focusCountryStates(st.tag);
    const tabla = document.getElementById('states-section');  // csak a játékvezetőnek van
    if (tabla) tabla.scrollIntoView({behavior: 'smooth'});
  };
  if (!cpPanel.classList.contains('open')) cpReturnFocus = document.activeElement;
  cpPanel.scrollTop = 0;
  cpPanel.classList.add('open');
  cpPanel.setAttribute('aria-hidden', 'false');
  cpPanel.focus({preventScroll: true});
}

function closeCountryPanel(keepHighlight = false) {
  if (!cpPanel.classList.contains('open')) return;
  cpRequest++;
  cpPanel.classList.remove('open');
  cpPanel.setAttribute('aria-hidden', 'true');
  if (cpReturnFocus && cpReturnFocus.isConnected) cpReturnFocus.focus({preventScroll: true});
  // a térkép újraszínezése lassú, ezért a kicsúszás után fut
  if (!keepHighlight) setTimeout(() => { if (!cpPanel.classList.contains('open')) clearSelection(); }, 450);
}
document.getElementById('cpClose').onclick = () => closeCountryPanel();
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeCountryPanel(); });
"""

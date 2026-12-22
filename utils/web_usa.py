"""Az amerikai elnökválasztás kártyája a Választások oldalon: elektori térkép, mutató, jelöltek,
befolyásoló tényezők és a játékvezetői szerkesztés. A számítás a simulation/usa_valasztas.py-ban van."""
import html
import json
import os
from typing import Dict, List, Optional

from sqlalchemy import select

from database.models import Country, Election, GameState, InternalAffair, PoliticalParty, UsaTenyezo
from simulation import usa_valasztas as U

_TERKEP_FAJL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "map", "usa_allamok.json")
with open(_TERKEP_FAJL, encoding="utf-8") as _f:
    TERKEP = json.load(_f)

# a kis keleti államok felirata a térkép mellett: (x, y)
KINT = {"VT": (752, 64), "NH": (770, 42), "MA": (893, 146), "RI": (893, 168), "CT": (893, 190), "NJ": (893, 212),
        "DE": (893, 234), "MD": (893, 256), "PR": (835, 545)}
ELTOLAS = {"MI": (6, 8), "FL": (2, -8), "LA": (-4, 4), "ID": (4, 10), "MN": (-6, 8), "WV": (2, 2), "NY": (2, 6)}

CSS = """
<style>
  .uv-nezet { display: flex; flex-wrap: wrap; gap: 6px 18px; margin: 0 0 14px; font-size: .92rem; }
  .uv-nezet a { color: var(--text); text-decoration: none; padding: 3px 0; border-bottom: 2px solid transparent; }
  .uv-nezet a:hover { color: var(--accent); }
  .uv-nezet a[aria-current] { color: var(--accent); border-color: var(--accent); font-weight: 600; }
  .uv-jeloltek { display: flex; justify-content: space-between; gap: 12px 24px; }
  .uv-jelolt { min-width: 0; border-top: 4px solid var(--szin); padding-top: 6px; flex: 1 1 0; }
  .uv-jelolt.kozep { text-align: center; } .uv-jelolt.jobb { text-align: right; }
  .uv-jelolt b { display: block; font-family: var(--font-head); font-size: 1.45rem; line-height: 1.1; color: var(--ink); overflow-wrap: anywhere; }
  .uv-jelolt small { display: block; color: var(--muted); }
  .uv-jelolt strong { font-family: var(--font-head); font-size: 2.3rem; line-height: 1.05; color: var(--szin); font-variant-numeric: lining-nums tabular-nums; }
  .uv-mutato { position: relative; margin: 12px 0 26px; }
  .uv-sav { display: flex; height: 26px; border: 1px solid var(--ink); background: #d9d1c0; }
  .uv-sav span { display: block; height: 100%; }
  .uv-sav span + span { border-left: 1px solid var(--card); }
  .uv-mutato::before { content: ""; position: absolute; left: 50%; top: -6px; bottom: -6px; border-left: 2px dashed var(--ink); }
  .uv-mutato em { position: absolute; left: 50%; top: 100%; transform: translateX(-50%); margin-top: 5px; font-style: normal; font-size: .8rem; color: var(--muted); white-space: nowrap; }
  .uv-lap { border: 1px solid var(--ink); outline: 3px double var(--border-strong); outline-offset: 3px; margin: 4px; background: #efe3c6; }
  .uv-terkep { display: block; width: 100%; height: auto; }
  .uv-terkep .allam { stroke: #f3ead4; stroke-width: 1.1; stroke-linejoin: round; cursor: pointer; }
  .uv-terkep a { outline: none; }
  .uv-terkep .kiemelt { fill: none; stroke: #2b2620; stroke-width: 2.4; stroke-linejoin: round; pointer-events: none; }
  .uv-terkep text { font-family: "Cormorant Garamond", Georgia, serif; font-weight: 700; text-anchor: middle; pointer-events: none; font-variant-numeric: lining-nums; }
  .uv-terkep .szam { font-size: 23px; fill: #fbf3df; stroke: rgba(43,38,32,.55); stroke-width: 2.6; paint-order: stroke; }
  .uv-terkep .kinti { font-size: 17px; fill: #2b2620; }
  .uv-terkep .vonal { stroke: #2b2620; stroke-width: .9; fill: none; pointer-events: none; }
  .uv-also { display: grid; grid-template-columns: minmax(240px, 1fr) minmax(280px, 1.4fr); gap: 18px 36px; margin-top: 16px; align-items: start; }
  .uv-jel { display: flex; flex-wrap: wrap; gap: 4px 16px; font-size: .86rem; margin-top: 12px; }
  .uv-csik { display: inline-block; width: 22px; height: 11px; margin-right: 6px; border: 1px solid rgba(0,0,0,.35); background: repeating-linear-gradient(45deg, #7d7364 0 2px, #d9cdb0 2px 5px); }
  .uv-adat h4 { margin: 0 0 6px; } .uv-adat table { width: 100%; } .uv-adat td { padding: 4px 6px; }
  .uv-adat { min-width: 0; } .uv-gorgeto { overflow-x: auto; }
  .uv-oszlop { display: block; height: 7px; background: var(--szin); margin-top: 2px; }
  .uv-gm fieldset { border: 1px solid var(--border-strong); margin: 0 0 14px; padding: 8px 14px 14px; min-width: 0; }
  .uv-gm legend { font-weight: 600; padding: 0 6px; }
  .uv-gm form.sor { display: flex; flex-wrap: wrap; gap: 8px 12px; align-items: end; margin: 6px 0; }
  .uv-gm form.sor label { font-size: .82rem; color: var(--muted); flex: 1 1 150px; min-width: 0; margin: 0; }
  .uv-gm form.sor input, .uv-gm form.sor select { width: 100%; }
  .uv-gm table form { margin: 0; }
  @media (max-width: 760px) {
    .uv-also { grid-template-columns: 1fr; } .uv-jelolt b { font-size: 1.1rem; } .uv-jelolt strong { font-size: 1.8rem; }
    .uv-terkep .szam { font-size: 27px; } .uv-terkep .kinti { font-size: 21px; }
  }
</style>
"""


def _e(v) -> str:
    return html.escape(str(v if v is not None else ""), quote=True)


def _tiz(v: float, elojel: bool = False) -> str:
    return (f"{v:+.1f}" if elojel else f"{v:.1f}").replace(".", ",").replace("-", "−")


def _terkep_svg(allamok: Dict[str, dict], szinek: Dict[str, str]) -> str:
    """allamok: kód -> {elnok, szaz?, atirva?}. A szoros államok csíkozottak."""
    alak, csik, felirat, vonal = [], [], [], []
    for kod, t in TERKEP["allamok"].items():
        a = allamok.get(kod)
        nev, ev_db = U.ALLAMOK[kod][:2]
        if not a:  # akkor még nem volt tagállam
            alak.append(f'<path id="uv-{kod}" d="{t["d"]}" fill="#b9ae97"><title>{_e(nev)}: ekkor még nem volt tagállam</title></path>')
            continue
        arany = sorted((a.get("szaz") or {}).values(), reverse=True)
        szoros = len(arany) > 1 and arany[0] - arany[1] < U.BILLEGO
        leiras = f"{nev}: {ev_db} elektor"
        alak.append(f'<a href="#allam-{kod}" data-allam="{kod}" aria-label="{_e(leiras)}"><path id="uv-{kod}" class="allam" '
                    f'd="{t["d"]}" fill="{szinek.get(a["elnok"], "#888")}"><title>{_e(leiras)}</title></path></a>')
        if szoros:
            csik.append(f'<path d="{t["d"]}" fill="url(#uv-csik)" pointer-events="none"/>')
        if kod in KINT:
            x, y = KINT[kod]
            felirat.append(f'<text class="kinti" x="{x}" y="{y}">{kod} {ev_db}</text>')
            vx, vy = (x + 18, y + 5) if x < 800 else (x - 28, y - 5)
            if kod != "PR":
                vonal.append(f'<path class="vonal" d="M{vx} {vy}L{t["x"]} {t["y"]}"/>')
        else:
            dx, dy = ELTOLAS.get(kod, (0, 7))
            felirat.append(f'<text class="szam" x="{t["x"] + dx}" y="{t["y"] + dy}">{ev_db}</text>')
    return (f'<svg class="uv-terkep" viewBox="{TERKEP["viewBox"]}" role="group" aria-label="Elektori térkép">'
            '<defs><pattern id="uv-csik" width="7" height="7" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">'
            '<rect width="2.6" height="7" fill="#f3ead4" fill-opacity=".5"/></pattern>'
            '<filter id="uv-papir" x="0" y="0" width="100%" height="100%"><feTurbulence type="fractalNoise" baseFrequency=".035" '
            'numOctaves="4" seed="7"/><feColorMatrix values="0 0 0 0 .36  0 0 0 0 .26  0 0 0 0 .12  0 0 0 .55 -.17"/></filter>'
            '<filter id="uv-part" x="-3%" y="-3%" width="106%" height="108%"><feMorphology in="SourceAlpha" operator="dilate" radius="1.1" result="k"/>'
            '<feFlood flood-color="#2b2620"/><feComposite in2="k" operator="in" result="kor"/>'
            '<feOffset in="kor" dx="2.5" dy="3" result="arnyek"/><feComponentTransfer in="arnyek" result="halvany"><feFuncA type="linear" slope=".3"/></feComponentTransfer>'
            '<feMerge><feMergeNode in="halvany"/><feMergeNode in="kor"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs>'
            f'<g filter="url(#uv-part)">{"".join(alak)}</g>{"".join(csik)}'
            '<rect width="960" height="559" filter="url(#uv-papir)" pointer-events="none"/>'
            f'{"".join(vonal)}{"".join(felirat)}<path class="kiemelt" d=""/></svg>')


def _szinek(parties: List[PoliticalParty]) -> Dict[str, str]:
    return {p.short: U.part_szin(p.short) for p in parties}


def _mutato(elektor: Dict[str, int], nep: Dict[str, float], jeloltek: Dict[str, str], nevek: Dict[str, str],
            szinek: Dict[str, str], iranyzat: Dict[str, str]) -> str:
    """Jelöltek és elektori sáv: balra a demokrata, középen a harmadik jelölt, jobbra a republikánus."""
    sor = sorted(elektor, key=lambda p: {"DEM": 0, "REP": 2}.get(p, 1))
    kartyak = []
    for p in sor:
        hely = {"DEM": "", "REP": "jobb"}.get(p, "kozep")
        nev = jeloltek.get(p)
        kartyak.append(f'<div class="uv-jelolt {hely}" style="--szin:{szinek.get(p, U.HARMADIK_SZIN)}"><b>{_e(nev or nevek.get(p, p))}</b>'
                       f'<small>{_e((nevek.get(p, p) + ", ") if nev else "")}{_e(iranyzat.get(p, ""))}</small>'
                       f'<strong>{elektor[p]}</strong><small>elektor · a szavazatok {_tiz(nep.get(p, 0))}%-a</small></div>')
    sav = "".join(f'<span style="width:{elektor[p] * 100 / max(1, sum(elektor.values())):.2f}%;background:{szinek.get(p, U.HARMADIK_SZIN)}"></span>'
                  for p in sor if elektor[p])
    cimke = ", ".join(f"{jeloltek.get(p) or nevek.get(p, p)} {elektor[p]}" for p in sor)
    return (f'<div class="uv-jeloltek">{"".join(kartyak)}</div><div class="uv-mutato"><div class="uv-sav" role="img" aria-label="{_e(cimke)}">{sav}</div>'
            f'<em>{U.tobbseg(elektor)} kell a győzelemhez</em></div>')


def _tenyezo_tabla(sorok: List[dict], nevek: Dict[str, str], szinek: Dict[str, str], admin: bool) -> str:
    if not sorok:
        return '<p class="muted">Most semmi sem téríti el a választókat az alapbeállítottságuktól.</p>'
    trs = []
    for t in sorok:
        part, ertek = t["part"], t["ertek"]
        if ertek < 0 and part in U.SZINEK:  # a két nagy párt egymás kárára nyer: a kedvezményezettet írjuk ki
            part, ertek = ("DEM" if part == "REP" else "REP"), -ertek
        torles = (f'<td><form method="post" action="/valasztasok/usa"><input type="hidden" name="muvelet" value="tenyezo_torol">'
                  f'<input type="hidden" name="id" value="{t["id"]}"><button class="btn btn-sm" type="submit" '
                  f'aria-label="Törlés: {_e(t["nev"])}">Törlés</button></form></td>' if t.get("id") else "<td></td>") if admin else ""
        trs.append(f'<tr><td>{_e(t["nev"])}</td><td>{_e(U.terulet_nev(t["terulet"]))}</td>'
                   f'<td><span class="el-sw" style="background:{szinek.get(part, U.HARMADIK_SZIN)}"></span>{_e(nevek.get(part, part))}</td>'
                   f'<td class="num">{_tiz(ertek, True)}</td>{torles}</tr>')
    return ('<div class="uv-gorgeto"><table><thead><tr><th>Tényező</th><th>Terület</th><th>Kinek kedvez</th><th class="num">Pont</th>'
            + ("<th></th>" if admin else "") + f'</tr></thead><tbody>{"".join(trs)}</tbody></table></div>')


def _opciok(parok, valasztott=None) -> str:
    return "".join(f'<option value="{_e(k)}"{" selected" if k == valasztott else ""}>{_e(v)}</option>' for k, v in parok)


async def _gm_blokk(session, country: Country, parties: List[PoliticalParty], most: dict, varo: Optional[Election],
                    varo_adat: Optional[dict]) -> str:
    nevek = {p.short: p.name for p in parties}
    jel = await U.jeloltek(session, most["ev"])
    harm = next((j for p, j in jel.items() if p not in U.SZINEK), None)
    elo = [p for p in parties if not p.is_banned]
    kicsik = [(p.short, p.name) for p in elo if p.short not in U.SZINEK]
    regiok = [(k, v[0]) for k, v in U.REGIOK.items()]

    def nagy(part):
        j = jel.get(part)
        return (f'<form method="post" action="/valasztasok/usa" class="sor"><input type="hidden" name="muvelet" value="jelolt">'
                f'<input type="hidden" name="part" value="{part}"><label>{_e(nevek.get(part, part))}'
                f'<input type="text" name="nev" maxlength="60" value="{_e(j.nev if j else "")}" placeholder="A jelölt neve"></label>'
                f'<button class="btn btn-sm" type="submit">Mentés</button></form>')

    harmadik = (f'<form method="post" action="/valasztasok/usa" class="sor"><input type="hidden" name="muvelet" value="jelolt">'
                f'<label>Harmadik jelölt pártja<select name="part" required>{_opciok(kicsik, harm.part if harm else None)}</select></label>'
                f'<label>Neve<input type="text" name="nev" maxlength="60" value="{_e(harm.nev if harm else "")}" required></label>'
                f'<label>Bázisa<select name="bazis">{_opciok([("", "Országos")] + regiok, harm.bazis if harm else None)}</select></label>'
                '<button class="btn btn-sm" type="submit">Indítás</button></form>') if kicsik else ""
    if harm:
        harmadik += ('<form method="post" action="/valasztasok/usa" class="sor"><input type="hidden" name="muvelet" value="harmadik_torol">'
                     '<button class="btn btn-sm" type="submit">A harmadik jelölt visszalép</button></form>')

    ugyek = (await session.scalars(select(InternalAffair).where(
        InternalAffair.country_id == country.id, InternalAffair.status.in_(("approved", "partial")))
        .order_by(InternalAffair.id.desc()).limit(25))).all()
    teruletek = ('<option value="orszagos">Országos</option><optgroup label="Országrész">' + _opciok(regiok)
                 + '</optgroup><optgroup label="Állam">' + _opciok(sorted(((k, v[0]) for k, v in U.ALLAMOK.items()), key=lambda x: x[1])) + '</optgroup>')
    tenyezo = (
        '<form method="post" action="/valasztasok/usa" class="sor"><input type="hidden" name="muvelet" value="tenyezo">'
        '<label>Mi történt? (nyilvános)<input type="text" name="nev" maxlength="90" required placeholder="pl. Polgárjogi törvény"></label>'
        f'<label>Kinek kedvez<select name="part">{_opciok((p.short, p.name) for p in elo)}</select></label>'
        f'<label>Hol<select name="terulet">{teruletek}</select></label>'
        '<label>Hatás, százalékpont<input type="number" name="ertek" min="-40" max="40" step="0.5" value="3" required></label>'
        '<label>Belügy, ami miatt<select name="affair_id"><option value="">Nincs</option>'
        + _opciok((str(a.id), f"#{a.id} {'[TITKOS] ' if a.is_secret else ''}{a.title[:60]}") for a in ugyek) + '</select></label>'
        f'<label>Meddig hat<select name="ev"><option value="{most["ev"]}">{U.ev_es(most["ev"])} választásig</option><option value="">Állandóan</option></select></label>'
        '<button class="btn btn-sm" type="submit">Felvétel</button></form>'
        '<p class="muted" style="font-size:.84rem;margin:4px 0 0">Az elbírált belügyek osztályzata magától beleszámít. Ha itt külön '
        'felveszel egyet, csak az itteni hatása él.</p>')
    ero = round(most["del_ero"] * 100)
    del_form = (f'<form method="post" action="/valasztasok/usa" class="sor"><input type="hidden" name="muvelet" value="del">'
                f'<label>A bázis ereje, 0–100<input type="number" name="ero" min="0" max="100" value="{ero}" required></label>'
                '<button class="btn btn-sm" type="submit">Mentés</button></form><p class="muted" style="font-size:.84rem;margin:4px 0 0">'
                '100: a Szilárd Dél alig követi az országos hangulatot. 0: ugyanúgy csatatér, mint a többi állam.</p>')
    varo_html = ""
    if varo and varo_adat and varo_adat.get("elnok"):
        e = varo_adat["elnok"]
        varo_html = (
            f'<fieldset><legend>Kihirdetés előtti eredmény, {varo.year}</legend><p style="margin:4px 0">Győztes: <b>{_e(U.jelolt_nev(e, e["gyoztes"], nevek))}</b>. '
            f'Elektorok: {_e(U.elektor_sor(e, nevek))}.</p><form method="post" action="/valasztasok/usa" class="sor">'
            '<input type="hidden" name="muvelet" value="allam"><label>Állam<select name="allam">'
            + _opciok(sorted(((k, f'{v[0]} ({v[1]}): {varo_adat["allamok"][k]["elnok"]}') for k, v in U.ALLAMOK.items() if k in varo_adat["allamok"]), key=lambda x: x[1]))
            + f'</select></label><label>Kié legyen<select name="part">{_opciok((p, U.jelolt_nev(e, p, nevek)) for p in e["elektor"])}</select></label>'
            '<button class="btn btn-sm" type="submit">Átírás</button></form></fieldset>')
    return (f'<details class="card uv-gm"{" open" if varo_html else ""}><summary><b>Játékvezetői szerkesztés: elnökválasztás {most["ev"]}</b></summary>'
            f'<div style="margin-top:14px">{varo_html}<fieldset><legend>Jelöltek</legend>{nagy("DEM")}{nagy("REP")}{harmadik}</fieldset>'
            f'<fieldset><legend>Új befolyásoló tényező</legend>{tenyezo}</fieldset>'
            f'<fieldset><legend>A demokraták déli bázisa</legend>{del_form}</fieldset></div></details>')


async def _nezetek(session, country: Country, parties: List[PoliticalParty], year: int):
    """(mostani állás, kihirdetésre váró választás, annak adatai, nézetek). Nézetek: a következő választás,
    a korábbi eredmények visszafelé, végül 1920."""
    from simulation.elections import ANNOUNCED, PENDING, ideology_name
    nevek = {p.short: p.name for p in parties}
    most = await U.allas(session, country, parties, U.kov_elnokvalasztas(year))
    varo = await session.scalar(select(Election).where(Election.country_id == country.id, Election.status == PENDING).limit(1))
    varo_adat = await U.reszletek(session, varo)

    elso = max(most["elektor"], key=most["elektor"].get)
    bev = (f"Ha ma választanának, ő nyerne: {U.jelolt_nev(most, elso, nevek)}."
           if most["elektor"][elso] >= U.GYOZELEMHEZ else "Ha ma választanának, senkinek sem lenne többsége, a képviselőház döntene.")
    if varo_adat and varo_adat.get("elnok"):
        bev += f" Az {U.ev_es(varo.year)} választás lezajlott, az eredmény kihirdetésre vár."
    nezetek = {"allas": {"cimke": f"Következő választás, {most['ev']}", "bev": bev, "allamok": most["allamok"], "elektor": most["elektor"],
                         "nep": most["nepszavazat"], "jeloltek": most["jeloltek"], "tenyezok": [vars(t) for t in most["tenyezok"]]}}

    korabbi: Dict[str, dict] = {}
    for el in (await session.scalars(select(Election).where(
            Election.country_id == country.id, Election.status == ANNOUNCED).order_by(Election.id))).all():
        adat = await U.reszletek(session, el)
        if adat and adat.get("elnok"):
            korabbi[str(el.year)] = adat
    for ev, adat in reversed(korabbi.items()):
        e = adat["elnok"]
        bev = f"Megválasztott elnök: {U.jelolt_nev(e, e['gyoztes'], nevek)}."
        if e.get("haz"):
            bev += " Egyik jelölt sem szerzett többséget, a képviselőház döntött."
        nezetek[ev] = {"cimke": f"{U.ev_es(int(ev))} eredmény", "bev": bev, "allamok": adat["allamok"], "elektor": e["elektor"],
                       "nep": e["nepszavazat"], "jeloltek": e.get("jeloltek") or {},
                       "tenyezok": [{"id": None, **t} for t in adat["tenyezok"]] if "tenyezok" in adat else None}

    allamok = {k: {"elnok": "REP" if r > d else "DEM", "szaz": {"REP": r, "DEM": d, "SOC": s}} for k, (r, d, s) in U.SZAVAZAT_1920.items()}
    nezetek["1920"] = {"cimke": "1920-as eredmény", "allamok": allamok, "elektor": U.elektorok(allamok, "SOC"), "tenyezok": None,
                       "bev": "Megválasztott elnök: Warren G. Harding (Republikánus Párt). Innen indul a játék.",
                       "nep": {"REP": 60.3, "DEM": 34.1, "SOC": 3.4},
                       "jeloltek": {"REP": "Warren G. Harding", "DEM": "James M. Cox", "SOC": "Eugene V. Debs"}}
    nevek = {"SOC": "Amerikai Szocialista Párt", **nevek}
    iranyzat = {"SOC": ideology_name("szoc"), **{p.short: ideology_name(p.ideology) for p in parties}}
    return most, varo, varo_adat, nezetek, nevek, iranyzat


# a világtérkép régiói (HOI4 state ID) -> tagállamok; Új-Anglia egyben van, Delaware Marylandhez tartozik
REGIO_ALLAM = {
    357: ("ME", "NH", "VT", "MA", "RI", "CT"), 361: ("MD", "DE"), 358: ("NY",), 359: ("NJ",), 360: ("PA",), 261: ("OH",),
    393: ("MI",), 394: ("WI",), 395: ("IL",), 396: ("IN",), 362: ("VA",), 816: ("WV",), 363: ("NC",), 364: ("SC",), 365: ("GA",),
    366: ("FL",), 367: ("AL",), 368: ("TN",), 369: ("KY",), 370: ("MS",), 371: ("LA",), 372: ("AR",), 373: ("MO",), 374: ("OK",),
    375: ("TX",), 376: ("NM",), 377: ("AZ",), 378: ("CA",), 379: ("NV",), 380: ("UT",), 381: ("WY",), 382: ("CO",), 383: ("KS",),
    384: ("NE",), 385: ("OR",), 386: ("WA",), 387: ("ID",), 388: ("MT",), 389: ("ND",), 390: ("SD",), 391: ("MN",), 392: ("IA",),
    463: ("AK",), 629: ("HI",), 686: ("PR",)}


async def vilagterkep_adat(session) -> dict:
    """A főoldali térkép Választások módjának adatai (GET /api/valasztas, nyilvános)."""
    from simulation.elections import elections_possible, game_year, get_parties, get_system
    country = await session.scalar(select(Country).where(Country.tag == "USA"))
    if not country or not elections_possible(country, await get_system(session, country.id)):
        return {"nezetek": []}
    parties = await get_parties(session, country.id)
    if not parties:
        return {"nezetek": []}
    _, _, _, nezetek, nevek, _ = await _nezetek(session, country, parties, await game_year(session))
    szin = lambda p: U.part_szin(p) if p in U.SZINEK else U.HARMADIK_SZIN
    ki = []
    for kulcs, n in nezetek.items():
        sor = sorted(n["elektor"], key=lambda p: {"DEM": 0, "REP": 2}.get(p, 1))
        regiok = {}
        for hid, kodok in REGIO_ALLAM.items():
            db: Dict[str, int] = {}
            allamok = []
            if not all(k in n["allamok"] for k in kodok):
                continue  # akkor még nem volt tagállam
            for k in kodok:
                a = n["allamok"][k]
                db[a["elnok"]] = db.get(a["elnok"], 0) + U.ALLAMOK[k][1]
                szaz = sorted((a.get("szaz") or {}).items(), key=lambda x: -x[1])
                allamok.append({"nev": U.ALLAMOK[k][0], "elektor": U.ALLAMOK[k][1], "part": nevek.get(a["elnok"], a["elnok"]),
                                "szin": szin(a["elnok"]), "szaz": [[nevek.get(p, p), v] for p, v in szaz if v > 0],
                                "szoros": len(szaz) > 1 and szaz[0][1] - szaz[1][1] < U.BILLEGO})
            rang = sorted(db, key=lambda p: -db[p])
            regiok[hid] = {"n": sum(db.values()), "szin": szin(rang[0]), "masik": szin(rang[1]) if len(rang) > 1 else None,
                           "szoros": len(kodok) == 1 and allamok[0]["szoros"], "allamok": allamok}
        ki.append({"k": kulcs, "cimke": n["cimke"], "bev": n["bev"], "regiok": regiok,
                   "osszes": sum(n["elektor"].values()), "kell": U.tobbseg(n["elektor"]),
                   "jeloltek": [{"nev": n["jeloltek"].get(p) or nevek.get(p, p), "part": nevek.get(p, p), "szin": szin(p),
                                 "elektor": n["elektor"][p], "szaz": round(n["nep"].get(p, 0), 1)} for p in sor]})
    return {"nezetek": ki}


async def elnok_blokk(session, country: Country, parties: List[PoliticalParty], year: int, is_admin: bool, nezet: str) -> str:
    szinek = _szinek(parties)
    most, varo, varo_adat, nezetek, nevek, iranyzat = await _nezetek(session, country, parties, year)
    if nezet not in nezetek:
        nezet = "allas"
    lapok = "".join(f'<a href="/valasztasok?orszag=USA&amp;terkep={k}#elnok"{" aria-current=page" if k == nezet else ""}>{_e(v["cimke"])}</a>'
                    for k, v in nezetek.items())
    n = nezetek[nezet]
    allamok, tenyezok, bev = n["allamok"], n["tenyezok"], n["bev"]
    mut = _mutato(n["elektor"], n["nep"], n["jeloltek"], nevek, szinek, iranyzat)

    adatok = {k: {"nev": U.ALLAMOK[k][0], "elektor": U.ALLAMOK[k][1], "elnok": a["elnok"],
                  "szaz": a.get("szaz") or {},
                  "egyeb": round(100 - sum(a["szaz"].values()), 1) if nezet == "1920" else 0,
                  "del": k in U.SZILARD_DEL} for k, a in allamok.items()}
    js = json.dumps({"allamok": adatok, "nevek": nevek, "szinek": szinek}, ensure_ascii=False).replace("</", "<\\/")
    jel = "".join(f'<span><i class="el-sw" style="background:{szinek.get(p, U.HARMADIK_SZIN)}"></i>{_e(nevek.get(p, p))}</span>'
                  for p in sorted({a["elnok"] for a in allamok.values()} | set(U.SZINEK)))
    if any(a.get("szaz") for a in allamok.values()):
        jel += f'<span><i class="uv-csik"></i>billegő állam ({U.BILLEGO:.0f} pontnál kisebb előny)</span>'
    teny_html = ""
    if tenyezok is not None:
        szoveg = ("" if nezet != "allas" else
                  f'<p class="muted" style="font-size:.86rem">A Szilárd Dél a demokraták bázisa, ereje most {most["del_ero"] * 100:.0f}%. '
                  'A pontok a két nagy párt egymás közti arányát tolják el.</p>')
        teny_html = (f'<div class="uv-adat"><h4>Mi befolyásolja a választókat?</h4>'
                     f'{_tenyezo_tabla(tenyezok, nevek, szinek, is_admin and nezet == "allas")}{szoveg}</div>')

    if nezet == "1920":
        teny_html = ('<div class="uv-adat"><h4>Mi döntötte el?</h4><p>A háború utáni kiábrándultság, a drágulás és a Népszövetség körüli vita '
                     'a kormányzó demokraták ellen fordította az országot. Harding a „visszatérés a normalitáshoz” jelszavával északon és '
                     'nyugaton minden államot elvitt, és Tennessee-ben a Délt is megbontotta. Debs a börtönből indult.</p>'
                     '<p class="muted" style="font-size:.86rem">A játék minden későbbi választása ezekből az arányokból indul ki.</p></div>')

    gm = await _gm_blokk(session, country, parties, most, varo, varo_adat) if is_admin else ""
    return f"""{CSS}<div class="card" id="elnok"><h3 style="margin-top:0">Elnökválasztás <span class="count">következő: {most['ev']}</span></h3>
<nav class="uv-nezet" aria-label="Melyik választás">{lapok}</nav>
<p style="margin:0 0 14px">{_e(bev)}</p>{mut}
<div class="uv-lap">{_terkep_svg(allamok, szinek)}</div><div class="uv-jel">{jel}</div>
<div class="uv-also"><div class="uv-adat" id="uv-allam" aria-live="polite"><h4>Államok</h4><p class="muted">Vidd az egeret egy államra, vagy koppints rá.</p></div>{teny_html}</div>
<script>(() => {{
  const A = {js}, doboz = document.getElementById('uv-allam'), keret = document.querySelector('.uv-terkep .kiemelt');
  const el = (t, s, o) => {{ const e = document.createElement(t); if (s != null) e.textContent = s; return Object.assign(e, o || {{}}); }};
  function mutat(k) {{
    const a = A.allamok[k]; if (!a) return;
    keret.setAttribute('d', document.getElementById('uv-' + k).getAttribute('d'));
    const t = el('table'), b = t.createTBody();
    const sorok = Object.entries(a.szaz).filter(x => x[1] > 0).sort((x, y) => y[1] - x[1]);
    if (a.egyeb >= 0.5) sorok.push(['Egyéb jelöltek', a.egyeb]);
    for (const [p, v] of sorok) {{
      const r = b.insertRow(), c = r.insertCell(); c.textContent = A.nevek[p] || p;
      const s = el('span', null, {{className: 'uv-oszlop'}}); s.style.width = v + '%'; s.style.setProperty('--szin', A.szinek[p] || '#888'); c.append(s);
      r.insertCell().textContent = v.toFixed(1).replace('.', ',') + '%'; r.cells[1].className = 'num';
    }}
    doboz.replaceChildren(el('h4', a.nev), el('p', a.elektor + ' elektor, nyertese: ' + (A.nevek[a.elnok] || a.elnok) + (a.del ? '. A Szilárd Dél tagja.' : '.')), t);
  }}
  document.querySelectorAll('.uv-terkep a').forEach(a => {{
    const k = a.dataset.allam;
    a.addEventListener('pointerenter', () => mutat(k)); a.addEventListener('focus', () => mutat(k));
    a.addEventListener('click', e => {{ e.preventDefault(); mutat(k); }});
  }});
}})();</script></div>{gm}"""


async def szerkeszt(session, data) -> None:
    """A játékvezetői űrlapok (POST /valasztasok/usa). Hibás adatnál ValueError."""
    from simulation.elections import PENDING, game_year
    from simulation.utils import clamp
    country = await session.scalar(select(Country).where(Country.tag == "USA"))
    if not country:
        raise ValueError("Az Egyesült Államok nincs az adatbázisban.")
    ev = U.kov_elnokvalasztas(await game_year(session))
    partok = set((await session.scalars(select(PoliticalParty.short).where(
        PoliticalParty.country_id == country.id, PoliticalParty.is_banned.is_(False)))).all())
    muvelet, part, nev = (str(data.get(k, "")).strip() for k in ("muvelet", "part", "nev"))

    def szam(kulcs: str, also: float, felso: float) -> float:
        try:
            v = float(str(data.get(kulcs, "")).replace(",", "."))
        except ValueError:
            raise ValueError("Hibás szám.")
        if not also <= v <= felso:
            raise ValueError(f"Az érték {also:.0f} és {felso:.0f} között lehet.")
        return v

    if muvelet in ("jelolt", "tenyezo") and part not in partok:
        raise ValueError("Nincs ilyen párt.")
    if muvelet == "jelolt":
        if not nev and part not in U.SZINEK:
            raise ValueError("Add meg a harmadik jelölt nevét.")
        await U.jelolt_beallit(session, ev, part, nev, str(data.get("bazis", "")))
    elif muvelet == "harmadik_torol":
        await U.harmadik_torol(session, ev)
    elif muvelet == "tenyezo":
        terulet = str(data.get("terulet", "orszagos"))
        if not nev or (terulet != "orszagos" and terulet not in U.REGIOK and terulet not in U.ALLAMOK):
            raise ValueError("Hiányzik a tényező neve vagy rossz a terület.")
        aid = str(data.get("affair_id", ""))
        ugy = await session.get(InternalAffair, int(aid)) if aid.isdigit() else None
        session.add(UsaTenyezo(nev=nev[:90], part=part, terulet=terulet, ertek=szam("ertek", -40, 40),
                               ev=ev if data.get("ev") else None,
                               affair_id=ugy.id if ugy and ugy.country_id == country.id else None))
    elif muvelet == "tenyezo_torol":
        t = await session.get(UsaTenyezo, int(szam("id", 1, 2 ** 31)))
        if t:
            await session.delete(t)
    elif muvelet == "del":
        gs = await session.scalar(select(GameState).limit(1))
        if not gs:
            raise ValueError("Nincs elindított játék.")
        gs.config = {**(gs.config or {}), "usa_del_ero": int(clamp(szam("ero", 0, 100), 0, 100))}
    elif muvelet == "allam":
        el = await session.scalar(select(Election).where(Election.country_id == country.id, Election.status == PENDING))
        if not el:
            raise ValueError("Nincs kihirdetésre váró elnökválasztás.")
        await U.allam_atir(session, el, str(data.get("allam", "")), part)
    else:
        raise ValueError("Ismeretlen művelet.")

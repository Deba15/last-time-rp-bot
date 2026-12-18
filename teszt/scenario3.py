"""Alternatív tesztjáték 1921–1949 (29 kör, 1 kör = 1 év), 20 ország + GM.

Nem a valós történelmet követi: több és korábbi háború, szövetségi blokkok, szankciók,
kémkedés, kulcscsaták GM-elbírálással, és a háborús pontszámtól függő békekötések.
A rutin (kutatás, gyártás, beruházás, kampány) és a segédfüggvények a scenario2-ből jönnek.
"""
import random

from belugyek import BELUGYEK
from harness2 import ORSZAGOK
from scenario2 import (BERUHAZAS, KUTATAS, aktiv, allamok, db, egyseg, fuggo_valasztasok, kassza,
                       kovetkezo_tech, partok, war_id)

RND = random.Random(1921)

# A valós eseményekhez kötött belügyek kimaradnak, a többi (gazdasági/belpolitikai) marad.
TORTENELMI_BELUGY = {
    "Menetelés Rómára", "A Ruhr-vidék megszállása", "Mukdeni incidens előkészítése", "Felhatalmazási törvény",
    "Vichy-rezsim", "Kölcsönbérleti törvény", "Az ipar keletre telepítése", "Kállay-féle hintapolitika",
    "Mussolini leváltása", "Totális háború", "Kapituláció és megszállás", "Népszavazás: köztársaság",
    "Azerbajdzsáni válság rendezése", "A polgárháború fordulópontja", "Izrael Állam megalakulása",
    "Szakítás a Kominformmal", "Az NSZK alaptörvénye és a márka", "Nagy tisztogatás a Vörös Hadseregben",
    "Általános mozgósítás",
}

# Alternatív ideológiai fordulatok: (kör, ország, ideológia)
REFORMOK = [
    (2, "SOV", "communism"), (3, "HUN", "authoritarian"), (4, "GER", "authoritarian"), (5, "ITA", "authoritarian"),
    (6, "POL", "fascism"), (7, "TUR", "authoritarian"), (9, "MEX", "communism"), (10, "JAP", "fascism"),
    (11, "FRA", "authoritarian"), (12, "ENG", "democracy"), (14, "GER", "fascism"), (15, "CHI", "communism"),
    (17, "YUG", "fascism"), (19, "HUN", "fascism"), (21, "ITA", "communism"), (23, "POL", "democracy"),
    (24, "FRA", "democracy"), (26, "GER", "democracy"), (27, "JAP", "authoritarian"), (28, "MEX", "democracy"),
]

# Hadüzenetek: kör -> [(támadó, védő, casus belli, név, behívott szövetségesek [(hívó, hívott)])]
HADUZENETEK = {
    1: [("SOV", "POL", "Ideológiai háború", "Vörös Visztula-hadjárat", [("POL", "FRA")]),
        ("GRE", "TUR", "Területi revízió", "Égei-tengeri háború", [])],
    3: [("HUN", "YUG", "Területi revízió", "Baranyai revíziós háború", [])],
    4: [("ITA", "GRE", "Határincidens", "Korfui háború", [("GRE", "ENG")])],
    6: [("JAP", "CHI", "Határincidens", "Sandongi háború", [])],
    7: [("TUR", "SYR", "Területi revízió", "Alexandrettei háború", [])],
    8: [("GER", "POL", "Területi revízió", "Sziléziai háború", [("POL", "FRA"), ("GER", "HUN")])],
    10: [("SOV", "PER", "Ideológiai háború", "Gilani hadjárat", [("PER", "ENG")])],
    12: [("ITA", "YUG", "Területi revízió", "Adriai háború", [("ITA", "HUN")])],
    14: [("SOV", "TUR", "Megelőző csapás", "Szorosháború", [("TUR", "GRE")])],
    15: [("JAP", "AST", "Megelőző csapás", "Korall-tengeri háború", [("AST", "ENG")])],
    17: [("GER", "FRA", "Megelőző csapás", "Rajnai háború", [("GER", "ITA"), ("FRA", "ENG")])],
    19: [("SOV", "CHI", "Ideológiai háború", "Mandzsúriai felszabadító háború", [])],
    20: [("USA", "MEX", "Határincidens", "Rio Grande-i intervenció", [])],
    21: [("GER", "SOV", "Ideológiai háború", "Keleti keresztes háború", [("GER", "HUN"), ("SOV", "YUG")])],
    22: [("JAP", "USA", "Megelőző csapás", "Csendes-óceáni háború", [("USA", "AST")])],
    24: [("SYR", "PAL", "Területi revízió", "Jordán-völgyi háború", [("SYR", "TUR")])],
    25: [("PRU", "MEX", "Ideológiai háború", "Andoki–mexikói tengeri háború", [])],
    26: [("POL", "SWE", "Határincidens", "Balti háború", [])],
}

FLOTTA = {"USA", "ENG", "JAP", "ITA", "FRA", "AST"}


def resztvevok(war_db_id):
    """[(tag, oldal)] egy háború játékos-résztvevőiről."""
    c = db()
    r = c.execute("select c.tag, p.side from war_participants p join countries c on c.id=p.country_id "
                  "where p.war_id=?", (war_db_id,)).fetchall()
    c.close()
    return [(t, s) for t, s in r if t in ORSZAGOK]


def haboru_adat(war_db_id):
    c = db()
    r = c.execute("select a.tag, d.tag, w.attacker_war_score, w.defender_war_score, w.started_round from wars w "
                  "join countries a on a.id=w.attacker_id join countries d on d.id=w.defender_id where w.id=?",
                  (war_db_id,)).fetchone()
    c.close()
    return r


def nyitott_kulcscsatak():
    c = db()
    r = c.execute("select o.id, o.war_id, s.name, a.tag, d.tag from state_occupations o "
                  "join states s on s.id=o.state_id join countries a on a.id=o.key_battle_attacker_id "
                  "join countries d on d.id=o.original_owner_id where o.is_key_battle=1").fetchall()
    c.close()
    return r


def aktiv_haboruk():
    c = db()
    r = c.execute("select id, name from wars where status='active' order by id").fetchall()
    c.close()
    return r


def szerzodes_id(a, b, tipus):
    c = db()
    r = c.execute("select t.id from treaties t join countries x on x.id=t.country_a_id join countries y on y.id=t.country_b_id "
                  "where t.is_active=1 and t.treaty_type=? and ((x.tag=? and y.tag=?) or (x.tag=? and y.tag=?)) "
                  "order by t.id desc limit 1", (tipus, a, b, b, a)).fetchone()
    c.close()
    return r[0] if r else None


def van_flotta(tag):
    c = db()
    r = c.execute("select coalesce(sum(u.active_count),0) from military_units u join countries c on c.id=u.country_id "
                  "where c.tag=? and u.unit_code in ('destroyer','cruiser','battleship','heavy_cruiser','submarine','carrier')",
                  (tag,)).fetchone()[0]
    c.close()
    return r > 0


FLOTTA_KULCS = {"u:destroyer", "u:cruiser", "u:battleship", "u:heavy_cruiser", "u:submarine", "u:carrier"}


def szabad_egysegek(tag):
    """A még csoportba nem osztott aktív alakulatok: [(kulcs, darab)]."""
    c = db()
    try:
        fogl = dict(c.execute("select e.kulcs, sum(e.darab) from hadseregcsoport_egysegek e join hadseregcsoportok h "
                              "on h.id=e.csoport_id join countries x on x.id=h.country_id where x.tag=? group by e.kulcs",
                              (tag,)).fetchall())
    except Exception:
        fogl = {}
    r = c.execute("select u.unit_code, u.active_count from military_units u join countries x on x.id=u.country_id "
                  "where x.tag=? and u.active_count>0", (tag,)).fetchall()
    c.close()
    return [(f"u:{k}", n - fogl.get(f"u:{k}", 0)) for k, n in r if n - fogl.get(f"u:{k}", 0) > 0]


def csoportjai(tag):
    """[(név, war_id, alakulatszám, flotta-e)] az ország hadseregcsoportjairól."""
    c = db()
    try:
        r = c.execute("select h.nev, h.war_id, coalesce(sum(e.darab),0), "
                      "sum(case when e.kulcs in ('u:destroyer','u:cruiser','u:battleship','u:heavy_cruiser','u:submarine','u:carrier') then 1 else 0 end) "
                      "from hadseregcsoportok h join countries x on x.id=h.country_id "
                      "left join hadseregcsoport_egysegek e on e.csoport_id=h.id where x.tag=? group by h.id", (tag,)).fetchall()
    except Exception:
        r = []
    c.close()
    return [(n, w, db_, bool(f)) for n, w, db_, f in r]


def hubérúr(tag):
    """Ha az ország báb/gyarmat, az ura tagje, különben None."""
    c = db()
    r = c.execute("select o.tag from countries c join countries o on o.id=c.overlord_id where c.tag=?", (tag,)).fetchone()
    c.close()
    return r[0] if r else None


_GEO = None


def hataros_allamok(ellenseg, sajat_tagek):
    """Az ellenség azon régiói, amelyek szárazföldön határosak a támadó oldal valamelyik régiójával."""
    global _GEO
    if _GEO is None:
        import json, os
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "map", "geo.json"), encoding="utf-8") as f:
            _GEO = {int(k): set(v[6]) for k, v in json.load(f)["states"].items()}
    c = db()
    sajat = {r[0] for r in c.execute(
        f"select s.hoi4_state_id from states s join countries c on c.id=s.country_id where c.tag in ({','.join('?' * len(sajat_tagek))})",
        tuple(sajat_tagek))}
    r = [n for n, h in c.execute("select s.name, s.hoi4_state_id from states s join countries c on c.id=s.country_id where c.tag=?", (ellenseg,))
         if _GEO.get(h, set()) & sajat]
    c.close()
    return r


def tengerparti(tag):
    c = db()
    r = [x[0] for x in c.execute("select distinct s.name from states s join countries c on c.id=s.country_id "
                                 "join provinces p on p.state_id=s.id where c.tag=? and p.coastal=1", (tag,))]
    c.close()
    return r


async def FORGATOKONYV(h, KOR, osszesito):
    run, kattint, jelez = h.run, h.kattint, h.jelez
    haboru_kezdet = {}  # háborúnév -> kör

    async def hadüzenet(tamado, vedo, cb, nev, szovetsegesek):
        ur = hubérúr(tamado)
        if ur:
            # báb nem üzenhet hadat: ha az ura játszott ország és nem maga a célpont, ő viszi a háborút
            if ur not in ORSZAGOK or ur == vedo or hubérúr(ur):
                await jelez("GM", f"⚠️ {nev} elmarad: {tamado} báb ({ur} alatt), ura nem viheti háborúba.")
                return
            szovetsegesek = [(ur if hv == tamado else hv, hd) for hv, hd in szovetsegesek if hd != ur]
            tamado = ur
        await run(tamado, "war declare", cel="diplo", target_tag=vedo, casus_belli=cb, war_name=nev)
        haboru_kezdet[nev] = KOR["n"]
        for hivo, hivott in szovetsegesek:
            await szovetseges(nev, hivo, hivott)

    async def szovetseges(nev, hivo, hivott):
        w = war_id(nev)
        if not w or w[1] != "active":
            return
        k = f"ally_{nev}_{hivott}"
        await run(hivo, "war call_ally", cel="diplo", view_kulcs=k, war_id=w[0], ally_tag=hivott)
        await kattint(hivott, k, "Belépés a háborúba")

    async def szerzodes(a, b, tipus, megj=None, elfogad=True):
        k = f"sz_{a}_{b}_{tipus}_{KOR['n']}"
        kw = {"country_tag": b, "treaty_type": tipus}
        if megj:
            kw["megjegyzes"] = megj
        await run(a, "diplomacia propose", cel="diplo", view_kulcs=k, **kw)
        await kattint(b, k, "Elfogad" if elfogad else "Elutasít")

    async def szervezet_meghiv(alapito, org, tagok, elutasito=()):
        for t in tagok:
            k = f"org_{org}_{t}"
            await run(alapito, "szervezet meghiv", cel="diplo", view_kulcs=k, org_tag=org, country_tag=t)
            await kattint(t, k, "Elutasítás" if t in elutasito else "Csatlakozás elfogadása")

    async def hatarozat(inditvany, org, tipus, cim, szavazok, cel_orszag=None, osszeg=0.0):
        k = f"hat_{org}_{tipus}_{KOR['n']}"
        kw = {"org_tag": org, "tipus": tipus, "cim": cim}
        if cel_orszag:
            kw["cel_orszag"] = cel_orszag
        if osszeg:
            kw["osszeg"] = osszeg
        await run(inditvany, "szervezet hatarozat", cel="diplo", view_kulcs=k, **kw)
        for t, gomb in szavazok:
            if k in h.viewk:
                v = h.viewk[k]
                await kattint(t, k, gomb)
                h.viewk[k] = v
        await kattint(inditvany, k, "Szavazás lezárása")

    async def kereskedelem(export, imp, ny, menny, ar, kor_db):
        k = f"tr_{export}_{imp}_{ny}_{KOR['n']}"
        await run(export, "trade offer", cel="diplo", view_kulcs=k, celorszag=imp, nyersanyag=ny,
                  mennyiseg_per_kor=menny, ar_per_kor=ar, futamido_kor=kor_db)
        await kattint(imp, k, "elfogadása")

    async def frontra(t, wid, nev):
        """Ahogy egy játékos tenné: ha nincs csoportja ezen a fronton, kiküldi a legnagyobb otthoni
        seregét (ha nincs ilyen, a szabad alakulatokból újat állít fel); a fronton lévő sereget
        feltölti a szabad szárazföldi alakulatokkal; a flottás országok a flottájukat is kiküldik."""
        cs = csoportjai(t)
        if not cs:
            return
        fronton = [x for x in cs if x[1] == wid]
        sereg = next((x for x in fronton if not x[3]), None)
        if not sereg:
            otthon = sorted([x for x in cs if x[1] is None and x[2] > 0 and not x[3]], key=lambda x: -x[2])
            if otthon:
                sereg = otthon[0]
            elif szabad_egysegek(t):
                uj = f"{nev[:30]} hadsereg"
                if all(x[0] != uj for x in cs):
                    await run(t, "hadseregcsoport letrehoz", nev=uj)
                sereg = (uj, None, 0, False)
            if sereg:
                for kulcs, db_ in szabad_egysegek(t):
                    if kulcs not in FLOTTA_KULCS:
                        await run(t, "hadseregcsoport beoszt", csoport=sereg[0], egyseg=kulcs, darab=db_)
                await run(t, "hadseregcsoport kikuld", csoport=sereg[0], haboru=wid)
        else:
            for kulcs, db_ in szabad_egysegek(t):
                if kulcs not in FLOTTA_KULCS:
                    await run(t, "hadseregcsoport beoszt", csoport=sereg[0], egyseg=kulcs, darab=db_)
        if t in FLOTTA and not any(x[3] for x in fronton):
            flotta = next((x for x in cs if x[3] and x[1] is None and x[2] > 0), None)
            if flotta:
                await run(t, "hadseregcsoport kikuld", csoport=flotta[0], haboru=wid)

    async def hadjarat(wid, nev):
        """Egy kör harcai egy háborúban: a támadó oldal játékosai 3x, a védők 2x támadnak."""
        r = resztvevok(wid)
        for t, _ in r:
            await frontra(t, wid, nev)
        oldalak = {"attacker": [t for t, s in r if s == "attacker"], "defender": [t for t, s in r if s == "defender"]}
        for oldal, db_tamadas in (("attacker", 3), ("defender", 2)):
            ellen = oldalak["defender" if oldal == "attacker" else "attacker"]
            for t in oldalak[oldal]:
                for _ in range(db_tamadas):
                    if not aktiv(nev):
                        return
                    ell = RND.choice(ellen) if ellen else None
                    if not ell:
                        break
                    taktika = RND.choice(["standard", "standard", "blitzkrieg", "attrition"])
                    celok = hataros_allamok(ell, oldalak[oldal])
                    if (not celok or (t in FLOTTA and RND.random() < 0.3)) and van_flotta(t):
                        partiak = tengerparti(ell)
                        if partiak:
                            celok, taktika = partiak, "amphibious"
                    if not celok:
                        break
                    await run(t, "war attack", cel="parancs", war_id=wid, target_state=RND.choice(celok), tactic=taktika)

    async def kulcscsatak():
        """Nyitott kulcscsaták: mindkét fél RP-t küld, a GM elbírálja."""
        for occ_id, wid, regio, tam, ved in nyitott_kulcscsatak():
            if tam in ORSZAGOK:
                await run(tam, "war battle_rp", cel="parancs", rp_order=f"Bekerítő hadművelet {regio} ellen, páncélos ékekkel és légi támogatással.")
            if ved in ORSZAGOK:
                await run(ved, "war battle_rp", cel="parancs", rp_order=f"Mélységi védelem {regio} körül, tartalékok ellenlökésre.")
            await run("GM", "war battle_inspect", battle_id=str(occ_id))
            await run("GM", "war resolve_battle", battle_id=str(occ_id),
                      attacker_rp_percent=float(RND.randint(-10, 25)), defender_rp_percent=float(RND.randint(-10, 25)),
                      gm_summary=f"Véres harcok {regio} térségében.")

    async def bekekotes(wid, nev):
        """A háborús pontszám alapján a vezető fél ajánl békét; ha nem megy át, a következő körben enyhébb feltétel."""
        adat = haboru_adat(wid)
        if not adat:
            return
        tam, ved, as_, ds, _ = adat
        nyero, veszto, pont = (tam, ved, as_ or 0) if (as_ or 0) >= (ds or 0) else (ved, tam, ds or 0)
        if nyero not in ORSZAGOK or veszto not in ORSZAGOK:
            await run("GM", "war force_peace", war_id=wid)
            return
        if pont >= 65 and RND.random() < 0.5:
            feltetel = "capitulation"
        elif pont >= 50:
            feltetel = RND.choice(["puppet", "reparations_and_occupied"])
        elif pont >= 25:
            feltetel = RND.choice(["reparations_and_occupied", "annex_occupied"])
        elif pont >= 8:
            feltetel = "annex_occupied"
        else:
            feltetel = "white_peace"
        k = f"beke_{nev}_{KOR['n']}"
        await run(nyero, "war offer_peace", cel="diplo", view_kulcs=k, war_id=wid, terms=feltetel,
                  megj=f"Háborús pontszám: {pont:.0f}")
        await kattint(veszto, k, "Békeszerződés aláírása")

    # =================== INDULÁS ===================
    KOR["n"] = 1
    for t in ORSZAGOK:
        extra = " *(A teszt ezt a csatornacsoportot **Franciaországként** használja.)*" if t == "FRA" else ""
        await jelez(t, "━━━━━━━━━━━━━━━━━━━━\n🧪 **ALTERNATÍV TESZTJÁTÉK 1921–1949** – "
                       f"{t} szimulált játékos, DB-másolaton, támadási várakozás nélkül.{extra}\n━━━━━━━━━━━━━━━━━━━━")
    await jelez("GM", "━━━━━━━━━━━━━━━━━━━━\n🧪 **ALTERNATÍV TESZTJÁTÉK 1921–1949** – 20 ország, 29 kör. Nem a valós "
                      "történelmet követi: sok háború, kulcscsaták, szankciók, szövetségi blokkok. A 60 perces támadási "
                      "várakozás a teszt idejére ki van kapcsolva.\n━━━━━━━━━━━━━━━━━━━━")
    await run("GM", "kor info")
    for t in ("GER", "POL"):
        await run("GM", "rp-gm unassign", country_tag=t, szobak_torlese=False, megj="A zipben lévő valódi kiosztás levétele a másolaton")
    for t in ORSZAGOK:
        await run("GM", "rp-gm assign", user=h.jatekos[t], country_tag=t)
    await osszesito(h, "Kiinduló állapot – 1921")

    for kor in range(1, 30):
        KOR["n"] = kor
        ev = 1920 + kor
        await jelez("GM", f"══════════ 📅 **{ev}** ({kor}. kör) ══════════")

        hadban = {t for wid, _ in aktiv_haboruk() for t, _ in resztvevok(wid)}

        # ---------- minden ország rutinja ----------
        for n, t in enumerate(ORSZAGOK):
            ag = KUTATAS.get(t, KUTATAS["default"])
            tk = kovetkezo_tech(t, ag[kor % len(ag)]) or kovetkezo_tech(t, ag[(kor + 1) % len(ag)])
            if tk:
                await run(t, "research start", technologia=tk)
            if (kor + n) % 2 == 1:
                pp = partok(t)
                tr, gdp = kassza(t)
                if pp and tr and tr > 0:
                    await run(t, "valasztas kampany", part=str(pp[0][0]), osszeg=max(1, int(min(tr * 0.02, gdp * 0.002))))
            if (kor + n) % 2 == 0 or t in hadban:
                tr, gdp = kassza(t)
                db_szam = max(1, min(12, int(gdp / 25e9)))
                if t in hadban:
                    db_szam = min(20, db_szam * 2)
                if tr and tr > 0:
                    await run(t, "military produce", unit=egyseg(t, ev), count=db_szam)
            if (kor + n) % 3 == 0:
                tr, gdp = kassza(t)
                if tr and tr > 0:
                    await run(t, "economy invest", celpont=BERUHAZAS[(kor + n) % len(BERUHAZAS)], osszeg=round(tr * 0.05, -6))
            if (kor + n) % 5 == 0:
                await run(t, "hirszerzes upgrade", cel="kem", branch=RND.choice(["intel", "counter_intel"]))
            if (kor + n) % 4 == 0:
                celpont = RND.choice([x for x in ORSZAGOK if x != t])
                await run(t, "hirszerzes spy", cel="kem", country_tag=celpont)
            if (kor + n) % 7 == 0:
                await run(t, "attekintes", cel="info")

        # ---------- ideológiák ----------
        for k, t, ideo in REFORMOK:
            if k == kor:
                await run(t, "belpolitika reform", ideologia=ideo)

        # ---------- belügyek ----------
        for b in BELUGYEK:
            if b["kor"] == kor and b["cim"] not in TORTENELMI_BELUGY:
                await h.belugy(b)

        # ---------- diplomácia és nagypolitika ----------
        if kor == 1:
            for t, ado in (("USA", 18), ("ENG", 30), ("GER", 20), ("SOV", 35), ("FRA", 28), ("ITA", 26), ("JAP", 24), ("SWE", 32)):
                await run(t, "economy tax", kulcs_szazalek=ado)
            await run("ENG", "szervezet alapit", cel="diplo", tag="NSZ", nev="Népszövetség", tipus="global", tagdij_szazalek=0.2)
            await szervezet_meghiv("ENG", "NSZ", ["FRA", "ITA", "JAP", "SWE", "GRE", "POL", "PER", "CHI", "YUG", "AST", "HUN", "TUR", "MEX", "PRU"],
                                   elutasito=("TUR",))
            await szerzodes("ENG", "FRA", "alliance", "Antant-szövetség")
            await szerzodes("POL", "FRA", "alliance", "Francia–lengyel szövetség")
            await kereskedelem("PER", "ENG", "oil", 10, 300_000_000, 10)
        if kor == 2:
            await run("FRA", "szervezet alapit", cel="diplo", tag="KISA", nev="Kisantant", tipus="military_alliance", tagdij_szazalek=0.5)
            await szervezet_meghiv("FRA", "KISA", ["YUG", "POL", "GRE"])
            await szerzodes("GER", "SOV", "economic_aid", "Rapallói gazdasági egyezmény")
            await szerzodes("HUN", "ITA", "alliance", "Római paktum")
            await szerzodes("TUR", "SOV", "non_aggression")
        if kor == 3:
            await szerzodes("USA", "JAP", "trade", "Washingtoni kereskedelmi egyezmény")
            await szerzodes("SWE", "ENG", "tech_pact")
            await szerzodes("YUG", "HUN", "non_aggression", "Belgrádi kísérlet", elfogad=False)
        if kor == 4:
            await hatarozat("ENG", "NSZ", "sanction", "Szankciók Olaszország ellen (Korfu)",
                            [("FRA", "Mellette"), ("SWE", "Mellette"), ("GRE", "Mellette"), ("HUN", "Ellene"),
                             ("JAP", "Tartózkodik"), ("POL", "Mellette")], cel_orszag="ITA")
            await run("GER", "economy monetary", muvelet="print", osszeg=20_000_000_000, megj="Inflációs finanszírozás")
        if kor == 5:
            await run("ITA", "szervezet kilep", org_tag="NSZ")
            await szerzodes("ITA", "GER", "alliance", "Brennerói paktum")
            await run("USA", "diplomacia transfer", cel="diplo", country_tag="GRE", amount=500_000_000, reason="Újjáépítési kölcsön")
        if kor == 6:
            await run("CHI", "szervezet hatarozat", cel="diplo", view_kulcs="nsz_chi", org_tag="NSZ", tipus="custom",
                      cim="Japán agresszió elítélése")
            for t, g in (("ENG", "Mellette"), ("FRA", "Mellette"), ("JAP", "Ellene"), ("SWE", "Mellette")):
                if "nsz_chi" in h.viewk:
                    v = h.viewk["nsz_chi"]
                    await kattint(t, "nsz_chi", g)
                    h.viewk["nsz_chi"] = v
            await kattint("CHI", "nsz_chi", "Szavazás lezárása")
            await run("JAP", "szervezet kilep", org_tag="NSZ")
        if kor == 7:
            nt = szerzodes_id("TUR", "SOV", "non_aggression")
            if nt:
                await run("TUR", "diplomacia cancel", cel="diplo", treaty_id=nt, megj="Ankara felmondja a szovjet paktumot")
            await szerzodes("TUR", "GRE", "non_aggression", "Ankarai kiegyezés")
        if kor == 8:
            await run("SOV", "economy system", uj_rendszer="planned")
            await kereskedelem("SWE", "GER", "steel", 15, 400_000_000, 8)
        if kor == 9:
            for t in ("USA", "GER", "ENG", "FRA", "AST", "POL", "MEX", "PRU"):
                await run("GM", "rp-gm modifier add", country_tag=t, modifier_type="GROWTH", value=-0.05,
                          name="Nagy gazdasági világválság", description="Tőzsdekrach, hitelösszeomlás", duration_rounds=3)
            await run("USA", "economy crisis")
        if kor == 10:
            await run("SOV", "szervezet alapit", cel="diplo", tag="VORS", nev="Vörös Szövetség", tipus="military_alliance", tagdij_szazalek=1)
            await szervezet_meghiv("SOV", "VORS", ["MEX", "CHI"], elutasito=("CHI",))
            await hatarozat("ENG", "NSZ", "sanction", "Szankciók a Szovjetunió ellen (Perzsia)",
                            [("FRA", "Mellette"), ("SWE", "Tartózkodik"), ("PER", "Mellette"), ("POL", "Mellette")], cel_orszag="SOV")
        if kor == 11:
            await run("GER", "szervezet alapit", cel="diplo", tag="KOZEP", nev="Közép-európai Blokk", tipus="military_alliance", tagdij_szazalek=1)
            await szervezet_meghiv("GER", "KOZEP", ["ITA", "HUN", "SWE"], elutasito=("SWE",))
            await szerzodes("JAP", "GER", "tech_pact", "Antikomintern tudományos paktum")
        if kor == 12:
            await hatarozat("FRA", "KISA", "military_aid", "Hadisegély Jugoszláviának", [("POL", "Mellette"), ("GRE", "Mellette")],
                            cel_orszag="YUG")
            await run("USA", "economy budget_set", infrastruktura=6, jolet=6, megj="New Deal költségvetés")
        if kor == 13:
            await szerzodes("ENG", "USA", "alliance", "Atlanti szövetség", elfogad=False)
            await szerzodes("ENG", "AST", "alliance", "Birodalmi védelmi szerződés")
            await run("GER", "economy budget_set", hadugy=12, infrastruktura=4)
        if kor == 14:
            await run("GER", "military doctrine", doctrine="mobile_warfare")
            await run("FRA", "military doctrine", doctrine="trench_defense")
            await run("SOV", "military doctrine", doctrine="mass_assault")
            await run("ENG", "military doctrine", doctrine="grand_fleet")
        if kor == 16:
            await run("GER", "military warplan", cel="kem", target_tag="FRA", codename="Rajnai terv")
            await run("ITA", "military rearm")
            await szerzodes("GER", "SOV", "non_aggression", "Ideiglenes fegyverszüneti paktum")
        if kor == 18:
            await hatarozat("ENG", "NSZ", "sanction", "Szankciók Németország ellen (Rajna)",
                            [("FRA", "Mellette"), ("SWE", "Ellene"), ("POL", "Mellette"), ("YUG", "Mellette"),
                             ("GRE", "Mellette"), ("HUN", "Ellene")], cel_orszag="GER")
            await run("USA", "diplomacia transfer", cel="diplo", country_tag="FRA", amount=4_000_000_000, reason="Hadikölcsön")
        if kor == 20:
            nt = szerzodes_id("GER", "SOV", "non_aggression")
            if nt:
                await run("GER", "diplomacia cancel", cel="diplo", treaty_id=nt, megj="Berlin felmondja a paktumot")
            await run("USA", "economy budget_set", hadugy=15)
        if kor == 21:
            await kereskedelem("USA", "ENG", "oil", 20, 500_000_000, 6)
            await run("USA", "diplomacia transfer", cel="diplo", country_tag="SOV", amount=5_000_000_000, reason="Hadianyag-segély")
            await szerzodes("ENG", "SOV", "alliance", "Londoni szövetség")
        if kor == 22:
            await run("USA", "economy debt", muvelet="borrow", osszeg=40_000_000_000, megj="Hadikötvények")
        if kor == 23:
            await run("USA", "szervezet alapit", cel="diplo", tag="SZOV", nev="Szövetséges Nemzetek", tipus="military_alliance", tagdij_szazalek=1)
            await szervezet_meghiv("USA", "SZOV", ["ENG", "AST", "FRA", "SOV", "CHI"])
        if kor == 25:
            await run("USA", "szervezet alapit", cel="diplo", tag="ENSZ", nev="Egyesült Nemzetek", tipus="global", tagdij_szazalek=0.3)
            await szervezet_meghiv("USA", "ENSZ", ["ENG", "SOV", "CHI", "FRA", "AST", "MEX", "TUR", "GRE", "PER", "SYR", "PRU", "POL", "YUG", "SWE"])
        if kor == 26:
            await hatarozat("USA", "ENSZ", "grant_funds", "Újjáépítési alap Görögországnak", [("ENG", "Mellette"), ("SOV", "Ellene"), ("FRA", "Mellette")],
                            cel_orszag="GRE", osszeg=1_000_000_000)
        if kor == 27:
            await szerzodes("USA", "GER", "economic_aid", "Újjáépítési terv")
            await szerzodes("USA", "ITA", "economic_aid", "Újjáépítési terv")
            await szerzodes("SOV", "YUG", "economic_aid", "Keleti segélyprogram")
        if kor == 28:
            await hatarozat("USA", "ENSZ", "sanction", "Szankciók a balti agresszor ellen", [("ENG", "Mellette"), ("SOV", "Mellette"), ("SWE", "Mellette")],
                            cel_orszag="POL")
        if kor == 29:
            await run("USA", "szervezet alapit", cel="diplo", tag="NATO", nev="Észak-atlanti Szerződés Szervezete", tipus="military_alliance", tagdij_szazalek=1)
            await szervezet_meghiv("USA", "NATO", ["ENG", "FRA", "ITA", "GER", "TUR"])

        # ---------- új háborúk ----------
        for tam, ved, cb, nev, szov in HADUZENETEK.get(kor, []):
            await hadüzenet(tam, ved, cb, nev, szov)
        if kor in (2, 5, 9, 13, 18, 23):
            await run("GM", "war status")

        # ---------- harcok, kulcscsaták, béke ----------
        for wid, nev in aktiv_haboruk():
            await hadjarat(wid, nev)
        await kulcscsatak()
        for wid, nev in aktiv_haboruk():
            kezd = haboru_kezdet.get(nev, kor)
            hossz = kor - kezd
            if hossz >= 2 and (hossz >= 4 or RND.random() < 0.45):
                await bekekotes(wid, nev)
            elif (hossz + wid) % 3 == 0:
                adat = haboru_adat(wid)
                if adat and adat[1] in ORSZAGOK:
                    await run(adat[1], "war status", cel="info", war_id=wid)
        # a nagyon elhúzódó háborúkat a GM lezárja
        for wid, nev in aktiv_haboruk():
            if kor - haboru_kezdet.get(nev, kor) >= 7:
                await run("GM", "war force_peace", war_id=wid)

        # ---------- választások ----------
        if kor == 4:
            await run("ENG", "valasztas elorehozott", megj="Háborús előrehozott választás")
        if kor == 6:
            await run("HUN", "valasztas part_alapitas", nev="Revíziós Front", ideologia="nac", rovidites="RF")
        if kor == 11:
            await run("GM", "valasztas gm_tamogatottsag", orszag="ENG", part="LAB", ertek=40.0, megj="Háborúellenes hullám")
        fv = fuggo_valasztasok()
        if fv:
            for i, tg in enumerate(fv):
                if i % 2 == 0:
                    await run("GM", "valasztas gm_jovahagy", orszag=tg)

        # ---------- GM körzárás ----------
        await run("GM", "kor close")
        await osszesito(h, f"{ev} vége – körösszesítő")
        if kor % 5 == 0:
            await run("GM", "ranglista", category="gdp")
            await run("GM", "military leaderboard")
            for t in ("GER", "FRA", "SOV", "ENG"):
                await run(t, "hadseregcsoport lista")

    # =================== ZÁRÁS ===================
    await run("GM", "war status")
    await run("GM", "world_overview")
    await run("GM", "ranglista", category="stability")
    for t in ORSZAGOK:
        await run(t, "attekintes", cel="info", megj="Záró állapot 1949")
    for t in ORSZAGOK:
        await jelez(t, "━━━━━━━━━━━━━━━━━━━━\n🏁 **ALTERNATÍV TESZTJÁTÉK VÉGE (1949)**\n━━━━━━━━━━━━━━━━━━━━")
    await jelez("GM", "━━━━━━━━━━━━━━━━━━━━\n🏁 **ALTERNATÍV TESZTJÁTÉK VÉGE (1949)**\n━━━━━━━━━━━━━━━━━━━━")

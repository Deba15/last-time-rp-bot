"""Tesztjáték 1921–1949 (29 kör, 1 kör = 1 év), 20 ország + GM, belügyekkel és a fő történelmi fordulópontokkal."""
import sqlite3

from belugyek import BELUGYEK
from harness2 import ORSZAGOK, KATEGORIA, csatorna_id

# --- Országprofilok ----------------------------------------------------------
NAGY = {"USA", "ENG", "GER", "SOV", "JAP", "FRA", "ITA"}
KUTATAS = {
    "default": ["industry_logistics", "economy_medicine", "infantry_weapons"],
    "GER": ["armor_mechanization", "aviation_radar", "industry_logistics", "rocketry_nuclear", "infantry_weapons"],
    "SOV": ["industry_logistics", "armor_mechanization", "infantry_weapons", "rocketry_nuclear"],
    "USA": ["industry_logistics", "aviation_radar", "naval_engineering", "rocketry_nuclear", "electronics_intel"],
    "ENG": ["aviation_radar", "naval_engineering", "electronics_intel", "industry_logistics"],
    "JAP": ["naval_engineering", "aviation_radar", "infantry_weapons", "industry_logistics"],
    "ITA": ["naval_engineering", "infantry_weapons", "aviation_radar"],
    "FRA": ["infantry_weapons", "armor_mechanization", "industry_logistics"],
    "SWE": ["economy_medicine", "industry_logistics", "electronics_intel"],
}
FLOTTA = {"USA", "ENG", "JAP", "ITA", "FRA"}
BERUHAZAS = ["infrastructure", "sector:industry", "literacy", "sector:energy", "technology", "sector:agriculture"]

# Ideológiai fordulatok: (kör, ország, ideológia)
REFORMOK = [
    (2, "SOV", "communism"), (3, "ITA", "fascism"), (3, "HUN", "authoritarian"), (3, "TUR", "authoritarian"),
    (5, "PER", "authoritarian"), (6, "POL", "authoritarian"), (8, "CHI", "authoritarian"), (9, "YUG", "authoritarian"),
    (12, "JAP", "authoritarian"), (13, "GER", "fascism"), (16, "GRE", "authoritarian"), (20, "FRA", "authoritarian"),
    (25, "FRA", "democracy"), (25, "YUG", "communism"), (26, "ITA", "democracy"), (27, "JAP", "democracy"),
    (27, "POL", "communism"), (29, "HUN", "communism"), (29, "GER", "democracy"), (29, "CHI", "communism"),
]


def db():
    return sqlite3.connect("game.db")


def allamok(tag):
    c = db()
    r = [x[0] for x in c.execute("select s.name from states s join countries c on c.id=s.country_id where c.tag=? order by s.id", (tag,))]
    c.close()
    return r


def kassza(tag):
    c = db()
    r = c.execute("select treasury, gdp from countries where tag=?", (tag,)).fetchone()
    c.close()
    return r


def war_id(nev):
    c = db()
    r = c.execute("select id, status from wars where name=? order by id desc limit 1", (nev,)).fetchone()
    c.close()
    return r


def aktiv(nev):
    r = war_id(nev)
    return r is not None and r[1] == "active"


def kovetkezo_tech(tag, ag):
    """Az ág legkorábbi évszámú, most kutatható technológiája (ami még nem kész és nem fut)."""
    from simulation.tech_tree import TECHS, available
    c = db()
    cid = c.execute("select id from countries where tag=?", (tag,)).fetchone()[0]
    have = {r[0] for r in c.execute("select tech_key from researched_techs where country_id=?", (cid,))}
    futo = {r[0] for r in c.execute("select tech_key from tech_projects where country_id=?", (cid,))}
    for t in sorted(available(have, ag), key=lambda t: t["year"]):
        if t["key"] not in futo:
            return t["key"]
    return None


def partok(tag):
    c = db()
    return [r for r in c.execute("select p.id, p.short from political_parties p join countries c on c.id=p.country_id "
                                 "where c.tag=? and not p.is_banned order by p.support desc", (tag,))]


def fuggo_valasztasok():
    c = db()
    return [r[0] for r in c.execute("select c.tag from elections e join countries c on c.id=e.country_id "
                                    "where e.status='jóváhagyásra vár'")]


def egyseg(tag, ev):
    if tag in FLOTTA and ev % 4 == 0:
        return "destroyer" if ev < 1938 else "cruiser"
    if ev < 1928:
        return "infantry"
    if ev < 1934:
        return ["infantry", "field_artillery"][ev % 2]
    if ev < 1939:
        return ["infantry", "light_armor", "fighter", "anti_tank"][ev % 4]
    return ["infantry", "medium_armor", "fighter", "cas", "heavy_artillery"][ev % 5]


class Haboru:
    def __init__(self, nev, tamado, vedo, kezd):
        self.nev, self.tamado, self.vedo, self.kezd = nev, tamado, vedo, kezd
        self.i = 0


async def FORGATOKONYV(h, KOR, osszesito):
    run, kattint, jelez = h.run, h.kattint, h.jelez
    haboruk = {}

    async def hadjarat(hb, tamadok, vedok):
        """Egy kör harcai: minden támadó 2x, a fő védő 1x támad."""
        w = war_id(hb.nev)
        if not w or w[1] != "active":
            return
        for t in tamadok:
            celok = allamok(vedok[0])
            for _ in range(2):
                if not celok:
                    break
                cel = celok[hb.i % len(celok)]
                hb.i += 1
                await run(t, "war attack", cel="parancs", war_id=w[0], target_state=cel,
                          tactic="blitzkrieg" if t == "GER" else "standard")
        celok = allamok(tamadok[0])
        if celok:
            await run(vedok[0], "war attack", war_id=w[0], target_state=celok[hb.i % len(celok)], tactic="attrition")
            hb.i += 1

    async def hadüzenet(tamado, vedo, cb, nev):
        await run(tamado, "war declare", cel="diplo", target_tag=vedo, casus_belli=cb, war_name=nev)
        haboruk[nev] = Haboru(nev, tamado, vedo, KOR["n"])

    async def beke(nev, ajanlo, elfogado, feltetel):
        w = war_id(nev)
        if not w or w[1] != "active":
            return
        k = f"beke_{nev}"
        await run(ajanlo, "war offer_peace", cel="diplo", view_kulcs=k, war_id=w[0], terms=feltetel)
        await kattint(elfogado, k, "Békeszerződés aláírása")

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

    async def szervezet_meghiv(alapito, org, tagok):
        for t in tagok:
            k = f"org_{org}_{t}"
            await run(alapito, "szervezet meghiv", cel="diplo", view_kulcs=k, org_tag=org, country_tag=t)
            await kattint(t, k, "Csatlakozás elfogadása")

    async def kereskedelem(export, imp, ny, menny, ar, kor_db):
        k = f"tr_{export}_{imp}_{ny}_{KOR['n']}"
        await run(export, "trade offer", cel="diplo", view_kulcs=k, celorszag=imp, nyersanyag=ny,
                  mennyiseg_per_kor=menny, ar_per_kor=ar, futamido_kor=kor_db)
        await kattint(imp, k, "elfogadása")

    # =================== INDULÁS ===================
    KOR["n"] = 1
    for t in ORSZAGOK:
        extra = " *(A teszt ezt a csatornacsoportot **Franciaországként** használja.)*" if t == "FRA" else ""
        await jelez(t, f"━━━━━━━━━━━━━━━━━━━━\n🧪 **HOSSZÚ TESZTJÁTÉK 1921–1949** – {t} szimulált játékos, DB-másolaton.{extra}\n━━━━━━━━━━━━━━━━━━━━")
    await jelez("GM", "━━━━━━━━━━━━━━━━━━━━\n🧪 **HOSSZÚ TESZTJÁTÉK 1921–1949** – 20 ország, 29 kör, belügyekkel. "
                      "Az USA kimenete is ebben a csatornában jelenik meg (a teszt-szerveren nincs USA-csatorna).\n━━━━━━━━━━━━━━━━━━━━")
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

        # ---------- minden ország rutinja ----------
        for n, t in enumerate(ORSZAGOK):
            ag = KUTATAS.get(t, KUTATAS["default"])
            tk = kovetkezo_tech(t, ag[kor % len(ag)]) or kovetkezo_tech(t, ag[(kor + 1) % len(ag)])
            if tk:
                await run(t, "research start", technologia=tk)
            # választás: a kormánypárt kampánya minden második évben
            if (kor + n) % 2 == 1:
                pp = partok(t)
                if pp:
                    tr, gdp = kassza(t)
                    if tr and tr > 0:
                        await run(t, "valasztas kampany", part=str(pp[0][0]), osszeg=max(1, int(min(tr * 0.02, gdp * 0.002))))
            if (kor + n) % 2 == 0:
                tr, gdp = kassza(t)
                db_szam = max(1, min(20, int(gdp / 15e9)))
                if any(t in (hb.tamado, hb.vedo) for hb in haboruk.values() if aktiv(hb.nev)):
                    db_szam = min(30, db_szam * 2)
                await run(t, "military produce", unit=egyseg(t, ev), count=db_szam)
            if (kor + n) % 3 == 0:
                tr, gdp = kassza(t)
                if tr and tr > 0:
                    await run(t, "economy invest", celpont=BERUHAZAS[(kor + n) % len(BERUHAZAS)], osszeg=round(tr * 0.05, -6))
            if (kor + n) % 6 == 0:
                await run(t, "attekintes", cel="info")

        # ---------- ideológiák ----------
        for k, t, ideo in REFORMOK:
            if k == kor:
                await run(t, "belpolitika reform", ideologia=ideo)

        # ---------- belügyek ----------
        for b in BELUGYEK:
            if b["kor"] == kor:
                await h.belugy(b)

        # ---------- történelmi események ----------
        if kor == 1:
            for t, ado in (("USA", 18), ("ENG", 30), ("GER", 20), ("SOV", 35), ("FRA", 28), ("ITA", 26), ("JAP", 24), ("SWE", 32)):
                await run(t, "economy tax", kulcs_szazalek=ado)
            await run("GER", "economy monetary", muvelet="print", osszeg=20_000_000_000, megj="Weimari bankóprés")
            await run("ENG", "szervezet alapit", cel="diplo", tag="NSZ", nev="Népszövetség", tipus="global", tagdij_szazalek=0.2)
            await szervezet_meghiv("ENG", "NSZ", ["FRA", "ITA", "JAP", "SWE", "GRE", "POL", "PER", "CHI", "YUG", "AST", "HUN"])
            await szerzodes("ENG", "FRA", "alliance", "Antant-szövetség megerősítése")
            await hadüzenet("GRE", "TUR", "Területi revízió", "Görög–török háború")
            await kereskedelem("PER", "ENG", "oil", 10, 300_000_000, 10)
        if kor == 2:
            await run("GER", "economy monetary", muvelet="print", osszeg=50_000_000_000, megj="A hiperinfláció csúcsa")
            await run("GER", "economy crisis")
            await szerzodes("GER", "SOV", "economic_aid", "Rapallói szerződés")
            await beke("Görög–török háború", "TUR", "GRE", "annex_occupied")
        if kor == 3:
            await run("GM", "rp-gm event", country_tag="GER", description="A francia–belga csapatok megszállják a Ruhr-vidéket")
            await run("GM", "economy impose_reparations", payer_tag="GER", receiver_tag="FRA", total_amount=30_000_000_000, rounds=10, war_name="Versailles-i jóvátétel")
            await run("GER", "economy reparations")
        if kor == 5:
            await run("GER", "economy debt", muvelet="borrow", osszeg=5_000_000_000, megj="Dawes-kölcsön")
            await run("USA", "trade market")
        if kor == 8:
            await run("SOV", "economy system", uj_rendszer="planned")
            await szerzodes("SWE", "GER", "trade")
        if kor == 9:
            for t in ("USA", "GER", "ENG", "FRA", "AST", "POL", "MEX", "PRU"):
                await run("GM", "rp-gm modifier add", country_tag=t, modifier_type="GROWTH", value=-0.06,
                          name="Nagy gazdasági világválság", description="Tőzsdekrach, hitelösszeomlás", duration_rounds=4)
            await run("USA", "economy crisis")
            await run("GM", "ranglista", category="gdp_growth_rate")
        if kor == 10:
            for t in ("GER", "AST", "HUN", "POL"):
                await run(t, "economy debt", muvelet="borrow", osszeg=round(kassza(t)[1] * 0.05, -6))
        if kor == 11:
            await hadüzenet("JAP", "CHI", "Határincidens", "Mandzsúriai incidens")
        if kor == 12:
            await beke("Mandzsúriai incidens", "JAP", "CHI", "annex_occupied")
        if kor == 13:
            await run("GER", "szervezet kilep", org_tag="NSZ")
            await run("JAP", "szervezet kilep", org_tag="NSZ")
            await run("USA", "economy budget_set", infrastruktura=6, jolet=6, megj="New Deal költségvetés")
        if kor == 14:
            await run("GER", "economy budget_set", hadugy=10, infrastruktura=4)
            await kereskedelem("SWE", "GER", "steel", 15, 400_000_000, 8)
        if kor == 16:
            await run("GER", "military doctrine", doctrine="mobile_warfare")
            await run("FRA", "military doctrine", doctrine="trench_defense")
            await run("SOV", "military doctrine", doctrine="mass_assault")
            await run("ENG", "military doctrine", doctrine="grand_fleet")
            await run("ITA", "szervezet kilep", org_tag="NSZ")
        if kor == 17:
            await hadüzenet("JAP", "CHI", "Megelőző csapás", "Második kínai–japán háború")
            await run("JAP", "economy system", uj_rendszer="planned")
            await run("SOV", "hirszerzes spy", cel="kem", country_tag="GER")
        if kor == 18:
            await run("GER", "economy budget_set", hadugy=18)
            await run("ENG", "economy budget_set", hadugy=8)
            await run("GER", "military warplan", cel="kem", target_tag="POL", codename="Fall Weiss")
            await run("ENG", "hirszerzes spy", cel="kem", country_tag="GER")
            await run("USA", "economy tax", kulcs_szazalek=24)
        if kor == 19:
            await szerzodes("GER", "SOV", "non_aggression", "Molotov–Ribbentrop-paktum (titkos záradékkal)")
            await szerzodes("ENG", "POL", "alliance", "Brit garancia Lengyelországnak")
            await run("GM", "military battle_sim", attacker_tag="GER", defender_tag="POL", terrain="plains")
            await hadüzenet("GER", "POL", "Határincidens", "Lengyel hadjárat")
            await szovetseges("Lengyel hadjárat", "POL", "ENG")
            await szovetseges("Lengyel hadjárat", "POL", "FRA")
            await hadüzenet("SOV", "POL", "Területi revízió", "Szovjet bevonulás Lengyelországba")
            await run("GM", "war status")
        if kor == 20:
            await beke("Lengyel hadjárat", "GER", "POL", "annex_occupied")
            await beke("Szovjet bevonulás Lengyelországba", "SOV", "POL", "annex_occupied")
            await hadüzenet("GER", "FRA", "Megelőző csapás", "Nyugati hadjárat")
            await run("GER", "szervezet alapit", cel="diplo", tag="TENG", nev="Tengelyhatalmak", tipus="military_alliance", tagdij_szazalek=1)
            await szervezet_meghiv("GER", "TENG", ["ITA", "JAP", "HUN"])
            await hadüzenet("ITA", "GRE", "Területi revízió", "Görög–olasz háború")
            await szovetseges("Görög–olasz háború", "GRE", "ENG")
        if kor == 21:
            await beke("Nyugati hadjárat", "GER", "FRA", "annex_occupied")
            await hadüzenet("ENG", "GER", "Ideológiai háború", "Brit–német háború")
            await hadüzenet("GER", "SOV", "Ideológiai háború", "Barbarossa")
            await szovetseges("Barbarossa", "GER", "HUN")
            await szovetseges("Barbarossa", "GER", "ITA")
            await szerzodes("SOV", "JAP", "non_aggression", "Szovjet–japán semlegességi egyezmény")
            await kereskedelem("USA", "ENG", "oil", 20, 500_000_000, 6)
            await run("USA", "diplomacia transfer", cel="diplo", country_tag="ENG", amount=10_000_000_000, reason="Kölcsönbérlet")
            await run("USA", "diplomacia transfer", cel="diplo", country_tag="SOV", amount=5_000_000_000, reason="Kölcsönbérlet")
            await hadüzenet("JAP", "USA", "Megelőző csapás", "Csendes-óceáni háború")
            await szovetseges("Brit–német háború", "ENG", "USA")
            await run("USA", "economy budget_set", hadugy=20)
            await run("USA", "economy debt", muvelet="borrow", osszeg=50_000_000_000, megj="Hadikötvények")
        if kor == 23:
            await beke("Görög–olasz háború", "ITA", "GRE", "white_peace")
        if kor == 25:
            await beke("Barbarossa", "SOV", "GER", "annex_occupied")
            await beke("Brit–német háború", "ENG", "GER", "white_peace")
            await beke("Csendes-óceáni háború", "USA", "JAP", "annex_occupied")
            await beke("Második kínai–japán háború", "CHI", "JAP", "white_peace")
            await run("GM", "economy impose_reparations", payer_tag="GER", receiver_tag="SOV", total_amount=10_000_000_000, rounds=5, war_name="Potsdami jóvátétel")
            await run("GM", "economy impose_reparations", payer_tag="HUN", receiver_tag="SOV", total_amount=300_000_000, rounds=6, war_name="Párizsi béke")
            await run("HUN", "economy monetary", muvelet="print", osszeg=5_000_000_000, megj="Pengő-hiperinfláció")
            await run("USA", "szervezet alapit", cel="diplo", tag="ENSZ", nev="Egyesült Nemzetek", tipus="global", tagdij_szazalek=0.3)
            await szervezet_meghiv("USA", "ENSZ", ["ENG", "SOV", "CHI", "FRA", "AST", "MEX", "TUR", "GRE", "PER", "SYR", "PRU", "POL", "YUG"])
        if kor == 26:
            await run("HUN", "economy monetary", muvelet="reform", megj="Forint")
            await run("GER", "economy reparations")
        if kor == 27:
            await run("SOV", "szervezet alapit", cel="diplo", tag="KOMI", nev="Kominform", tipus="economic_union", tagdij_szazalek=0.5)
            await szervezet_meghiv("SOV", "KOMI", ["YUG", "POL", "HUN"])
            await run("USA", "diplomacia propose", cel="diplo", view_kulcs="marshall_ita", country_tag="ITA", treaty_type="economic_aid", megjegyzes="Marshall-terv")
            await kattint("ITA", "marshall_ita", "Elfogad")
            await szerzodes("USA", "FRA", "economic_aid", "Marshall-terv")
            await szerzodes("USA", "GRE", "economic_aid", "Truman-doktrína")
            await szerzodes("USA", "TUR", "economic_aid", "Truman-doktrína")
        if kor == 28:
            await run("SOV", "szervezet hatarozat", cel="diplo", view_kulcs="komi_kick", org_tag="KOMI", tipus="kick_member",
                      cim="Jugoszlávia kizárása", cel_orszag="YUG")
            for t, gomb in (("POL", "Mellette"), ("HUN", "Mellette"), ("YUG", "Ellene")):
                if "komi_kick" in h.viewk:
                    v = h.viewk["komi_kick"]
                    await kattint(t, "komi_kick", gomb)
                    h.viewk["komi_kick"] = v
            await kattint("SOV", "komi_kick", "Szavazás lezárása")
            await hadüzenet("SYR", "PAL", "Területi revízió", "Arab–izraeli háború")
        if kor == 29:
            await beke("Arab–izraeli háború", "SYR", "PAL", "white_peace")
            await run("USA", "szervezet alapit", cel="diplo", tag="NATO", nev="Észak-atlanti Szerződés Szervezete", tipus="military_alliance", tagdij_szazalek=1)
            await szervezet_meghiv("USA", "NATO", ["ENG", "FRA", "ITA"])
            await run("SOV", "military produce", unit="bomber", count=5, megj="Az első szovjet atombomba-hordozók")
            await run("SOV", "research status")

        # ---------- háborúk ----------
        for nev, hb in list(haboruk.items()):
            if hb.kezd == kor and nev in ("Lengyel hadjárat", "Barbarossa", "Brit–német háború", "Csendes-óceáni háború"):
                pass
            if aktiv(nev):
                tamadok = [hb.tamado] + (["HUN", "ITA"] if nev == "Barbarossa" else [])
                await hadjarat(hb, tamadok, [hb.vedo])
                if nev == "Brit–német háború" and kor >= 22:
                    await hadjarat(hb, ["USA"], ["GER"])
                if (kor - hb.kezd) % 3 == 0:
                    w = war_id(nev)
                    await run(hb.vedo, "war status", cel="info", war_id=w[0])

        # ---------- választások ----------
        if kor == 1:
            await run("HUN", "valasztas info", cel="info")
            await run("SOV", "valasztas info", cel="info", orszag="SOV")
        if kor == 4:
            await run("ENG", "valasztas elorehozott", megj="Előrehozott választás Nagy-Britanniában")
        if kor == 5:
            await run("HUN", "valasztas part_alapitas", nev="Nemzeti Radikális Párt", ideologia="nac", rovidites="NRP")
        if kor == 8:
            await run("SWE", "valasztas part_alapitas", nev="Svéd Agrárszövetség", ideologia="agrar")
            await run("GER", "valasztas part_alapitas", nev="Szovjetbarát tömb", ideologia="komm", megj="Nem demokratikus államban is lehet?")
        if kor == 14:
            await run("SOV", "valasztas part_alapitas", nev="Ellenzéki Blokk", ideologia="lib", megj="Kommunista államban tiltott kell legyen")
        if kor == 10:
            await run("GM", "valasztas gm_tamogatottsag", orszag="GER", part="NSDAP", ertek=18.0, megj="Válság: az NSDAP megugrik")
        fv = fuggo_valasztasok()
        if fv:
            await run("GM", "valasztas gm_varolista", cel="info")
            for i, tg in enumerate(fv):
                if i % 2 == 0:  # a felét a GM hagyja jóvá, a többit a bot hirdeti ki körzáráskor
                    await run("GM", "valasztas gm_jovahagy", orszag=tg)
            await run("GM", "valasztas eredmenyek", cel="info", orszag=fv[0])

        # ---------- GM körzárás ----------
        await run("GM", "kor close")
        await osszesito(h, f"{ev} vége – körösszesítő")
        if kor % 5 == 0:
            await run("GM", "ranglista", category="gdp")
            await run("GM", "military leaderboard")
            await run("GM", "belpolitika varolista")

    # =================== ZÁRÁS ===================
    await run("GM", "world_overview")
    await run("GM", "ranglista", category="stability")
    await run("GM", "ranglista", category="technology_level")
    for t in ORSZAGOK:
        await run(t, "attekintes", cel="info", megj="Záró állapot 1949")
    for t in ORSZAGOK:
        await jelez(t, "━━━━━━━━━━━━━━━━━━━━\n🏁 **TESZTJÁTÉK VÉGE (1949)**\n━━━━━━━━━━━━━━━━━━━━")
    await jelez("GM", "━━━━━━━━━━━━━━━━━━━━\n🏁 **TESZTJÁTÉK VÉGE (1949)**\n━━━━━━━━━━━━━━━━━━━━")

"""1921-es kezdőállapot: határok, lakosság, GDP és nyersanyagok (szénnel).

Használat (a bot álljon le előtte):
    python -X utf8 tools/vilag_1921.py game.db [további.db ...]

Mit csinál:
  1. Határok: a HOI4 1936/39-es birtoklást 1921-esre állítja (Lengyelország vissza,
     Mandzsúria Kínához, Burma Brit-Indiához, Fülöp-szigetek az USA-hoz, görög
     megszállási zóna Kis-Ázsiában, japán Csingtao és Észak-Szahalin, stb.).
  2. Lakosság: valós 1921-es népesség országonként; a régiók között a régi
     (kategória szerinti) súlyok tompított arányában oszlik el, birodalmaknál
     anyaország / gyarmat külön.
  3. GDP: népesség × 1921-es egy főre jutó GDP (Maddison, 1990-es $) × K.
     K úgy van választva, hogy az USA GDP-je nagyjából a régi maradjon.
     Kincstár és adósság a GDP-vel arányosan skálázódik, a szektorok összege = GDP.
  4. Nyersanyagok: ahol a HOI4 alapjátékban több van, mint az adatbázisban,
     pótolja; a szenet (coal) új oszlopként hozzáadja.
"""
import glob
import os
import re
import sqlite3
import sys

K = 0.55
WEIGHT_EXP = 0.5  # a kategória-súlyok tompítása (megalopolisz vs. vidék)
HOI4_STATES = "C:/Program Files (x86)/Steam/steamapps/common/Hearts of Iron IV/history/states"
RES = ["steel", "oil", "aluminium", "rubber", "tungsten", "chromium", "coal"]

# ---------------------------------------------------------------- határok
POL_STATES = [10, 86, 87, 88, 89, 90, 91, 92, 93, 94, 95, 96, 97, 98, 762, 807, 784]
MOVES = {
    "POL": POL_STATES,
    "CHI": "MAN MEN PRC".split() + [609],          # Mandzsúria, Belső-Mongólia, Shaanbei, Kelet-Hebei
    "JAP": [743, 655],                              # Csingtao (1922-ig), Észak-Szahalin (1925-ig)
    "GRE": [339, 340, 341],                         # Szmirna, Bursza, Kelet-Trákia (görög megszállás)
    "ENG": [844],                                   # Jubaland csak 1925-ben lett olasz
    "RAJ": ["BRM"],                                 # Burma 1937-ig Brit-India része
    "USA": ["PHI"],                                 # Fülöp-szigetek amerikai terület
}
RENAME = {
    "SPR": "Spain", "PER": "Persia", "AFA": "Aussa", "GXC": "Guangxi", "INS": "Dutch East Indies",
    "MAL": "British Malaya", "PRU": "Peru", "SHX": "Shanxi", "SIK": "Sinkiang",
    "TAN": "Tannu Tuva", "URG": "Uruguay", "XSM": "Ma Clique",
}

# ---------------------------------------------------------------- népesség, GDP/fő
# tag: [(szelektor, népesség millióban, GDP/fő)], szelektor: "rest", kontinens (int),
# vagy halmaz (HOI4 state ID-k vagy régiónevek)
KOREA = {525, 527, 1028, 1029, 1030, 1031}
PACIFIC_JAP = {633, 645, 646, 647, 648, 684}
BURMA = {288, 640, 993, 994, 995, 996, 997, 998, 999}
PHIL = {327, 623, 624, 625, 626, 627, 628, 1025, 1026, 1027}
SPEC = {
    "ENG": [(1, 44.3, 4450), (5, 55.8, 650), (7, 0.8, 700), (6, 6.2, 900), (3, 2.2, 1200), (2, 0.27, 2000), (4, 0.15, 800)],
    "FRA": [(1, 39.2, 3300), (5, 36.0, 650), (6, 20.0, 800), (3, 0.6, 1200), (2, 0.004, 2000), (4, 0.1, 1000)],
    "USA": [(PHIL, 10.5, 1100), (2, 106.0, 5300), (3, 1.32, 1100), ("rest", 0.3, 2500)],
    "JAP": [(KOREA, 17.3, 900), ({524}, 3.7, 1100), ({745}, 0.9, 1200), ({743}, 0.4, 900),
            (PACIFIC_JAP, 0.05, 800), ("rest", 56.9, 1650)],
    "ITA": [(1, 38.5, 2550), ("rest", 2.2, 500)],
    "BEL": [(1, 7.47, 3900), ("rest", 12.5, 450)],
    "POR": [(1, 6.03, 1250), (6, 1.0, 700), ("rest", 7.0, 450)],
    "SPR": [(1, 21.3, 2150), ("rest", 1.4, 900)],
    "HOL": [(1, 6.87, 4100), ("rest", 0.17, 1500)],
    "DEN": [(1, 3.29, 3800), ("rest", 0.014, 800)],
    "AST": [({"Papua", "New Guinea", "Bismarck", "Bougainville", "Nauru"}, 0.7, 400), ("rest", 5.45, 4300)],
    "NZL": [(4, 1.27, 4600), ("rest", 0.04, 800)],
    "RAJ": [(BURMA, 13.2, 650), (7, 0.8, 500), ("rest", 305.7, 530)],
    "SAF": [("rest", 7.1, 1500)],
    "INS": [("rest", 49.4, 900)], "MAL": [("rest", 3.4, 1200)],
    "CHI": [("rest", 390.0, 550)], "SHX": [("rest", 13.5, 550)], "GXC": [("rest", 44.0, 560)],
    "YUN": [("rest", 11.0, 500)], "SIK": [("rest", 2.5, 450)], "XSM": [("rest", 6.5, 450)],
    "TIB": [("rest", 3.0, 450)], "MON": [("rest", 0.65, 500)], "TAN": [("rest", 0.06, 450)],
    "SOV": [("rest", 134.0, 850)],
}
SIMPLE = {
    # Európa
    "GER": (61.4, 3050), "POL": (27.2, 1550), "AUS": (6.53, 2400), "HUN": (7.99, 1800),
    "CZE": (13.6, 2300), "YUG": (12.0, 950), "ROM": (15.5, 1000), "BUL": (4.85, 1000),
    "GRE": (8.0, 1500), "ALB": (0.81, 650), "TUR": (11.0, 900), "SWI": (3.88, 4300),
    "LUX": (0.26, 3500), "NOR": (2.65, 2900), "SWE": (5.95, 3000), "FIN": (3.36, 1900),
    "EST": (1.11, 1800), "LAT": (1.6, 1800), "LIT": (2.1, 1300), "IRE": (3.1, 2400),
    "ICE": (0.094, 2800),
    # Közel-Kelet, Ázsia, Afrika
    "PER": (10.0, 800), "AFG": (6.5, 600), "IRQ": (2.85, 800), "SYR": (2.0, 900),
    "LEB": (0.62, 1200), "PAL": (0.76, 1000), "JOR": (0.23, 600), "SAU": (2.5, 500),
    "YEM": (3.0, 500), "OMA": (0.5, 550), "KUW": (0.05, 700), "SIA": (9.2, 800),
    "NEP": (5.6, 500), "BHU": (0.3, 450), "ETH": (9.0, 400), "AFA": (0.1, 350), "LIB": (1.0, 500),
    # Amerika
    "CAN": (8.79, 4000), "MEX": (14.3, 1550), "CUB": (3.0, 1700), "DOM": (0.9, 800),
    "HAI": (2.0, 650), "GUA": (1.9, 900), "HON": (0.78, 900), "ELS": (1.2, 900),
    "NIC": (0.64, 900), "COS": (0.47, 1300), "PAN": (0.45, 1200), "COL": (6.0, 1100),
    "VEN": (2.4, 1000), "ECU": (1.9, 900), "PRU": (5.0, 1100), "BOL": (2.0, 900),
    "CHL": (3.75, 2500), "ARG": (8.9, 3400), "URG": (1.6, 3000), "PAR": (0.75, 900),
    "BRA": (30.6, 750),
}
for _t, (_p, _pc) in SIMPLE.items():
    SPEC[_t] = [("rest", _p, _pc)]

CAT_POP = {
    "megalopolis": 15_000_000, "metropolis": 8_000_000, "large_city": 5_000_000, "city": 1_500_000,
    "large_town": 500_000, "town": 200_000, "large_island": 150_000, "small_island": 30_000,
    "tiny_island": 5_000, "pastoral": 100_000, "rural": 50_000, "enclave": 25_000, "wasteland": 2_000,
}


def hoi4_resources():
    out = {}
    for f in glob.glob(HOI4_STATES + "/*.txt"):
        t = open(f, encoding="utf-8-sig", errors="ignore").read()
        m = re.search(r"\bid\s*=\s*(\d+)", t)
        rm = re.search(r"resources\s*=\s*\{([^}]*)\}", t)
        if m and rm:
            out[int(m.group(1))] = {k: float(v) for k, v in re.findall(r"(\w+)\s*=\s*([\d.]+)", rm.group(1))}
    return out


def apply(db_path, hoi_res):
    c = sqlite3.connect(db_path)
    cur = c.cursor()
    tag_id = {t: i for t, i in cur.execute("select tag, id from countries")}
    log = []

    # 1. határok
    for dest, items in MOVES.items():
        for it in items:
            if isinstance(it, str):
                n = cur.execute("update states set country_id=? where country_id=?", (tag_id[dest], tag_id[it])).rowcount
            else:
                n = cur.execute("update states set country_id=? where hoi4_state_id=?", (tag_id[dest], it)).rowcount
            log.append(f"{it}->{dest}:{n}")
    # csak taggel elnevezett országok: HOI4 angol név
    import json
    names_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "map", "names.json")
    hoi4_names = json.load(open(names_path, encoding="utf-8"))
    for t, in cur.execute("select tag from countries where name=tag").fetchall():
        if t in hoi4_names:
            cur.execute("update countries set name=? where tag=?", (hoi4_names[t], t))
    for t, name in RENAME.items():
        cur.execute("update countries set name=? where tag=?", (name, t))
    cur.execute("update game_states set start_year=1921")

    # kontinens régiónként (a tartományok többsége alapján)
    cont = {}
    for sid, ct, n in cur.execute(
        "select state_id, continent, count(*) from provinces where type='land' group by state_id, continent"
    ):
        if n > cont.get(sid, (0, 0))[1]:
            cont[sid] = (ct, n)

    # 2-3. népesség és GDP
    states_by_c = {}
    for sid, hid, name, cid, cat in cur.execute("select id, hoi4_state_id, name, country_id, category from states"):
        states_by_c.setdefault(cid, []).append((sid, hid, name, cat or ""))
    missing = []
    for tag, cid in tag_id.items():
        sts = states_by_c.get(cid, [])
        old_gdp, old_tre, old_debt = cur.execute(
            "select gdp, treasury, national_debt from countries where id=?", (cid,)
        ).fetchone()
        if not sts:
            new_gdp, total_pop = 1_000_000.0, 0
        elif tag not in SPEC:
            missing.append(tag)
            continue
        else:
            remaining = list(sts)
            pops = {}
            new_gdp = 0.0
            groups = sorted(SPEC[tag], key=lambda g: 0 if isinstance(g[0], set) else (1 if isinstance(g[0], int) else 2))
            for sel, pop_m, pc in groups:
                if isinstance(sel, set):
                    grp = [s for s in remaining if s[1] in sel or s[2] in sel]
                elif isinstance(sel, int):
                    grp = [s for s in remaining if cont.get(s[0], (0,))[0] == sel]
                else:
                    grp = list(remaining)
                if not grp:
                    continue
                remaining = [s for s in remaining if s not in grp]
                w = {s[0]: CAT_POP.get(s[3], 250_000) ** WEIGHT_EXP for s in grp}
                tw = sum(w.values())
                for s in grp:
                    pops[s[0]] = int(pop_m * 1e6 * w[s[0]] / tw)
                new_gdp += pop_m * 1e6 * pc * K
            for s in remaining:  # szelektor nélkül maradt régió: minimális népesség
                pops[s[0]] = 20_000
            for sid, p in pops.items():
                cur.execute("update states set current_population=?, base_population=? where id=?", (p, p, sid))
            total_pop = sum(pops.values())
        ratio = new_gdp / old_gdp if old_gdp and old_gdp > 0 else 0.0
        new_tre = (old_tre or 0) * ratio if ratio else new_gdp * 0.15
        new_debt = (old_debt or 0) * ratio
        cur.execute(
            "update countries set gdp=?, treasury=?, national_debt=?, total_population=? where id=?",
            (round(new_gdp, 2), round(new_tre, 2), round(new_debt, 2), total_pop, cid),
        )
        sec = cur.execute("select id, output from sectors where country_id=?", (cid,)).fetchall()
        ssum = sum(o or 0 for _, o in sec)
        for sec_id, o in sec:
            share = (o or 0) / ssum if ssum > 0 else 1.0 / len(sec)
            cur.execute("update sectors set output=? where id=?", (round(new_gdp * share, 2), sec_id))

    # 4. nyersanyagok + szén
    cols = [r[1] for r in cur.execute("pragma table_info(provinces)")]
    if "coal" not in cols:
        cur.execute("alter table provinces add column coal float default 0.0")
        cur.execute("update provinces set coal=0.0")
    added = 0
    for sid, hid in cur.execute("select id, hoi4_state_id from states").fetchall():
        want = hoi_res.get(hid)
        if not want:
            continue
        provs = [p for (p,) in cur.execute(
            "select id from provinces where state_id=? and type='land' order by id", (sid,))]
        if not provs:
            continue
        for r in RES:
            target = want.get(r, 0.0)
            if target <= 0:
                continue
            have = cur.execute(f"select coalesce(sum({r}),0) from provinces where state_id=?", (sid,)).fetchone()[0]
            if have + 1e-6 < target:
                diff = target - have
                per = diff / len(provs)
                for p in provs:
                    cur.execute(f"update provinces set {r}=coalesce({r},0)+? where id=?", (per, p))
                added += 1
    c.commit()
    world = cur.execute("select sum(total_population), sum(gdp) from countries").fetchone()
    print(f"{db_path}: {' '.join(log)}")
    print(f"  pótolt lelőhely (régió×nyersanyag): {added}; világ: {world[0]/1e6:.0f} M fő, GDP {world[1]/1e9:.0f} Mrd")
    if missing:
        print("  FIGYELEM, nincs adat ezekre (változatlan):", missing)
    c.close()


if __name__ == "__main__":
    res = hoi4_resources()
    for db in sys.argv[1:]:
        apply(db, res)

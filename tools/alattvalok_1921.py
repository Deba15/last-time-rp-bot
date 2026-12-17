"""Gyarmatok és bábállamok 1921 januárjában.

A vilag_1921, kina_1921, orosz_1921 és nepesseg_1921 után kell futtatni (a bot álljon le):
    python -X utf8 tools/alattvalok_1921.py game.db [további.db ...]

1. Új gyarmat-országok: a birodalom régióiból válnak ki a HOI4 magterületek alapján
   (pl. Nigéria = az ENG régiói, amelyeken NGA/SOK/BIA mag van). A francia Nyugat- és
   Egyenlítői Afrika, illetve Indokína egy-egy szövetségi gyarmat, ahogy 1921-ben.
2. Meglévő országok alárendelése (Brit India, mandátumok, domíniumok, szovjet köztársaságok).

GDP: a gyarmat saját egy főre jutó értéket kap (vilag_1921 K szorzójával), az anyaország
a maradék népessége után változatlan egy főre jutó GDP-vel számolódik újra. Idempotens.
"""
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(__file__))
from etno_1921 import cores_by_state  # noqa: E402
from vilag_1921 import K  # noqa: E402

# új tag: (név, úr, típus, autonómia, adó, GDP/fő, magtagek, plusz régiónevek, szín)
NEW = {
    "NGA": ("Colony of Nigeria", "ENG", "colony", 10, 0.15, 550, ["NGA", "SOK", "BIA"], [], "#3f8f4f"),
    "GHA": ("Gold Coast", "ENG", "colony", 15, 0.15, 750, ["GHA"], [], "#c9a43a"),
    "SIE": ("Sierra Leone", "ENG", "colony", 10, 0.15, 500, ["SIE"], [], "#5aa06a"),
    "GAM": ("Gambia Colony", "ENG", "colony", 10, 0.15, 500, ["GAM"], [], "#7a5a9a"),
    "KEN": ("Kenya Colony", "ENG", "colony", 10, 0.15, 550, ["KEN"], ["Jubaland"], "#8a3a2a"),
    "UGA": ("Uganda Protectorate", "ENG", "colony", 10, 0.15, 550, ["UGA"], [], "#c4a040"),
    "TZN": ("Tanganyika Territory", "ENG", "colony", 10, 0.15, 500, ["TZN"], [], "#4a8a9a"),
    "MLW": ("Nyasaland", "ENG", "colony", 10, 0.15, 450, ["MLW"], [], "#9a4a4a"),
    "ZAM": ("Northern Rhodesia", "ENG", "colony", 10, 0.15, 500, ["ZAM", "BAR"], [], "#3a7a5a"),
    "ZIM": ("Southern Rhodesia", "ENG", "colony", 30, 0.10, 900, ["ZIM"], [], "#2f6a8a"),
    "BOT": ("Bechuanaland", "ENG", "colony", 10, 0.15, 450, ["BOT"], [], "#6aaad0"),
    "SRL": ("Ceylon", "ENG", "colony", 25, 0.15, 1000, ["SRL"], [], "#c0602a"),
    "SUD": ("Anglo-Egyptian Sudan", "ENG", "colony", 10, 0.15, 500, ["SUD"], [], "#b08a50"),
    "EGY": ("Sultanate of Egypt", "ENG", "puppet", 60, 0.10, 900, ["EGY"], [], "#d4b45a"),
    "BWI": ("British West Indies", "ENG", "colony", 15, 0.15, 800, ["JAM", "TRI", "BAH", "BAS"], [], "#5a6aba"),
    "GYA": ("British Guiana", "ENG", "colony", 15, 0.15, 800, ["GYA"], [], "#6a9a3a"),
    "NFL": ("Dominion of Newfoundland", "ENG", "puppet", 80, 0.02, 2000, ["CAN"], [], "#4a7aa0"),
    "FSA": ("Aden Protectorate", "ENG", "puppet", 40, 0.05, 500, ["FSA"], [], "#a06a4a"),
    "QAT": ("Qatar", "ENG", "puppet", 50, 0.05, 700, ["QAT"], [], "#7a1a3a"),
    "BHR": ("Bahrain", "ENG", "puppet", 50, 0.05, 900, ["BHR"], [], "#c03a3a"),
    "UAE": ("Trucial States", "ENG", "puppet", 50, 0.05, 600, ["UAE"], [], "#3a7a4a"),
    "ALG": ("French Algeria", "FRA", "colony", 10, 0.15, 1100, ["ALG"], [], "#3a8a6a"),
    "TUN": ("Tunisia", "FRA", "puppet", 20, 0.15, 1000, ["TUN"], [], "#c04a4a"),
    "MOR": ("French Morocco", "FRA", "puppet", 25, 0.15, 900, ["MOR"], [], "#9a3a2a"),
    "AOF": ("French West Africa", "FRA", "colony", 10, 0.15, 500,
            ["SEN", "MLI", "GNA", "IVO", "VOL", "NGR", "MRT", "DAH"], [], "#5a7ac0"),
    "AEF": ("French Equatorial Africa", "FRA", "colony", 10, 0.15, 450, ["GAB", "RCG", "CAR", "CHA"], [], "#7aa0d0"),
    "INC": ("French Indochina", "FRA", "colony", 20, 0.15, 750, ["VIN", "CAM", "LAO", "CHM", "CPS"], [], "#3a6ab0"),
    "MAD": ("Madagascar", "FRA", "colony", 10, 0.15, 550, ["MAD"], [], "#4a5a9a"),
    "CMR": ("French Cameroon", "FRA", "colony", 10, 0.15, 500, ["CMR"], [], "#6a8ab0"),
    "TOG": ("French Togoland", "FRA", "colony", 10, 0.15, 500, ["TOG"], [], "#8aa0c0"),
    "COG": ("Belgian Congo", "BEL", "colony", 10, 0.15, 450, ["COG", "KAT"], [], "#c2a020"),
    "RWA": ("Ruanda-Urundi", "BEL", "colony", 10, 0.15, 400, ["RWA", "BRD"], [], "#a08a20"),
    "LBA": ("Italian Libya", "ITA", "colony", 15, 0.12, 700, ["LBA"], [], "#4a9a5a"),
    "ERI": ("Italian Eritrea", "ITA", "colony", 10, 0.15, 550, ["ERI"], [], "#6aaa6a"),
    "SOM": ("Italian Somaliland", "ITA", "colony", 10, 0.15, 450, ["SOM"], [], "#8ac08a"),
    "ANG": ("Portuguese Angola", "POR", "colony", 10, 0.15, 500, ["ANG"], [], "#2f7a4a"),
    "MZB": ("Portuguese Mozambique", "POR", "colony", 10, 0.15, 500, ["MZB"], [], "#3a8a3a"),
    "KOR": ("Chōsen (Korea)", "JAP", "colony", 25, 0.15, 950, ["KOR"], [], "#d8c8c0"),
    "FOR": ("Taiwan Government-General", "JAP", "colony", 10, 0.15, 1000, [], ["Taiwan"], "#e8a0a8"),
    "PUE": ("Puerto Rico", "USA", "colony", 20, 0.10, 1400, ["PUE"], [], "#6a8ad0"),
    "PHI": ("Philippine Islands", "USA", "colony", 50, 0.15, 1400, ["PHI"], [], None),
}

# meglévő országok: tag -> (úr, típus, autonómia, adó)
EXISTING = {
    "RAJ": ("ENG", "colony", 40, 0.10), "MAL": ("ENG", "colony", 15, 0.15),
    "IRQ": ("ENG", "puppet", 30, 0.10), "PAL": ("ENG", "puppet", 20, 0.10), "JOR": ("ENG", "puppet", 30, 0.10),
    "CAN": ("ENG", "puppet", 85, 0.02), "AST": ("ENG", "puppet", 85, 0.02), "NZL": ("ENG", "puppet", 85, 0.02),
    "SAF": ("ENG", "puppet", 85, 0.02), "IRE": ("ENG", "puppet", 70, 0.03),
    "KUW": ("ENG", "puppet", 50, 0.05), "OMA": ("ENG", "puppet", 50, 0.05),
    "SYR": ("FRA", "puppet", 20, 0.10), "LEB": ("FRA", "puppet", 20, 0.10),
    "INS": ("HOL", "colony", 20, 0.15),
    "UKR": ("SOV", "puppet", 35, 0.15), "BLR": ("SOV", "puppet", 35, 0.15), "FER": ("SOV", "puppet", 50, 0.10),
    "AZR": ("SOV", "puppet", 30, 0.15), "ARM": ("SOV", "puppet", 30, 0.15), "KHO": ("SOV", "puppet", 40, 0.10),
    "BUK": ("SOV", "puppet", 40, 0.10), "GIL": ("SOV", "puppet", 40, 0.05),
    "CLT": ("POL", "puppet", 20, 0.10),
}
# ezekhez az ENG régiókhoz a MAL kapja meg (Szingapúr, Penang)
EXTRA_TO_EXISTING = {"MAL": ("ENG", ["MAL"])}


def _scale_sectors(cur, cid, gdp):
    secs = cur.execute("select id, output from sectors where country_id=?", (cid,)).fetchall()
    ssum = sum(o or 0 for _, o in secs) or 1.0
    for sec_id, o in secs:
        cur.execute("update sectors set output=? where id=?", (round(gdp * (o or 0) / ssum, 2), sec_id))


def apply(db_path, cores):
    c = sqlite3.connect(db_path)
    cur = c.cursor()
    cols = [r[1] for r in cur.execute("pragma table_info(countries)")]
    if "overlord_id" not in cols:
        for col, d in (("overlord_id", "INTEGER"), ("subject_type", "VARCHAR"),
                       ("autonomy", "FLOAT DEFAULT 0.0"), ("tribute_rate", "FLOAT DEFAULT 0.0")):
            cur.execute(f"alter table countries add column {col} {d}")
        cols = [r[1] for r in cur.execute("pragma table_info(countries)")]
    tag_id = {t: i for t, i in cur.execute("select tag, id from countries")}

    # anyaországok egy főre jutó GDP-je a változtatás előtt
    lords = {v[1] for v in NEW.values()}
    pcap = {}
    for t in lords:
        g, p = cur.execute("select gdp, total_population from countries where tag=?", (t,)).fetchone()
        pcap[t] = (g or 0) / max(p or 1, 1)

    def owned_states(lord):
        return cur.execute("select s.id, s.hoi4_state_id, s.name, s.current_population from states s "
                           "where s.country_id=?", (tag_id[lord],)).fetchall()

    report = []
    for tag, (name, lord, typ, aut, trib, pc, ctags, extra, _col) in NEW.items():
        pick = [(sid, h, n, p) for sid, h, n, p in owned_states(lord)
                if set(cores.get(h, [])) & set(ctags) or n in extra]
        if tag in tag_id:
            cur.execute("update countries set name=? where id=?", (name, tag_id[tag]))
        else:
            if not pick:
                continue
            row = dict(zip(cols, cur.execute("select * from countries where tag=?", (lord,)).fetchone()))
            row.pop("id")
            row.update(tag=tag, name=name, discord_user_id=None, is_active=0,
                       literacy_rate=0.1, urbanization_rate=0.1, stability=0.5,
                       technology_level=round((row["technology_level"] or 3) * 0.5, 2),
                       infrastructure_level=round((row["infrastructure_level"] or 3) * 0.5, 2))
            keys = list(row)
            cur.execute(f"insert into countries ({','.join(keys)}) values ({','.join('?' * len(keys))})",
                        [row[k] for k in keys])
            tag_id[tag] = cur.lastrowid
            for sec in cur.execute("select name, output, employment, growth_rate, efficiency, tax_contribution "
                                   "from sectors where country_id=?", (tag_id[lord],)).fetchall():
                cur.execute("insert into sectors (country_id, name, output, employment, growth_rate, efficiency, "
                            "tax_contribution) values (?,?,?,?,?,?,?)", (tag_id[tag], *sec))
        cid = tag_id[tag]
        for sid, *_ in pick:
            cur.execute("update states set country_id=? where id=?", (cid, sid))
        total = cur.execute("select coalesce(sum(current_population),0) from states where country_id=?",
                            (cid,)).fetchone()[0]
        gdp = total * pc * K
        cur.execute("update countries set gdp=?, treasury=?, total_population=?, overlord_id=?, subject_type=?, "
                    "autonomy=?, tribute_rate=? where id=?",
                    (round(gdp, 2), round(gdp * 0.05, 2), total, tag_id[lord], typ, aut, trib, cid))
        _scale_sectors(cur, cid, gdp)
        report.append((tag, name, lord, typ, len(pick), total))

    for tag, (lord, ctags) in EXTRA_TO_EXISTING.items():
        for sid, h, n, p in owned_states(lord):
            if set(cores.get(h, [])) & set(ctags):
                cur.execute("update states set country_id=? where id=?", (tag_id[tag], sid))

    for tag, (lord, typ, aut, trib) in EXISTING.items():
        if tag in tag_id and lord in tag_id:
            cur.execute("update countries set overlord_id=?, subject_type=?, autonomy=?, tribute_rate=? where id=?",
                        (tag_id[lord], typ, aut, trib, tag_id[tag]))
            report.append((tag, "", lord, typ, 0, 0))

    # régiót vesztett országok (anyaországok, MAL) újraszámolása változatlan egy főre jutó GDP-vel
    for t in lords | set(EXTRA_TO_EXISTING):
        cid = tag_id[t]
        g, p = cur.execute("select gdp, total_population from countries where id=?", (cid,)).fetchone()
        pc_now = pcap.get(t) or (g or 0) / max(p or 1, 1)
        total = cur.execute("select coalesce(sum(current_population),0) from states where country_id=?",
                            (cid,)).fetchone()[0]
        if total == p:
            continue
        gdp = total * pc_now
        tre = cur.execute("select treasury from countries where id=?", (cid,)).fetchone()[0] or 0
        cur.execute("update countries set gdp=?, treasury=?, total_population=? where id=?",
                    (round(gdp, 2), round(tre * gdp / g, 2) if g else tre, total, cid))
        _scale_sectors(cur, cid, gdp)

    c.commit()
    c.close()
    print(f"{db_path}: {len(report)} alattvaló")
    for r in report:
        if r[4]:
            print(f"  {r[0]} {r[1]} ({r[3]}, ura {r[2]}): {r[4]} régió, {r[5] / 1e6:.2f} M fő")


def add_colors(map_dir):
    p = os.path.join(map_dir, "colors.json")
    colors = json.load(open(p, encoding="utf-8"))
    for tag, v in NEW.items():
        if v[8]:
            colors[tag] = v[8]
    json.dump(colors, open(p, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    cores = cores_by_state()
    for db in sys.argv[1:]:
        apply(db, cores)
    add_colors(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "map"))

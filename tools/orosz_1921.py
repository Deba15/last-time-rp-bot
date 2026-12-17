"""Az orosz polgárháború állása 1920. december 31-én (a felhasználó térképe alapján).

A vilag_1921.py és a kina_1921.py után kell futtatni (a bot álljon le):
    python -X utf8 tools/orosz_1921.py game.db [további.db ...]

A SOV ezután az Orosz SZSZSZK. A szovjet köztársaságok, a fehérek, a zöldek és a
basmacsok a forrásország (SOV, POL, PER) sorának és szektorainak másolataként jönnek
létre, játékos nélkül. Idempotens: újrafuttatva ugyanazt az állapotot adja.
"""
import json
import os
import sqlite3
import sys

# tag: (név, szín, forrás-tag, GDP/fő szorzó a forráshoz képest, {HOI4 state ID: népesség ezer főben})
SPLITS = {
    "UKR": ("Ukrainian SSR", "#b5200f", "SOV", 1.0, {
        202: 3000, 203: 1700, 201: 2000, 198: 2200, 199: 1300, 192: 1500, 834: 500, 196: 900,
        197: 800, 200: 900, 226: 1600, 227: 1300, 228: 900, 221: 2100, 225: 1100, 259: 2500, 193: 2000}),
    "BLR": ("Byelorussian SSR", "#e8735a", "SOV", 0.9, {206: 800, 204: 400, 194: 300}),
    "FER": ("Far Eastern Republic", "#c4321a", "SOV", 0.8, {
        564: 450, 563: 500, 561: 350, 657: 100, 409: 150, 560: 50, 562: 15, 637: 35,
        874: 10, 644: 10, 822: 10, 875: 5}),
    "AZR": ("Azerbaijan SSR", "#d63a26", "SOV", 1.1, {229: 2100}),
    "ARM": ("Armenian SSR", "#ff5a40", "SOV", 0.7, {230: 800}),
    "KHO": ("Khorezm People's Soviet Republic", "#e0501a", "SOV", 0.45, {831: 350, 832: 250}),
    "BUK": ("Bukharan People's Soviet Republic", "#a81808", "SOV", 0.5, {830: 1600}),
    "GIL": ("Persian Socialist Soviet Republic", "#ff5a40", "PER", 1.0, {420: 450}),
    # független, a Vörös Hadsereg csak 1921 februárjában támad
    "GEO": ("Democratic Republic of Georgia", None, "SOV", 0.9, {231: 2200, 826: 200}),
    # fehérek
    "PGF": ("Provisional Government of the Far East", "#1a5a8a", "SOV", 1.1, {408: 600}),
    "UNG": ("Ungern-Sternberg's Asiatic Division", "#2a80c0", "SOV", 0.4, {819: 100}),
    # zöldek és basmacsok
    "TMB": ("Tambov Partisan Army", "#6a7a3a", "SOV", 0.7, {257: 3500}),
    "BAS": ("Basmachi", "#ff8c10", "SOV", 0.35, {742: 700}),
    # lengyel bábállam (Żeligowski)
    "CLT": ("Republic of Central Lithuania", "#a84a5a", "POL", 0.8, {784: 500}),
}

SOV_NAME = "Russian SFSR"
SOV_POP = 85_500_000  # az RSZFSZK maradéka (Turkesztánnal, Kazahsztánnal, Tambov nélkül)
SOURCES = ("SOV", "POL", "PER")


def _scale_sectors(cur, cid, gdp):
    secs = cur.execute("select id, output from sectors where country_id=?", (cid,)).fetchall()
    ssum = sum(o or 0 for _, o in secs) or 1.0
    for sec_id, o in secs:
        cur.execute("update sectors set output=? where id=?", (round(gdp * (o or 0) / ssum, 2), sec_id))


def apply(db_path):
    c = sqlite3.connect(db_path)
    cur = c.cursor()
    cols = [r[1] for r in cur.execute("pragma table_info(countries)")]
    tag_id = {t: i for t, i in cur.execute("select tag, id from countries")}

    # forrásországok egy főre jutó GDP-je és kincstár/GDP aránya a változtatás előtt
    src = {}
    for t in SOURCES:
        row = dict(zip(cols, cur.execute("select * from countries where tag=?", (t,)).fetchone()))
        secs = cur.execute("select name, output, employment, growth_rate, efficiency, tax_contribution "
                           "from sectors where country_id=?", (row["id"],)).fetchall()
        src[t] = dict(row=row, secs=secs, pcap=row["gdp"] / max(row["total_population"], 1),
                      tre=(row["treasury"] or 0) / row["gdp"] if row["gdp"] else 0.15)

    for tag, (name, _color, s, mult, pops) in SPLITS.items():
        if tag in tag_id:
            cur.execute("update countries set name=? where tag=?", (name, tag))
        else:
            row = dict(src[s]["row"])
            row.pop("id")
            row.update(tag=tag, name=name, discord_user_id=None, is_active=0)
            keys = list(row)
            cur.execute(f"insert into countries ({','.join(keys)}) values ({','.join('?' * len(keys))})",
                        [row[k] for k in keys])
            tag_id[tag] = cur.lastrowid
            for sec in src[s]["secs"]:
                cur.execute("insert into sectors (country_id, name, output, employment, growth_rate, efficiency, "
                            "tax_contribution) values (?,?,?,?,?,?,?)", (tag_id[tag], *sec))
        cid = tag_id[tag]
        total = 0
        for hid, p_k in pops.items():
            p = p_k * 1000
            total += p
            cur.execute("update states set country_id=?, current_population=?, base_population=? "
                        "where hoi4_state_id=?", (cid, p, p, hid))
        gdp = total * src[s]["pcap"] * mult
        cur.execute("update countries set gdp=?, treasury=?, total_population=? where id=?",
                    (round(gdp, 2), round(gdp * src[s]["tre"], 2), total, cid))
        _scale_sectors(cur, cid, gdp)

    # az RSZFSZK maradéka: régiók arányos skálázása a célnépességre
    sov = tag_id["SOV"]
    cur.execute("update countries set name=? where id=?", (SOV_NAME, sov))
    cur_pop = cur.execute("select sum(current_population) from states where country_id=?", (sov,)).fetchone()[0]
    f = SOV_POP / cur_pop
    for sid, p in cur.execute("select id, current_population from states where country_id=?", (sov,)).fetchall():
        p = int(p * f)
        cur.execute("update states set current_population=?, base_population=? where id=?", (p, p, sid))

    # forrásországok újraszámolása a megmaradt régióik alapján, változatlan egy főre jutó GDP-vel
    for t in SOURCES:
        cid = tag_id[t]
        total = cur.execute("select sum(current_population) from states where country_id=?", (cid,)).fetchone()[0]
        gdp = total * src[t]["pcap"]
        cur.execute("update countries set gdp=?, treasury=?, total_population=? where id=?",
                    (round(gdp, 2), round(gdp * src[t]["tre"], 2), total, cid))
        _scale_sectors(cur, cid, gdp)

    c.commit()
    out = cur.execute("select tag, name, total_population, gdp from countries where tag in (%s) order by gdp desc"
                      % ",".join("?" * (len(SPLITS) + 3)), [*SPLITS, *SOURCES]).fetchall()
    c.close()
    print(f"{db_path}: kész")
    for t, n, p, g in out:
        print(f"  {t} {n}: {p / 1e6:.2f} M fő, {g / 1e9:.2f} Mrd GDP")


def add_colors(map_dir):
    p = os.path.join(map_dir, "colors.json")
    colors = json.load(open(p, encoding="utf-8"))
    for tag, (_n, color, *_r) in SPLITS.items():
        if color:
            colors[tag] = color
        colors.setdefault(tag, "#c9a227")
    json.dump(colors, open(p, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    for db in sys.argv[1:]:
        apply(db)
    add_colors(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "map"))

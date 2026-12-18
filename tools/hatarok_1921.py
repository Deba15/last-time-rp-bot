"""Apróbb határjavítások 1921 januárjára, a HOI4 1936-os kezdőállapotához képest.

A többi 1921-es eszköz (vilag, kina, orosz, alattvalok, kozelkelet) után kell futtatni (a bot álljon le):
    python -X utf8 tools/hatarok_1921.py game.db [további.db ...]

  - Danzigi Szabad Város (1920. november 15-től): a Népszövetség védelme alatt, de a külügyeit és
    vámjait Lengyelország intézi, ezért magas autonómiájú lengyel báb
  - Memel-vidék: antant (francia) igazgatás 1923-ig, Litvánia csak 1923-ban szállja meg
  - Katowice (Kelet-Felső-Szilézia): német, a népszavazás 1921 márciusában, a felosztás 1922-ben
  - Őrvidék (Burgenland): magyar, Ausztriához csak 1921 novemberében kerül
  - Tacna: chilei megszállás alatt 1929-ig
  - Haiti és a Dominikai Köztársaság amerikai megszállás alatt
  - az ismétlődő régiónevek (Amazónia ×8, Santa Cruz ×2) szétválasztása

Idempotens: amit már a helyén talál, azt nem mozgatja, így a GDP sem csúszik el újrafuttatáskor.
"""
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from data.penznemek_1921 import PENZNEM  # noqa: E402

# tag: (név, szín, forrás-tag, egy főre jutó GDP, hűbérúr vagy None, alárendeltség, {HOI4 state ID})
UJ = {
    "DNZ": ("Danzigi Szabad Város", "#c8742a", "POL", 1700.0, "POL", "puppet", {85}),
    "MEM": ("Memel-vidék", "#7a9a8a", "LIT", 750.0, "FRA", "puppet", {188}),
}
# (régió, új gazda, a régió egy főre jutó GDP-je az átadáskor)
ATAD = [(762, "GER", 1100.0), (975, "HUN", 900.0), (947, "CHL", 700.0)]
# alárendeltség: (autonómia %, sarc aránya) – Danzig külügyeit és vámjait Lengyelország intézi,
# belügyeiben a Népszövetség védelme alatt önálló; Memelt francia főbiztos igazgatja
ALARENDELT = {"DNZ": (80.0, 0.02), "MEM": (30.0, 0.05)}
# ismétlődő régiónevek szétválasztása (a HOI4 nyolc „Deep Amazonas” régiója mind „Amazónia” lett)
REGIONEV = {
    961: "Rio Negro-vidék", 962: "Madeira-vidék", 963: "Purus-vidék", 964: "Juruá-vidék",
    965: "Aripuanã-vidék", 966: "Xingu-vidék", 967: "Pacaraima-hegyvidék", 968: "Tumucumaque-hegyvidék",
    954: "Santa Cruz-territórium",  # Argentína; a bolíviai Santa Cruz megtartja a nevét
}
MEGSZALLAS = {"HAI": "USA", "DOM": "USA"}


def _skalaz(cur, cid, gdp):
    secs = cur.execute("select id, output from sectors where country_id=?", (cid,)).fetchall()
    ssum = sum(o or 0 for _, o in secs) or 1.0
    for sec_id, o in secs:
        cur.execute("update sectors set output=? where id=?", (round(gdp * (o or 0) / ssum, 2), sec_id))


def _gdp_valtozas(cur, cid, d_gdp):
    gdp, tre = cur.execute("select gdp, treasury from countries where id=?", (cid,)).fetchone()
    arany = (tre or 0) / gdp if gdp else 0.15
    uj = max((gdp or 0) + d_gdp, 0)
    pop = cur.execute("select coalesce(sum(current_population),0) from states where country_id=?", (cid,)).fetchone()[0]
    cur.execute("update countries set gdp=?, treasury=?, total_population=? where id=?",
                (round(uj, 2), round(uj * arany, 2), pop, cid))
    _skalaz(cur, cid, uj)


def apply(db_path):
    c = sqlite3.connect(db_path)
    cur = c.cursor()
    cols = [r[1] for r in cur.execute("pragma table_info(countries)")]
    if "occupier_country_id" not in cols:  # régi mentés: a bot indításkor is felvenné
        cur.execute("alter table countries add column occupier_country_id INTEGER")
        cols.append("occupier_country_id")
    tag_id = {t: i for t, i in cur.execute("select tag, id from countries")}
    valtozas = []

    def gazda(hid):
        return cur.execute("select id, country_id, current_population from states where hoi4_state_id=?", (hid,)).fetchone()

    # új országok
    for tag, (nev, _szin, forras, pcap, ur, alarendelt, allamok) in UJ.items():
        if tag not in tag_id:
            row = dict(zip(cols, cur.execute("select * from countries where tag=?", (forras,)).fetchone()))
            row.pop("id")
            row.update(tag=tag, name=nev, discord_user_id=None, is_active=0, overlord_id=tag_id.get(ur),
                       subject_type=alarendelt, autonomy=None, tribute_rate=None, occupier_country_id=None)
            keys = list(row)
            cur.execute(f"insert into countries ({','.join(keys)}) values ({','.join('?' * len(keys))})",
                        [row[k] for k in keys])
            tag_id[tag] = cur.lastrowid
            for sec in cur.execute("select name, output, employment, growth_rate, efficiency, tax_contribution "
                                   "from sectors where country_id=?", (tag_id[forras],)).fetchall():
                cur.execute("insert into sectors (country_id, name, output, employment, growth_rate, efficiency, "
                            "tax_contribution) values (?,?,?,?,?,?,?)", (tag_id[tag], *sec))
            cur.execute("update countries set gdp=0, treasury=0 where id=?", (tag_id[tag],))
            valtozas.append(f"új ország: {tag} {nev}")
        for hid in allamok:
            sid, regi, pop = gazda(hid)
            if regi == tag_id[tag]:
                continue
            cur.execute("update states set country_id=? where id=?", (tag_id[tag], sid))
            if regi:
                _gdp_valtozas(cur, regi, -pop * pcap)
            _gdp_valtozas(cur, tag_id[tag], pop * pcap)
            valtozas.append(f"{hid} → {tag}")

    # átadások meglévő országok között
    for hid, uj, pcap in ATAD:
        sid, regi, pop = gazda(hid)
        if regi == tag_id[uj]:
            continue
        cur.execute("update states set country_id=? where id=?", (tag_id[uj], sid))
        if regi:
            _gdp_valtozas(cur, regi, -pop * pcap)
        _gdp_valtozas(cur, tag_id[uj], pop * pcap)
        valtozas.append(f"{hid} → {uj}")

    # pénznem az 1921-es táblából (a sor a forrásországtól másolódott)
    for tag in UJ:
        if tag in PENZNEM:
            cur.execute("update countries set currency_name=?, currency_symbol=? where tag=?", (*PENZNEM[tag], tag))

    for tag, (_n, _sz, _f, _p, ur, alarendelt, _a) in UJ.items():
        auto, sarc = ALARENDELT.get(tag, (None, None))
        cur.execute("update countries set overlord_id=?, subject_type=?, autonomy=?, tribute_rate=? where tag=?",
                    (tag_id.get(ur), alarendelt, auto, sarc, tag))

    for hid, nev in REGIONEV.items():
        if cur.execute("update states set name=? where hoi4_state_id=? and name<>?", (nev, hid, nev)).rowcount:
            valtozas.append(f"{hid} neve: {nev}")

    for tag, megszallo in MEGSZALLAS.items():
        cur.execute("update countries set occupier_country_id=? where tag=?", (tag_id[megszallo], tag))

    c.commit()
    c.close()
    print(f"{db_path}: {', '.join(valtozas) or 'nem volt mit javítani'}")


def add_colors(map_dir):
    p = os.path.join(map_dir, "colors.json")
    colors = json.load(open(p, encoding="utf-8"))
    for tag, (_n, szin, *_r) in UJ.items():
        colors[tag] = szin
    json.dump(colors, open(p, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    for db in sys.argv[1:]:
        apply(db)
    add_colors(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "map"))

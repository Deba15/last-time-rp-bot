"""A kész.csv (tartomány -> állam, a játékindító importálója ebből épít) frissítése a mostani térképre.

    python tools/kesz_csv_frissites.py

Átírja: owner, controller (megszállónál a megszálló), state_name, state_cat és a tartományi
nyersanyagokat (+ coal_prov oszlop). A többi oszlop (szomszédok, cores, terep stb.) marad.
"""
import csv
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CSV = os.path.join(ROOT, "kész.csv")
DB = os.path.join(ROOT, "game.db")
RES = ["aluminium", "chromium", "oil", "rubber", "steel", "tungsten", "coal"]


def dec(v):
    v = round(float(v or 0), 2)
    return str(int(v)) if v == int(v) else f"{v:g}".replace(".", ",")


def main():
    c = sqlite3.connect(DB)
    tags = dict(c.execute("select id, tag from countries"))
    states = {hid: (name, cat, tags.get(cid, "")) for hid, name, cat, cid in
              c.execute("select hoi4_state_id, name, category, country_id from states")}
    occ = {}
    try:
        for hid, occ_cid in c.execute(
                "select s.hoi4_state_id, so.occupier_id from state_occupations so join states s on s.id = so.state_id "
                "join wars w on w.id = so.war_id where w.status = 'active' and so.is_captured = 1"):
            occ[hid] = tags.get(occ_cid, "")
    except sqlite3.OperationalError:
        pass
    prov = {r[0]: r[1:] for r in c.execute(f"select hoi4_province_id, {', '.join(RES)} from provinces")}

    with open(CSV, encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f, delimiter=";")
        head = list(rd.fieldnames)
        rows = list(rd)
    if "coal_prov" not in head:
        head.append("coal_prov")
    changed = 0
    for row in rows:
        before = dict(row)
        sid = row["state_id"].strip()
        if sid and int(sid) in states:
            name, cat, owner = states[int(sid)]
            row["owner"] = owner
            row["controller"] = occ.get(int(sid), owner)
            row["state_name"] = name or row["state_name"]
            row["state_cat"] = cat or row["state_cat"]
        pid = int(row["province_id"])
        if pid in prov:
            for k, v in zip(RES, prov[pid]):
                row[k + "_prov"] = dec(v)
        else:
            row.setdefault("coal_prov", "0")
            row["coal_prov"] = row.get("coal_prov") or "0"
        changed += row != before
    with open(CSV, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=head, delimiter=";", quoting=csv.QUOTE_ALL, lineterminator="\r\n")
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} tartomány, ebből {changed} sor változott -> {CSV}")


if __name__ == "__main__":
    main()

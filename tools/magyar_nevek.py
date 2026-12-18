"""Magyar országnevek az 1921-es állapothoz.

A többi 1921-es szkript (vilag, kina, orosz, alattvalok) angol neveket ír,
ezért ezt mindig UTOLSÓKÉNT kell futtatni. Idempotens.

Használat: python tools/magyar_nevek.py [db ...]   (alapból game.db + backups/*.db)
A data/map/names.json-ban is átírja a neveket (a térkép ezt használja tartaléknak).
"""
import glob
import json
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

sys.path.insert(0, ROOT)
from data.orszag_nevek_hu import HU, EXTRA  # noqa: E402


def update_db(path):
    db = sqlite3.connect(path)
    n = 0
    for tag, name in HU.items():
        n += db.execute("update countries set name=? where tag=? and name<>?", (name, tag, name)).rowcount
    missing = [t for (t,) in db.execute("select tag from countries") if t not in HU]
    db.commit()
    db.close()
    print(f"{os.path.relpath(path, ROOT)}: {n} név átírva" + (f", NINCS magyar neve: {missing}" if missing else ""))


def update_names_json():
    p = os.path.join(ROOT, "data", "map", "names.json")
    names = json.load(open(p, encoding="utf-8"))
    for tag, name in {**EXTRA, **HU}.items():
        if tag in names:
            names[tag] = name
    json.dump(names, open(p, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    dbs = sys.argv[1:] or [os.path.join(ROOT, "game.db")] + sorted(glob.glob(os.path.join(ROOT, "backups", "*.db")))
    for d in dbs:
        update_db(d)
    update_names_json()

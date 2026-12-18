"""Meglévő adatbázis régióneveinek magyarítása (data/regio_nevek_hu.py alapján).

Használat:  python tools/regio_nevek.py [adatbázis.db]   (alapból game.db)
Csak a névtárban szereplő angol neveket írja át; többször is futtatható.
A futó botot előtte érdemes leállítani, és mentést készíteni a .db-ről.
"""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from data.regio_nevek_hu import magyar_nev  # noqa: E402

db = sys.argv[1] if len(sys.argv) > 1 else "game.db"
c = sqlite3.connect(db)
sorok = c.execute("select s.id, s.name, coalesce(co.tag, '') from states s left join countries co on co.id = s.country_id").fetchall()
db_szam = 0
for sid, nev, tag in sorok:
    uj = magyar_nev(nev, tag)
    if uj != nev:
        c.execute("update states set name=? where id=?", (uj, sid))
        db_szam += 1
c.commit()
print(f"{db}: {db_szam} régió kapott magyar nevet ({len(sorok)} közül).")

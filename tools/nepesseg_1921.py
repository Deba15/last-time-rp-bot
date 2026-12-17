"""Régiók népességének újraosztása az országon belül a HOI4 manpower arányában.

A vilag_1921.py kategóriasúlyai néhol képtelen számokat adtak (pl. Szindh 28 M,
Seychelle-szigetek 1,1 M). Itt az ország össznépessége nem változik, csak az, hogy
régiói között hogyan oszlik el: a HOI4 1936-os manpower értéke lényegében a régió
lakossága, ezt használjuk aránynak. A kina_1921 és orosz_1921 kézi régiószámai
változatlanok maradnak.

    python -X utf8 tools/nepesseg_1921.py game.db [további.db ...]
"""
import glob
import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(__file__))
from kina_1921 import FIXED_POP  # noqa: E402
from orosz_1921 import SPLITS  # noqa: E402

HOI4 = "C:/Program Files (x86)/Steam/steamapps/common/Hearts of Iron IV"
FIXED = set(FIXED_POP) | {h for *_r, pops in SPLITS.values() for h in pops}


def manpower():
    out = {}
    for f in glob.glob(os.path.join(HOI4, "history", "states", "*.txt")):
        t = re.sub(r"#.*", "", open(f, encoding="utf-8-sig", errors="ignore").read())
        i = re.search(r"\bid\s*=\s*(\d+)", t)
        m = re.search(r"\bmanpower\s*=\s*(\d+)", t)
        if i and m:
            out[int(i.group(1))] = max(int(m.group(1)), 1000)
    return out


def apply(db_path, mp):
    c = sqlite3.connect(db_path)
    cur = c.cursor()
    changed = 0
    for cid, tag in cur.execute("select id, tag from countries").fetchall():
        sts = cur.execute("select id, hoi4_state_id, current_population from states where country_id=?",
                          (cid,)).fetchall()
        free = [(sid, h, p) for sid, h, p in sts if h not in FIXED]
        if not free:
            continue
        total = sum(p or 0 for _, _, p in free)
        wsum = sum(mp.get(h, 1000) for _, h, _ in free)
        for sid, h, p in free:
            new = int(total * mp.get(h, 1000) / wsum)
            if new != p:
                changed += 1
            cur.execute("update states set current_population=?, base_population=? where id=?", (new, new, sid))
    c.commit()
    c.close()
    print(f"{db_path}: {changed} régió népessége változott")


if __name__ == "__main__":
    mp = manpower()
    for db in sys.argv[1:]:
        apply(db, mp)

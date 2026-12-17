"""1921-es kezdő technológiák beírása (simulation/tech_tree.start_techs_1921).

Minden ország kutatott technológiáit és futó projektjeit lecseréli a kezdőállapotra.
A bot legyen leállítva. Használat: python tools/kutatas_1921.py [db ...]
(alapból game.db + backups/*.db)
"""
import glob
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from simulation.tech_tree import BRANCHES, branch_level, branch_progress, start_techs_1921  # noqa: E402

DDL = [
    """CREATE TABLE IF NOT EXISTS researched_techs (
        id INTEGER PRIMARY KEY, country_id INTEGER NOT NULL REFERENCES countries(id),
        tech_key VARCHAR NOT NULL, researched_round INTEGER DEFAULT 0,
        CONSTRAINT uq_country_tech UNIQUE (country_id, tech_key))""",
    "CREATE INDEX IF NOT EXISTS ix_researched_techs_country_id ON researched_techs (country_id)",
    """CREATE TABLE IF NOT EXISTS tech_projects (
        id INTEGER PRIMARY KEY, country_id INTEGER NOT NULL REFERENCES countries(id),
        tech_key VARCHAR NOT NULL, progress_rp FLOAT DEFAULT 0.0, required_rp FLOAT NOT NULL,
        is_licensed BOOLEAN DEFAULT 0,
        CONSTRAINT uq_country_tech_project UNIQUE (country_id, tech_key))""",
    "CREATE INDEX IF NOT EXISTS ix_tech_projects_country_id ON tech_projects (country_id)",
    """CREATE TABLE IF NOT EXISTS research_profiles (
        id INTEGER PRIMARY KEY, country_id INTEGER NOT NULL UNIQUE REFERENCES countries(id),
        infantry_weapons INTEGER DEFAULT 1, armor_mechanization INTEGER DEFAULT 1,
        aviation_radar INTEGER DEFAULT 1, naval_engineering INTEGER DEFAULT 1,
        industry_logistics INTEGER DEFAULT 1, rocketry_nuclear INTEGER DEFAULT 1,
        electronics_intel INTEGER DEFAULT 1, economy_medicine INTEGER DEFAULT 1,
        research_focus VARCHAR DEFAULT 'balanced')""",
]


def apply(path):
    db = sqlite3.connect(path)
    for q in DDL:
        db.execute(q)
    rows = db.execute("select c.id, c.tag, l.tag from countries c left join countries l on l.id = c.overlord_id").fetchall()
    total = 0
    for cid, tag, lord in rows:
        have = start_techs_1921(tag, lord)
        db.execute("delete from researched_techs where country_id=?", (cid,))
        db.execute("delete from tech_projects where country_id=?", (cid,))
        db.executemany("insert into researched_techs (country_id, tech_key, researched_round) values (?,?,0)",
                       [(cid, k) for k in sorted(have)])
        total += len(have)
        if not db.execute("select 1 from research_profiles where country_id=?", (cid,)).fetchone():
            db.execute("insert into research_profiles (country_id, research_focus) values (?, 'balanced')", (cid,))
        lv = {b: branch_level(d, t) for b, (d, t) in branch_progress(have).items()}
        db.execute("update research_profiles set " + ", ".join(f"{b}=?" for b in BRANCHES) + " where country_id=?",
                   [lv[b] for b in BRANCHES] + [cid])
    db.commit()
    db.close()
    print(f"{os.path.relpath(path, ROOT)}: {len(rows)} ország, {total} kezdő technológia")


if __name__ == "__main__":
    dbs = sys.argv[1:] or [os.path.join(ROOT, "game.db")] + sorted(glob.glob(os.path.join(ROOT, "backups", "*.db")))
    for d in dbs:
        apply(d)

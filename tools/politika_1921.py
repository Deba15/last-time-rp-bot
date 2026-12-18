"""1921-es államformák, választási rendszerek és pártok beírása (simulation/politika_1921.py).

Lecseréli minden ország államformáját, pártjait és választási rendszerét, és frissíti az
államformához tartozó állandó módosítókat. A bot legyen leállítva.
Használat: python tools/politika_1921.py [db ...]   (alapból game.db + backups/*.db)
"""
import glob
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from sqlalchemy import create_engine  # noqa: E402

from database.models import Base, Election, ElectoralSystem, PoliticalParty  # noqa: E402
from simulation.politika_1921 import CHINA_CLIQUES, ELECTORAL, NO_ELECTIONS  # noqa: E402
from simulation.kina_nev import HADURI_REZSIM, PEKINGI_REZSIM  # noqa: E402
from cogs.internal_affairs import IDEOLOGY_CONFIG, PoliticalProfile  # noqa: E402


def apply(path):
    eng = create_engine("sqlite:///" + path.replace("\\", "/"))
    Base.metadata.create_all(eng, tables=[ElectoralSystem.__table__, PoliticalParty.__table__, Election.__table__,
                                          PoliticalProfile.__table__])
    eng.dispose()
    db = sqlite3.connect(path)
    if "last_emergency_round" not in {r[1] for r in db.execute("pragma table_info(political_profiles)")}:
        db.execute("alter table political_profiles add column last_emergency_round INTEGER DEFAULT -10")
    countries = db.execute("select c.id, c.tag, c.subject_type, l.name from countries c "
                           "left join countries l on l.id = c.overlord_id").fetchall()
    rnd = (db.execute("select current_round from game_states limit 1").fetchone() or [0])[0]
    for t in ("elections", "political_parties", "electoral_systems"):
        db.execute(f"delete from {t}")
    n_el = n_party = 0
    for cid, tag, sub, lord in countries:
        if tag in ELECTORAL:
            d = ELECTORAL[tag]
            gov, regime, has = d["gov"], d["regime"], True
            banned = set(d.get("banned", []))
            for short, name, ideo, share, ruling in d["parties"]:
                db.execute("insert into political_parties (country_id, short, name, ideology, support, seats, in_government,"
                           " is_banned, founded_round, last_campaign_round) values (?,?,?,?,?,?,?,?,0,-1)",
                           (cid, short, name, ideo, 0.0 if short in banned else share,
                            0, int(ruling and short not in banned), int(short in banned)))
                n_party += 1
            ruling_name = " – ".join(p[0] for p in d["parties"] if p[4])
            db.execute("insert into electoral_systems (country_id, regime, has_elections, system, seats_total, cycle_years,"
                       " next_election_year, last_election_year, suffrage, rigging) values (?,?,1,?,?,?,?,NULL,?,?)",
                       (cid, regime, d["system"], d["seats"], d["cycle"], d["next"], d.get("suffrage", ""),
                        float(d.get("rigged", 0))))
            n_el += 1
        else:
            if tag in NO_ELECTIONS:
                gov, regime, ruling_name, _ideo = NO_ELECTIONS[tag]
            elif tag in CHINA_CLIQUES:
                gov, ruling_name = "authoritarian", CHINA_CLIQUES[tag]
                regime = PEKINGI_REZSIM if tag == "CHI" else HADURI_REZSIM
            elif sub == "colony":
                gov, regime, ruling_name = "authoritarian", f"Gyarmati közigazgatás ({lord})", "Gyarmati kormányzó"
            else:
                gov, regime, ruling_name = "authoritarian", f"Protektorátus ({lord})", "Helyi uralkodó a védnök felügyelete alatt"
            db.execute("insert into electoral_systems (country_id, regime, has_elections, system, seats_total, cycle_years,"
                       " suffrage, rigging) values (?,?,0,'arányos',0,4,'',0)", (cid, regime))
        db.execute("update countries set government_type=? where id=?", (gov, cid))
        if not db.execute("select 1 from political_profiles where country_id=?", (cid,)).fetchone():
            db.execute("insert into political_profiles (country_id, political_power, ruling_party, opposition_strength,"
                       " last_emergency_round) values (?, 50, ?, 0.2, -10)", (cid, ruling_name[:80]))
        else:
            db.execute("update political_profiles set ruling_party=? where country_id=?", (ruling_name[:80], cid))
        # államformához tartozó állandó módosítók (mint a /belpolitika reform)
        db.execute("update modifiers set is_active=0 where country_id=? and is_active=1 and name like '[IDEOLOGY]%'", (cid,))
        cfg = IDEOLOGY_CONFIG.get(gov, IDEOLOGY_CONFIG["democracy"])
        for mtype, val in cfg["mods"]:
            db.execute("insert into modifiers (country_id, name, modifier_type, value, description, applied_round,"
                       " expires_round, is_active) values (?,?,?,?,?,?,NULL,1)",
                       (cid, f"[IDEOLOGY] {cfg['label']}", mtype, val, cfg["desc"], rnd))
    db.commit()
    govs = dict(db.execute("select government_type, count(*) from countries group by government_type").fetchall())
    db.close()
    print(f"{os.path.relpath(path, ROOT)}: {len(countries)} ország, {n_el} választásos, {n_party} párt, államformák: {govs}")


if __name__ == "__main__":
    dbs = sys.argv[1:] or [os.path.join(ROOT, "game.db")] + sorted(glob.glob(os.path.join(ROOT, "backups", "*.db")))
    for d in dbs:
        apply(d)

"""Kína 1921 januárjában: hadúr-klikkek a HOI4-es régiókra.

A vilag_1921.py után kell futtatni (a bot álljon le):
    python -X utf8 tools/kina_1921.py game.db [további.db ...]

A CHI a pekingi (Beiyang) kormány, amelyet ekkor a Zhili-klikk tart. Az új klikkek
a CHI ország-sorának és szektorainak másolataként jönnek létre, játékos nélkül.
Külső-Mongólia az Anhui-klikk megszálló seregéé (Hszü Su-cseng csapatai), a keleti részt
(Dornod) Ungern-Sternberg tartja (lásd orosz_1921.py). A MON ország régió nélkül marad.
Tibet (TIB) de facto független, Japán Csingtaója marad.
"""
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(__file__))
from vilag_1921 import CAT_POP, K, WEIGHT_EXP  # noqa: E402

# tag: (név, szín, népesség millióban, GDP/fő, HOI4 state ID-k)
CLIQUES = {
    "CHI": ("Republic of China (Zhili)", "#2f8f4e", 190.0, 560,
            [597, 1038, 614, 608, 1039, 609, 607, 620, 1036, 606, 598, 1035, 1034, 600, 749]),
    "FNG": ("Fengtian Clique", "#b5173a", 27.0, 650,
            [328, 610, 714, 715, 716, 717, 761, 611, 612, 1043, 621]),
    # Külső-Mongólia 1921 januárjában az anhui megszálló sereg kezén (Urgát Ungern csak februárban veszi be)
    "ANH": ("Anhui Clique", "#1f3c9e", 37.0, 650, [596, 595, 613, 330, 817, 818, 820]),
    "SHX": ("Shanxi Clique", "#8a4b12", 11.0, 550, [615]),
    "SHN": ("Shaan Clique", "#5b2a8e", 9.5, 500, [744, 622, 1032, 1046, 746]),
    "XSM": ("Ma Clique", "#b5470f", 5.5, 450, [283, 616, 1040, 1044, 1045, 756]),
    "NHC": ("Ninghai Clique", "#1e6b3a", 1.0, 450, [604, 754, 755, 753]),
    "SIK": ("Xinjiang Clique", "#7a6b55", 2.4, 450, [287, 617, 618, 619, 759, 1042]),
    "KUM": ("Kumul Khanate", "#3b4fc4", 0.12, 400, [760]),  # Hami (Dabancheng régió), autonóm kánság
    "CQC": ("Chongqing Clique", "#3e7a8a", 50.0, 500, [1037, 1041, 605]),
    "KNG": ("Kang Clique", "#b8902a", 1.5, 400, [752, 751]),
    "YUN": ("Yunnan Clique", "#7a4033", 21.0, 480, [325, 747, 603, 748]),
    "HNC": ("Hunan Clique", "#b39b2a", 28.0, 520, [602, 750]),
    "GXC": ("Old Guangxi Clique", "#5a7a1a", 12.0, 500, [599, 594]),
    "GDC": ("Guangdong Clique", "#8a4f12", 33.0, 600, [592, 593, 591, 1033]),
}


# Régiónkénti népesség ezer főben (1920-as évekbeli tartományi becslések alapján).
# Ha egy klikk minden régiója itt van, a klikk népessége ezek összege.
FIXED_POP = {k: v * 1000 for k, v in {
    # Zhili / pekingi kormány
    608: 2000, 614: 14000, 609: 7000, 1039: 2500, 597: 16000, 1038: 14000, 607: 30000,
    620: 17000, 1036: 10000, 606: 15000, 749: 5000, 598: 16000, 1035: 6000, 1034: 11000, 600: 24000,
    # Külső-Mongólia (anhui megszállás; Dornod: Ungern)
    330: 200, 818: 120, 819: 100, 820: 150, 817: 80,
    # Fengtian
    716: 9000, 715: 4000, 328: 6000, 714: 2000, 717: 1500, 761: 150, 610: 2500, 611: 1000,
    612: 150, 1043: 100, 621: 1500,
    # Anhui (Zhejiang, Fujian, Sanghaj)
    596: 21000, 595: 13000, 613: 2500,
    # Shanxi, Shaan, Ma, Ninghai
    615: 11000, 744: 6000, 622: 1000, 1032: 1000, 1046: 800, 746: 300,
    283: 1800, 1044: 900, 616: 800, 1045: 900, 756: 400, 1040: 50,
    604: 400, 755: 100, 754: 150, 753: 350,
    # Hszincsiang, Kumul
    617: 500, 618: 400, 619: 600, 1042: 500, 287: 350, 759: 50, 760: 120,
    # Szecsuán (Chongqing), Kang
    1041: 20000, 1037: 18000, 605: 12000, 752: 600, 751: 900,
    # Yunnan (Guizhouval), Hunan, Guangxi, Guangdong
    325: 7000, 747: 3000, 603: 7000, 748: 4000, 602: 18000, 750: 10000,
    599: 6500, 594: 5500, 592: 12000, 593: 14000, 1033: 4500, 591: 2500,
}.items()}


def apply(db_path):
    c = sqlite3.connect(db_path)
    cur = c.cursor()
    cols = [r[1] for r in cur.execute("pragma table_info(countries)")]
    tag_id = {t: i for t, i in cur.execute("select tag, id from countries")}
    chi_row = dict(zip(cols, cur.execute("select * from countries where tag='CHI'").fetchone()))
    chi_secs = cur.execute("select name, output, employment, growth_rate, efficiency, tax_contribution "
                           "from sectors where country_id=?", (tag_id["CHI"],)).fetchall()
    chi_sec_sum = sum(s[1] or 0 for s in chi_secs) or 1.0

    # új klikkek létrehozása a CHI másolataként
    for tag, (name, *_rest) in CLIQUES.items():
        if tag in tag_id:
            cur.execute("update countries set name=? where tag=?", (name, tag))
            continue
        row = dict(chi_row)
        row.pop("id")
        row.update(tag=tag, name=name, discord_user_id=None, is_active=0)
        keys = list(row)
        cur.execute(f"insert into countries ({','.join(keys)}) values ({','.join('?' * len(keys))})",
                    [row[k] for k in keys])
        tag_id[tag] = cur.lastrowid
        for s in chi_secs:
            cur.execute("insert into sectors (country_id, name, output, employment, growth_rate, efficiency, "
                        "tax_contribution) values (?,?,?,?,?,?,?)", (tag_id[tag], *s))

    # régiók, népesség, GDP
    for tag, (name, color, pop_m, pc, sids) in CLIQUES.items():
        cid = tag_id[tag]
        cur.execute(f"update states set country_id=? where hoi4_state_id in ({','.join('?' * len(sids))})",
                    [cid, *sids])
        sts = cur.execute("select id, category, hoi4_state_id from states where country_id=?", (cid,)).fetchall()
        total = 0
        rest_pop = pop_m * 1e6
        for sid, _cat, hid in sts:
            if hid in FIXED_POP:
                p = FIXED_POP[hid]
                rest_pop -= p
                total += p
                cur.execute("update states set current_population=?, base_population=? where id=?", (p, p, sid))
        w = {sid: CAT_POP.get(cat or "", 250_000) ** WEIGHT_EXP for sid, cat, hid in sts if hid not in FIXED_POP}
        tw = sum(w.values()) or 1.0
        for sid in w:
            p = int(rest_pop * w[sid] / tw)
            total += p
            cur.execute("update states set current_population=?, base_population=? where id=?", (p, p, sid))
        old_gdp, old_tre = cur.execute("select gdp, treasury from countries where id=?", (cid,)).fetchone()
        gdp = total * pc * K
        tre = (old_tre or 0) * gdp / old_gdp if old_gdp else gdp * 0.15
        cur.execute("update countries set gdp=?, treasury=?, total_population=? where id=?",
                    (round(gdp, 2), round(tre, 2), total, cid))
        secs = cur.execute("select id, output from sectors where country_id=?", (cid,)).fetchall()
        ssum = sum(o or 0 for _, o in secs) or 1.0
        for sec_id, o in secs:
            cur.execute("update sectors set output=? where id=?", (round(gdp * (o or 0) / ssum, 2), sec_id))

    # régió nélkül maradt országok (pl. MON): népesség 0, minimális GDP
    for cid, gdp in cur.execute("select id, gdp from countries c where not exists "
                                "(select 1 from states s where s.country_id=c.id) and total_population>0").fetchall():
        cur.execute("update countries set total_population=0, gdp=1000000, treasury=0 where id=?", (cid,))
        secs = cur.execute("select id, output from sectors where country_id=?", (cid,)).fetchall()
        ssum = sum(o or 0 for _, o in secs) or 1.0
        for sec_id, o in secs:
            cur.execute("update sectors set output=? where id=?", (round(1e6 * (o or 0) / ssum, 2), sec_id))

    left = cur.execute("select s.hoi4_state_id, s.name from states s join countries c on c.id=s.country_id "
                       "where c.tag='CHI' and s.hoi4_state_id not in (%s)" % ",".join(map(str, CLIQUES["CHI"][4]))
                       ).fetchall()
    c.commit()
    c.close()
    print(f"{db_path}: kész. CHI-nél maradt, listán kívüli régió: {left or 'nincs'}")


def add_colors(map_dir):
    p = os.path.join(map_dir, "colors.json")
    colors = json.load(open(p, encoding="utf-8"))
    for tag, (_n, color, *_r) in CLIQUES.items():
        colors[tag] = color
    json.dump(colors, open(p, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    for db in sys.argv[1:]:
        apply(db)
    add_colors(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "map"))

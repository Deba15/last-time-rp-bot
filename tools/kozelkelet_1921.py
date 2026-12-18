"""A Közel-Kelet 1921 januárjában (a felhasználó térképe alapján).

Az orosz_1921.py és az alattvalok_1921.py után kell futtatni (a bot álljon le):
    python -X utf8 tools/kozelkelet_1921.py game.db [további.db ...]

Mit csinál:
  - Arábia: a HOI4-es Szaúd-Arábiából a Nedzsd Szultánság marad; a Hidzsázi Királyság
    (Medina, Mekka–Dzsidda, Tabuk), a Rasídi Dzsebel Sammar (Háil = HOI4 al-Kaszím) és az
    Idríszida Asír (Nadzsrán) külön ország; Dzsauf és a Rub el-Háli gazdátlan sivatag.
  - Omán: a belső Omán az Ománi Imámság (Szíbi szerződés, 1920); Maszkat brit védnökség marad.
  - Anatólia: Antalya olasz zóna, a Marás–Antep sáv (Malatya) a francia Szíriáé, Mersin török, Konstantinápoly brit megszállás alatt.

Az új országok a forrásország (SAU, OMA) sorának és szektorainak másolatai, játékos nélkül.
A régiót kapó és vesztő országok GDP-je a régió lakossága × a forrásország egy főre jutó
GDP-je szerint változik. Idempotens: újrafuttatva ugyanazt az állapotot adja.
"""
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from data.penznemek_1921 import PENZNEM  # noqa: E402

# tag: (név, szín, forrás-tag, GDP/fő szorzó, {HOI4 state ID: népesség ezer főben})
UJ = {
    "HEJ": ("Hidzsázi Királyság", "#c8a018", "SAU", 1.3, {679: 250, 856: 500, 855: 50}),
    "SHM": ("Dzsebel Sammar Emirátus", "#a8789a", "SAU", 0.9, {857: 250}),  # Háil (HOI4: al-Kaszím)
    "ASR": ("Asíri Idríszida Emirátus", "#c9b07a", "SAU", 0.8, {858: 150}),
    "IMO": ("Ománi Imámság", "#d6bf8c", "OMA", 0.7, {1015: 150}),
}
# meglévő országok közötti átadás: (régió, új gazda)
# Antalya olasz zóna; a Marás–Antep sáv (HOI4: Malatya) francia, Mersin török (a GM döntése alapján);
# Konstantinápoly brit megszállás alatt (a HOI4 Izmit régiója a
# Fekete-tenger partján messze keletre nyúlik, ezért török marad).
ATAD = [(342, "ITA"), (345, "TUR"), (344, "SYR"), (797, "ENG"), (347, "TUR")]
# az átadott anatóliai régiók egy főre jutó GDP-je (vilag_1921: TUR 900 $ × K 0,55)
ANATOLIA_PCAP = 495.0
# gazdátlan sivatag (a referenciatérképeken fehér): a Nefúd és Dzsauf, valamint a Rub el-Háli
GAZDATLAN = [854, 678]
SAU_NEV = "Nedzsd Szultánság"


def _skalaz(cur, cid, gdp):
    secs = cur.execute("select id, output from sectors where country_id=?", (cid,)).fetchall()
    ssum = sum(o or 0 for _, o in secs) or 1.0
    for sec_id, o in secs:
        cur.execute("update sectors set output=? where id=?", (round(gdp * (o or 0) / ssum, 2), sec_id))


def apply(db_path):
    c = sqlite3.connect(db_path)
    cur = c.cursor()
    cols = [r[1] for r in cur.execute("pragma table_info(countries)")]
    tag_id = {t: i for t, i in cur.execute("select tag, id from countries")}

    def sor(t):
        return dict(zip(cols, cur.execute("select * from countries where tag=?", (t,)).fetchone()))

    def pcap(t):
        r = sor(t)
        return r["gdp"] / max(r["total_population"], 1), (r["treasury"] or 0) / r["gdp"] if r["gdp"] else 0.15

    def allapot(t, d_pop, d_gdp):
        r = sor(t)
        pop = cur.execute("select sum(current_population) from states where country_id=?", (r["id"],)).fetchone()[0] or 0
        gdp = max(r["gdp"] + d_gdp, 0)
        tre = (r["treasury"] or 0) / r["gdp"] if r["gdp"] else 0.15
        cur.execute("update countries set gdp=?, treasury=?, total_population=? where id=?",
                    (round(gdp, 2), round(gdp * tre, 2), pop, r["id"]))
        _skalaz(cur, r["id"], gdp)

    # 1. meglévő országok közötti átadás
    for hid, uj in ATAD:
        sid, regi_id, pop = cur.execute("select id, country_id, current_population from states where hoi4_state_id=?",
                                        (hid,)).fetchone()
        regi = next(t for t, i in tag_id.items() if i == regi_id)
        if regi == uj:
            continue
        p = ANATOLIA_PCAP  # egységes érték, hogy az ide-oda mozgatás ne csúsztassa el a GDP-t
        cur.execute("update states set country_id=? where id=?", (tag_id[uj], sid))
        allapot(regi, -pop, -pop * p)
        allapot(uj, pop, pop * p)

    # 2. új országok
    forras = {s: (sor(s), cur.execute("select name, output, employment, growth_rate, efficiency, tax_contribution "
                                      "from sectors where country_id=?", (tag_id[s],)).fetchall(), *pcap(s))
              for s in {v[2] for v in UJ.values()}}
    for tag, (nev, _szin, s, szorzo, nepek) in UJ.items():
        srow, ssecs, sp, stre = forras[s]
        if tag in tag_id:
            cur.execute("update countries set name=? where tag=?", (nev, tag))
        else:
            row = dict(srow)
            row.pop("id")
            row.update(tag=tag, name=nev, discord_user_id=None, is_active=0, overlord_id=None,
                       subject_type=None, autonomy=None, tribute_rate=None)
            keys = [k for k in row if k in cols]
            cur.execute(f"insert into countries ({','.join(keys)}) values ({','.join('?' * len(keys))})",
                        [row[k] for k in keys])
            tag_id[tag] = cur.lastrowid
            for sec in ssecs:
                cur.execute("insert into sectors (country_id, name, output, employment, growth_rate, efficiency, "
                            "tax_contribution) values (?,?,?,?,?,?,?)", (tag_id[tag], *sec))
        cid = tag_id[tag]
        osszes = 0
        for hid, p_k in nepek.items():
            p = p_k * 1000
            osszes += p
            cur.execute("update states set country_id=?, current_population=?, base_population=? where hoi4_state_id=?",
                        (cid, p, p, hid))
        gdp = osszes * sp * szorzo
        cur.execute("update countries set gdp=?, treasury=?, total_population=? where id=?",
                    (round(gdp, 2), round(gdp * stre, 2), osszes, cid))
        _skalaz(cur, cid, gdp)

    # 3. gazdátlan sivatag
    for hid in GAZDATLAN:
        cur.execute("update states set country_id=NULL where hoi4_state_id=?", (hid,))

    # 4. a forrásországok maradéka változatlan egy főre jutó GDP-vel
    for s, (srow, _secs, sp, stre) in forras.items():
        pop = cur.execute("select sum(current_population) from states where country_id=?", (srow["id"],)).fetchone()[0]
        gdp = pop * sp
        cur.execute("update countries set gdp=?, treasury=?, total_population=? where id=?",
                    (round(gdp, 2), round(gdp * stre, 2), pop, srow["id"]))
        _skalaz(cur, srow["id"], gdp)
    cur.execute("update countries set name=? where tag='SAU' and name in ('Saudi Arabia', 'Szaúd-Arábia')", (SAU_NEV,))

    # pénznem az 1921-es táblából (a sor a forrásországtól másolódott)
    for tag in UJ:
        if tag in PENZNEM:
            cur.execute("update countries set currency_name=?, currency_symbol=? where tag=?", (*PENZNEM[tag], tag))

    c.commit()
    tagek = [*UJ, "SAU", "OMA", "TUR", "ITA", "SYR"]
    out = cur.execute("select tag, name, total_population, gdp from countries where tag in (%s)"
                      % ",".join("?" * len(tagek)), tagek).fetchall()
    c.close()
    print(f"{db_path}: kész")
    for t, n, p, g in out:
        print(f"  {t} {n}: {p / 1e6:.2f} M fő, {g / 1e9:.2f} Mrd GDP")


def add_colors(map_dir):
    p = os.path.join(map_dir, "colors.json")
    colors = json.load(open(p, encoding="utf-8"))
    for tag, (_n, szin, *_r) in UJ.items():
        colors[tag] = szin
    colors["SAU"] = "#7f9a2a"  # Nedzsd: olajzöld, hogy elváljon a török és sziámi színtől
    json.dump(colors, open(p, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    for db in sys.argv[1:]:
        apply(db)
    add_colors(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "map"))

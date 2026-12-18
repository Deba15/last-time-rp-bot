"""A régiók etnikai és vallási megoszlását beírja a data/map/ethno.json "m" kulcsába.

    python -X utf8 tools/etno_megoszlas.py

Bemenet: data/etno_megoszlas_1921.py (régiónkénti becslés). A meglévő ethno.json "s" kulcsa
(régiónként a többségi nép és vallás) a megoszlás legnagyobb tételére frissül, a "g"/"r"
(nevek és színek) kiegészül az új népekkel és vallásokkal. Csak a térkép adatfájlját írja,
a játék adatbázisához nem nyúl.
"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from data.etno_megoszlas_1921 import M, UJ_NEPEK, UJ_VALLASOK  # noqa: E402
from etno_1921 import NEP, SZIN  # noqa: E402

P = os.path.join(ROOT, "data", "map", "ethno.json")


def parse(text):
    """'ROM 65 HUN 17' -> [['ROM', 66], ['HUN', 17], ...] 100-ra arányosítva, csökkenő sorrendben."""
    if not text:
        return None
    t = text.split()
    pairs = [(t[i], float(t[i + 1])) for i in range(0, len(t), 2)]
    total = sum(v for _, v in pairs)
    out = {}
    for k, v in pairs:
        out[k] = out.get(k, 0.0) + v * 100.0 / total
    lst = sorted(([k, round(v, 1)] for k, v in out.items()), key=lambda x: -x[1])
    return lst


def main():
    d = json.load(open(P, encoding="utf-8"))
    colors = json.load(open(os.path.join(ROOT, "data", "map", "colors.json"), encoding="utf-8"))
    nepek = {**{k: (v[0], v[1]) for k, v in NEP.items()}, **{k: (v[0], v[1]) for k, v in UJ_NEPEK.items()}}
    vallasok = set(d["r"]) | set(UJ_VALLASOK)
    for k, (nev, szin) in UJ_VALLASOK.items():
        d["r"][k] = [nev, szin]

    hibak, m = [], {}
    for hid, (e_txt, r_txt) in M.items():
        key = str(hid)
        if key not in d["s"]:
            hibak.append(f"{hid}: nincs ilyen régió az ethno.json-ban")
            continue
        e, r = parse(e_txt), parse(r_txt)
        for k, _ in e or []:
            if k not in nepek:
                hibak.append(f"{hid}: ismeretlen nép {k}")
        for k, _ in r or []:
            if k not in vallasok:
                hibak.append(f"{hid}: ismeretlen vallás {k}")
        old_e, old_r = d["s"][key]
        if e is None:
            e = [[old_e, 100.0]]
        if r is None:
            # a nép-megoszlásból: minden nép a saját alapvallását hozza
            acc = {}
            for k, v in e:
                rel = old_r if k == old_e else nepek.get(k, (None, old_r))[1]
                acc[rel] = acc.get(rel, 0.0) + v
            r = sorted(([k, round(v, 1)] for k, v in acc.items()), key=lambda x: -x[1])
        d["s"][key] = [e[0][0], r[0][0]]
        m[key] = [e, r]
    if hibak:
        print("\n".join(hibak))
        sys.exit(1)

    used = {e for e, _ in d["s"].values()} | {k for e, _ in m.values() for k, _ in e}
    for g in sorted(used):
        if g not in d["g"]:
            szin = UJ_NEPEK[g][2] if g in UJ_NEPEK else SZIN.get(g) or colors.get(g) or "#888888"
            d["g"][g] = [nepek[g][0], szin]
    d["m"] = m
    json.dump(d, open(P, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    valtozott = sum(1 for k, (e, r) in m.items())
    print(f"{valtozott} régió megoszlása kiírva -> {P}")


if __name__ == "__main__":
    main()

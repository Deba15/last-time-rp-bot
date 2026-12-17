"""A HOI4 technológiai fájlaiból kinyeri a kutatási fát -> data/tech_hoi4.json

Kimenet: technológiák (ág, rácspozíció, HOI4-év, átskálázott év, előfeltételek, kizáró párok,
angol név) és az országok HOI4-es 1936-os kezdő technológiái.
A magyar neveket és a hatásokat a simulation/tech_tree.py teszi hozzá.

Használat: python tools/tech_hoi4.py   (a HOI4 telepítési útvonala lent van)
"""
import glob
import json
import os
import re

HOI4 = r"C:/Program Files (x86)/Steam/steamapps/common/Hearts of Iron IV"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FILES = ["infantry.txt", "support.txt", "artillery.txt", "armor.txt", "air_techs.txt",
         "naval.txt", "industry.txt", "electronic_mechanical_engineering.txt"]

FOLDER_BRANCH = {
    "infantry_folder": "infantry_weapons", "support_folder": "infantry_weapons",
    "artillery_folder": "infantry_weapons", "armour_folder": "armor_mechanization",
    "air_techs_folder": "aviation_radar", "naval_folder": "naval_engineering",
    "industry_folder": "industry_logistics", "electronics_folder": "electronics_intel",
}
# az elektronika mappán belül ezek a rakéta- és atomprogramhoz tartoznak
ROCKET_NUKE = re.compile(r"rocket|jet_engine|atomic|nuclear|nukes|_missile|guided")

TOK = re.compile(r'"[^"]*"|[{}=<>]|[^\s{}=<>"]+')


def parse(text):
    text = re.sub(r"#[^\n]*", "", text)
    toks = TOK.findall(text)
    i = 0

    def block():
        nonlocal i
        out = []
        while i < len(toks):
            t = toks[i]
            if t == "}":
                i += 1
                return out
            if i + 1 < len(toks) and toks[i + 1] in ("=", "<", ">"):
                i += 2
                if toks[i] == "{":
                    i += 1
                    v = block()
                else:
                    v = toks[i].strip('"')
                    i += 1
                out.append((t, v))
            elif t == "{":
                i += 1
                out.append((None, block()))
            else:
                out.append((t, None))
                i += 1
        return out

    return block()


def get(b, k, d=None):
    for kk, v in b:
        if kk == k:
            return v
    return d


def getall(b, k):
    return [v for kk, v in b if kk == k]


def cond_ok(block, negated=False):
    """Az alapjáték (DLC nélküli) fáját vesszük: a 'NOT = { has_dlc }' feltétel jó,
    a pozitív has_dlc, különleges projekt, 'always = no' és bármi más országfeltétel nem."""
    if block is None:
        return True
    for k, v in block:
        if k == "NOT" and isinstance(v, list):
            if not all(kk == "has_dlc" for kk, _ in v):
                return False
            continue
        if k in ("ROOT", "OR", "AND") and isinstance(v, list):
            if not cond_ok(v, negated):
                return False
            continue
        if k == "has_dlc":
            return False
        return False
    return True


def remap_year(y):
    """A HOI4 1936-os indulásra van hangolva; a mi játékunk 1921–1949.
    1918 marad, 1934 -> 1927, 1936 -> 1929, utána évente +2 (1944 -> 1945)."""
    if y <= 1918:
        return y
    if y < 1936:
        return 1918 + round((y - 1918) * 11 / 18)
    return 1929 + (y - 1936) * 2


def num(v, vars_):
    if isinstance(v, str) and v.startswith("@"):
        return float(vars_.get(v, 0))
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def load_loc():
    loc = {}
    for f in glob.glob(os.path.join(HOI4, "localisation", "english", "*.yml")):
        for line in open(f, encoding="utf-8-sig", errors="ignore"):
            m = re.match(r'\s*([A-Za-z0-9_]+):\d*\s*"(.*)"', line)
            if m:
                loc.setdefault(m.group(1), m.group(2))
    return loc


def main():
    loc = load_loc()
    techs = {}
    for fn in FILES:
        root = parse(open(os.path.join(HOI4, "common", "technologies", fn), encoding="utf-8-sig").read())
        body = get(root, "technologies") or []
        vars_ = {k: v for k, v in body if k and k.startswith("@")}
        for key, b in body:
            if not key or key.startswith("@") or not isinstance(b, list):
                continue
            if not all(cond_ok(get(b, k)) for k in ("allow_branch", "allow")):
                continue  # DLC-hez, különleges projekthez vagy fókuszhoz kötött ág
            folder = get(b, "folder")
            if not folder:
                continue
            fname = get(folder, "name")
            pos = get(folder, "position") or []
            branch = FOLDER_BRANCH.get(fname)
            if not branch:
                continue
            if branch == "electronics_intel" and ROCKET_NUKE.search(key):
                branch = "rocketry_nuclear"
            y = int(num(get(b, "start_year", 1936), {}))
            leads = []
            for p in getall(b, "path"):
                t = get(p, "leads_to_tech")
                if t:
                    leads.append(t)
            xor = []
            for x in getall(b, "xor") + getall(b, "XOR"):
                xor += [k for k, _ in x if k]
            name = loc.get(key) or loc.get(key + "_short") or key
            techs[key] = {
                "branch": branch, "folder": fname, "file": fn,
                "x": num(get(pos, "x", 0), vars_), "y": num(get(pos, "y", 0), vars_),
                "hoi4_year": y, "year": remap_year(y),
                "cost": float(get(b, "research_cost", 1) or 1),
                "leads": leads, "xor": xor, "en": re.sub(r"§.|\$.*?\$", "", name),
            }
    # előfeltételek: bármelyik bevezető ág elég (HOI4-szabály)
    for k, t in techs.items():
        t["req"] = sorted(p for p, pt in techs.items() if k in pt["leads"])
    for t in techs.values():
        t["leads"] = [x for x in t["leads"] if x in techs]
        t["xor"] = [x for x in t["xor"] if x in techs]

    # az országok HOI4-es kezdő technológiái (1936-os history fájlok, minden blokkból)
    start = {}
    for f in glob.glob(os.path.join(HOI4, "history", "countries", "*.txt")):
        tag = os.path.basename(f)[:3]
        txt = open(f, encoding="utf-8-sig", errors="ignore").read()
        have = set()
        for m in re.finditer(r"set_technology\s*=\s*\{([^}]*)\}", txt):
            have.update(re.findall(r"([A-Za-z0-9_]+)\s*=\s*1", m.group(1)))
        start[tag] = sorted(h for h in have if h in techs)

    out = {"techs": techs, "start_1936": start}
    p = os.path.join(ROOT, "data", "tech_hoi4.json")
    json.dump(out, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    by = {}
    for t in techs.values():
        by[t["branch"]] = by.get(t["branch"], 0) + 1
    print(len(techs), "technológia", by, "->", p)


if __name__ == "__main__":
    main()

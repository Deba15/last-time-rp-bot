"""A HOI4 technológia-képeinek kinyerése PNG-be: data/tech_icons/<kulcs>.png
és ahol van országos változat: data/tech_icons/<TAG>/<kulcs>.png

A képek a HOI4 grafikái, ezért a git nem követi őket (.gitignore). Ahol a bot fut,
ott egyszer le kell futtatni (HOI4 telepítés és Pillow kell hozzá):
    python tools/tech_ikonok.py
"""
import glob
import os
import re
import sys

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from simulation.tech_tree import TECHS  # noqa: E402

HOI4 = r"C:/Program Files (x86)/Steam/steamapps/common/Hearts of Iron IV"
OUT = os.path.join(ROOT, "data", "tech_icons")

# saját technológiák -> hasonló HOI4-kép
ALIAS = {
    "lt_rocket_theory": "experimental_rockets", "lt_liquid_rockets": "rocket_engines",
    "lt_ballistic_missile": "improved_rocket_engines", "lt_mrbm": "advanced_rocket_engines",
    "lt_icbm": "advanced_rocket_engines", "lt_nuclear_physics": "atomic_research",
    "lt_reactor": "nuclear_reactor", "lt_atomic_bomb": "nukes", "lt_nuclear_power": "nuclear_reactor",
    "lt_hbomb": "nukes", "lt_plastics": "synth_oil_experiments", "lt_fertilizer": "excavation1",
    "lt_mech_agri": "tech_trucks", "lt_hybrid_seeds": "construction2", "lt_ddt": "improved_oil_processing",
    "lt_insulin": "tech_field_hospital", "lt_sulfa": "tech_field_hospital2", "lt_bloodbank": "tech_field_hospital3",
    "lt_penicillin": "tech_field_hospital4", "lt_vaccines": "tech_field_hospital4",
    "lt_streptomycin": "tech_field_hospital3", "lt_dna": "advanced_computing_machine",
}


def sprites():
    out = {}
    for f in glob.glob(os.path.join(HOI4, "interface", "*.gfx")):
        txt = open(f, encoding="utf-8-sig", errors="ignore").read()
        for m in re.finditer(r'name\s*=\s*"(GFX_[A-Za-z0-9_]+?)_medium"\s*texturefile\s*=\s*"([^"]+)"', txt):
            out.setdefault(m.group(1)[4:], m.group(2))
    return out


def convert(src, dst):
    p = os.path.join(HOI4, src)
    if not os.path.exists(p):
        return False
    try:
        im = Image.open(p)
        im.load()
    except Exception:
        return False
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    im.convert("RGBA").save(dst, optimize=True)
    return True


def main():
    sp = sprites()
    tags = {os.path.basename(f)[:3] for f in glob.glob(os.path.join(HOI4, "history", "countries", "*.txt"))}
    n = v = 0
    missing = []
    for key in TECHS:
        name = ALIAS.get(key, key)
        if name in sp and convert(sp[name], os.path.join(OUT, key + ".png")):
            n += 1
        else:
            missing.append(key)
        for tag in tags:
            s = sp.get(f"{tag}_{name}")
            if s and convert(s, os.path.join(OUT, tag, key + ".png")):
                v += 1
    print(f"{n} kép, {v} országos változat -> {OUT}")
    if missing:
        print("nincs kép:", missing)


if __name__ == "__main__":
    main()

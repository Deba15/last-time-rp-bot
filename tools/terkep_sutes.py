"""HOI4-stílusú webtérkép adatainak előállítása (egyszer kell lefuttatni).

Bemenet: a HOI4 telepítési mappája és a kész.csv (tartomány -> állam).
Kimenet: data/map/
  stateid.png  - minden pixel: R,G = HOI4 state ID, B = típus (255 szárazföld, 64 senkiföldje, 128 tó, 0 tenger)
  terrain.jpg  - domborzat-árnyékolás + tengermélység (fél felbontás)
  geo.json     - államonként súlypont, terület, alakmomentumok, szomszédok
  colors.json  - HOI4 országszínek TAG szerint
  names.json   - HOI4 angol országnevek TAG szerint

Futtatás (PIL + numpy + scipy kell, a botnak nem):
  python tools/terkep_sutes.py "C:/Program Files (x86)/Steam/steamapps/common/Hearts of Iron IV"
"""
import csv
import json
import os
import re
import sys

import numpy as np
from PIL import Image
from scipy import ndimage

HOI4 = sys.argv[1] if len(sys.argv) > 1 else r"C:/Program Files (x86)/Steam/steamapps/common/Hearts of Iron IV"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "map")
os.makedirs(OUT, exist_ok=True)

# --- tartomány -> állam a kész.csv-ből ---
prov_state, prov_type = {}, {}
with open(os.path.join(ROOT, "kész.csv"), encoding="utf-8-sig") as f:
    for row in csv.DictReader(f, delimiter=";"):
        pid = int(row["province_id"])
        prov_type[pid] = row["type"]
        if row["state_id"].strip():
            prov_state[pid] = int(row["state_id"])

# --- definition.csv: szín -> tartomány ---
keys, pids = [], []
with open(os.path.join(HOI4, "map", "definition.csv"), encoding="latin-1") as f:
    for line in f:
        p = line.strip().split(";")
        if len(p) < 5 or not p[0].isdigit():
            continue
        pid, r, g, b = int(p[0]), int(p[1]), int(p[2]), int(p[3])
        keys.append((r << 16) | (g << 8) | b)
        pids.append(pid)
        prov_type.setdefault(pid, p[4])
order = np.argsort(keys)
keys = np.array(keys, dtype=np.int64)[order]
pids = np.array(pids, dtype=np.int64)[order]

prov = np.asarray(Image.open(os.path.join(HOI4, "map", "provinces.bmp")).convert("RGB"), dtype=np.int64)
H, W, _ = prov.shape
code = (prov[..., 0] << 16) | (prov[..., 1] << 8) | prov[..., 2]
idx = np.clip(np.searchsorted(keys, code), 0, len(keys) - 1)
pid_img = np.where(keys[idx] == code, pids[idx], 0)

maxp = int(pids.max()) + 1
lut_state = np.zeros(maxp, dtype=np.int32)
lut_kind = np.zeros(maxp, dtype=np.uint8)
for pid in range(maxp):
    t = prov_type.get(pid, "sea")
    s = prov_state.get(pid, 0)
    if t == "lake":
        lut_kind[pid] = 128
    elif t == "land":
        lut_kind[pid] = 255 if s else 64
        lut_state[pid] = s
sid = lut_state[pid_img]
kind = lut_kind[pid_img]

rgb = np.zeros((H, W, 3), dtype=np.uint8)
rgb[..., 0] = (sid >> 8) & 255
rgb[..., 1] = sid & 255
rgb[..., 2] = kind
Image.fromarray(rgb).save(os.path.join(OUT, "stateid.png"), optimize=True)

# --- domborzat ---
hm = np.asarray(Image.open(os.path.join(HOI4, "map", "heightmap.bmp")).convert("L"), dtype=np.float32)
z = ndimage.gaussian_filter(hm, 1.2)
gy, gx = np.gradient(z)
shade = np.clip(0.95 + 0.055 * (-gx - gy) - 0.0006 * np.maximum(z - 100, 0), 0.70, 1.06)
land = (kind == 255) | (kind == 64)
water = ~land
out = np.zeros((H, W, 3), dtype=np.float32)
g = np.clip(shade * 240, 0, 255)
out[land] = np.stack([g, g, g], -1)[land]
depth = np.clip((95 - z) / 60.0, 0, 1)[..., None]
shallow = np.array([96, 140, 160], np.float32)
deep = np.array([34, 62, 88], np.float32)
sea = shallow * (1 - depth) + deep * depth
out[water] = sea[water]
# tó: mindig sekély
lake = kind == 128
out[lake] = shallow * 0.95
img = Image.fromarray(out.astype(np.uint8)).resize((W // 2, H // 2), Image.LANCZOS)
img.save(os.path.join(OUT, "terrain.jpg"), quality=86)

# --- államok geometriája ---
flat = sid.ravel()
ys, xs = np.indices((H, W))
xs = xs.ravel().astype(np.float64)
ys = ys.ravel().astype(np.float64)
mask = flat > 0
n_bins = int(flat.max()) + 1
fm = flat[mask]
n = np.bincount(fm, minlength=n_bins).astype(np.float64)
sx = np.bincount(fm, xs[mask], n_bins)
sy = np.bincount(fm, ys[mask], n_bins)
sxx = np.bincount(fm, xs[mask] ** 2, n_bins)
syy = np.bincount(fm, ys[mask] ** 2, n_bins)
sxy = np.bincount(fm, xs[mask] * ys[mask], n_bins)

pairs = set()
for a, b in ((sid[:, :-1], sid[:, 1:]), (sid[:-1, :], sid[1:, :])):
    m = (a != b) & (a > 0) & (b > 0)
    pa, pb = a[m].astype(np.int64), b[m].astype(np.int64)
    lo, hi = np.minimum(pa, pb), np.maximum(pa, pb)
    pairs.update(np.unique(lo * 100000 + hi).tolist())
adj = {}
for p in pairs:
    a, b = divmod(p, 100000)
    adj.setdefault(a, []).append(b)
    adj.setdefault(b, []).append(a)

geo = {"w": W, "h": H, "states": {}}
for s in range(1, n_bins):
    if n[s] == 0:
        continue
    cx, cy = sx[s] / n[s], sy[s] / n[s]
    geo["states"][s] = [
        round(cx, 1), round(cy, 1), int(n[s]),
        round(sxx[s] / n[s] - cx * cx, 1), round(syy[s] / n[s] - cy * cy, 1), round(sxy[s] / n[s] - cx * cy, 1),
        sorted(adj.get(s, [])),
    ]
with open(os.path.join(OUT, "geo.json"), "w", encoding="utf8") as f:
    json.dump(geo, f, separators=(",", ":"))

# --- HOI4 országszínek ---
def hoi4_map_colors(hoi4_dir):
    """TAG -> #rrggbb a common/countries/colors.txt 'color' sorából (rgb vagy HSV 0..1)."""
    import colorsys
    path = os.path.join(hoi4_dir, "common", "countries", "colors.txt")
    out = {}
    if not os.path.exists(path):
        return out
    txt = open(path, encoding="utf-8-sig", errors="replace").read()
    for m in re.finditer(r"^([A-Z0-9]{3})\s*=\s*\{(.*?)^\}", txt, re.M | re.S):
        c = re.search(r"^\s*color\s*=\s*(rgb|hsv)\s*\{\s*([\d.]+)\s+([\d.]+)\s+([\d.]+)", m.group(2), re.M | re.I)
        if not c:
            continue
        a, b, d = (float(v) for v in c.groups()[1:])
        if c.group(1).lower() == "hsv":
            r, g, bl = (int(round(x * 255)) for x in colorsys.hsv_to_rgb(a, b, d))
        else:
            r, g, bl = (min(255, int(x)) for x in (a, b, d))
        out[m.group(1)] = "#%02x%02x%02x" % (r, g, bl)
    return out


colors = {}
tags_dir = os.path.join(HOI4, "common", "country_tags")
for tf in os.listdir(tags_dir):
    with open(os.path.join(tags_dir, tf), encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            m = re.match(r'\s*([A-Z0-9]{3})\s*=\s*"([^"]+)"', line)
            if not m:
                continue
            path = os.path.join(HOI4, "common", m.group(2))
            if not os.path.exists(path):
                continue
            txt = open(path, encoding="utf-8-sig", errors="replace").read()
            c = re.search(r"^\s*color\s*=\s*(rgb|hsv)?\s*\{\s*([\d.]+)\s+([\d.]+)\s+([\d.]+)", txt, re.M)
            if c and c.group(1) != "hsv":
                colors[m.group(1)] = "#%02x%02x%02x" % tuple(min(255, int(float(v))) for v in c.groups()[1:])
# A térképszín valódi forrása: common/countries/colors.txt (felülírja a fentieket)
colors.update(hoi4_map_colors(HOI4))
with open(os.path.join(OUT, "colors.json"), "w", encoding="utf8") as f:
    json.dump(colors, f, separators=(",", ":"), sort_keys=True)

# --- HOI4 országnevek (ha a DB-ben csak a TAG van névként) ---
names = {}
loc = os.path.join(HOI4, "localisation", "english", "countries_l_english.yml")
with open(loc, encoding="utf-8-sig", errors="replace") as f:
    for line in f:
        m = re.match(r'\s([A-Z][A-Z0-9]{2}):\d*\s*"([^"]+)"', line)
        if m:
            names.setdefault(m.group(1), m.group(2))
with open(os.path.join(OUT, "names.json"), "w", encoding="utf8") as f:
    json.dump(names, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)

print(f"kész: {W}x{H}, {len(geo['states'])} állam, {len(colors)} országszín ->", OUT)
for fn in os.listdir(OUT):
    print(" ", fn, os.path.getsize(os.path.join(OUT, fn)) // 1024, "KB")

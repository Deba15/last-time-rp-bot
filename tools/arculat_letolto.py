"""Zászlók és vezetői portrék letöltése a Wikimedia Commonsról (data/arculat_1921.py alapján).

Kimenet: data/kepek/zaszlo/<TAG>.png, data/kepek/portre/<TAG>.jpg, data/kepek/forras.json (szerző, licenc).
Ami már megvan, azt nem tölti le újra (--ujra: mindent újratölt). A hiányzókat a végén kiírja.
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

GYOKER = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, GYOKER)
from data.arculat_1921 import ZASZLO, VEZETO  # noqa: E402

KEPEK = os.path.join(GYOKER, "data", "kepek")
UA = {"User-Agent": "LastTimeRP-kepletolto/1.0 (hobby RP game; python-urllib)"}
COMMONS = "https://commons.wikimedia.org/w/api.php"
ENWIKI = "https://en.wikipedia.org/w/api.php"


def api(url, **params):
    params.update(format="json", formatversion="2")
    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), headers=UA)
    for probalkozas in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception:
            time.sleep(2 + probalkozas * 3)
    raise RuntimeError("API nem válaszol: " + url)


def letolt(url, cel):
    req = urllib.request.Request(url, headers=UA)
    for probalkozas in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                adat = r.read()
            os.makedirs(os.path.dirname(cel), exist_ok=True)
            with open(cel, "wb") as f:
                f.write(adat)
            return
        except Exception:
            time.sleep(3 + probalkozas * 5)
    raise RuntimeError("Letöltés sikertelen: " + url)


def fajl_info(fajlnevek, szelesseg):
    """Commons fájlnév -> (bélyegkép URL, leírólap, szerző, licenc)."""
    ki = {}
    fajlnevek = list(dict.fromkeys(fajlnevek))
    for i in range(0, len(fajlnevek), 40):
        resz = fajlnevek[i:i + 40]
        v = api(COMMONS, action="query", prop="imageinfo", iiprop="url|extmetadata", iiurlwidth=szelesseg,
                titles="|".join("File:" + f for f in resz))
        normal = {n["to"]: n["from"] for n in v["query"].get("normalized", [])}
        for p in v["query"]["pages"]:
            if p.get("missing") or not p.get("imageinfo"):
                continue
            ii = p["imageinfo"][0]
            meta = ii.get("extmetadata", {})
            nev = normal.get(p["title"], p["title"])[5:]
            ki[nev] = {
                "url": ii.get("thumburl") or ii["url"],
                "lap": ii.get("descriptionurl", ""),
                "szerzo": _tisztit(meta.get("Artist", {}).get("value", "")),
                "licenc": meta.get("LicenseShortName", {}).get("value", ""),
            }
    return ki


def _tisztit(html_szoveg):
    import re
    return re.sub(r"<[^>]+>", "", html_szoveg or "").strip()[:120]


def main():
    ujra = "--ujra" in sys.argv
    forras_ut = os.path.join(KEPEK, "forras.json")
    forras = json.load(open(forras_ut, encoding="utf-8")) if os.path.exists(forras_ut) else {}
    hiany = []

    # zászlók
    kell = {t: f for t, f in ZASZLO.items() if ujra or not os.path.exists(os.path.join(KEPEK, "zaszlo", t + ".png"))}
    info = fajl_info(kell.values(), 160)
    for tag, fajl in sorted(kell.items()):
        i = info.get(fajl.replace("_", " "))
        if not i:
            hiany.append(f"zászló {tag}: {fajl}")
            continue
        letolt(i["url"], os.path.join(KEPEK, "zaszlo", tag + ".png"))
        forras[f"zaszlo/{tag}.png"] = {k: i[k] for k in ("lap", "szerzo", "licenc")}

    # portrék: az angol Wikipédia-cikk fő képe, vagy „File:”-lal kezdve közvetlenül egy Commons-fájl
    kell = {t: v for t, v in VEZETO.items() if ujra or not os.path.exists(os.path.join(KEPEK, "portre", t + ".jpg"))}
    cikk_kep = {v[2]: v[2][5:].replace("_", " ") for v in kell.values() if v[2].startswith("File:")}
    cikkek = list(dict.fromkeys(v[2] for v in kell.values() if not v[2].startswith("File:")))
    for i in range(0, len(cikkek), 40):
        v = api(ENWIKI, action="query", prop="pageimages", piprop="name", redirects=1, titles="|".join(cikkek[i:i + 40]))
        atiras = {}
        for kulcs in ("normalized", "redirects"):
            for n in v["query"].get(kulcs, []):
                atiras[n["to"]] = atiras.get(n["from"], n["from"])
        for p in v["query"]["pages"]:
            if p.get("pageimage"):
                cikk_kep[atiras.get(p["title"], p["title"])] = p["pageimage"].replace("_", " ")
    info = fajl_info(cikk_kep.values(), 300)
    for tag, (_cim, _nev, cikk) in sorted(kell.items()):
        fajl = cikk_kep.get(cikk)
        i = info.get(fajl) if fajl else None
        if not i:
            hiany.append(f"portré {tag}: {cikk}" + (" (csak nem szabad licencű kép van)" if fajl else ""))
            continue
        cel = os.path.join(KEPEK, "portre", tag + ".jpg")
        letolt(i["url"], cel)
        _jpgre(cel)
        forras[f"portre/{tag}.jpg"] = {k: i[k] for k in ("lap", "szerzo", "licenc")}

    os.makedirs(KEPEK, exist_ok=True)
    with open(forras_ut, "w", encoding="utf-8") as f:
        json.dump(forras, f, ensure_ascii=False, indent=1, sort_keys=True)
    print(f"Kész. Zászló: {len(os.listdir(os.path.join(KEPEK, 'zaszlo')))}, "
          f"portré: {len(os.listdir(os.path.join(KEPEK, 'portre')))}")
    for h in hiany:
        print("HIÁNYZIK", h)


def _jpgre(ut):
    """A bélyegkép lehet PNG/GIF is: egységesen JPEG, legfeljebb 300 px széles."""
    try:
        from PIL import Image
    except ImportError:
        return
    with Image.open(ut) as im:
        im = im.convert("RGB")
        if im.width > 300:
            im = im.resize((300, int(im.height * 300 / im.width)))
        im.save(ut, "JPEG", quality=85)


if __name__ == "__main__":
    main()

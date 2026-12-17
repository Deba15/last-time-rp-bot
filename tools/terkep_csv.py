"""A térkép régióinak exportja CSV-be (ugyanazok az adatok, amiket a weboldal térképe mutat).

    python tools/terkep_csv.py [kimenet.csv]

Alapból: export/terkep_regiok.csv. Pontosvesszővel tagolt, UTF-8 BOM-mal és tizedesvesszővel,
így a magyar Excel gond nélkül megnyitja.
"""
import asyncio
import csv
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from database.engine import get_session  # noqa: E402
from database.models import GameState  # noqa: E402
from sqlalchemy import select  # noqa: E402
from cogs.web_admin import TERRAIN_LABELS_HU, _collect_states_payload  # noqa: E402

CONT = {1: "Európa", 2: "Észak-Amerika", 3: "Dél-Amerika", 4: "Óceánia", 5: "Afrika", 6: "Ázsia", 7: "Közel-Kelet"}
CAT = {"megalopolis": "világváros", "metropolis": "nagyváros", "large_city": "nagy város", "city": "város",
       "large_town": "kisváros", "town": "mezőváros", "rural": "vidék", "pastoral": "pásztorvidék",
       "large_island": "nagy sziget", "small_island": "kis sziget", "wasteland": "pusztaság",
       "enclave": "enklávé", "tiny_island": "apró sziget"}
SUB = {"colony": "gyarmat", "puppet": "bábállam"}
RES = [("steel", "Acél"), ("oil", "Olaj"), ("coal", "Szén"), ("aluminium", "Alumínium"),
       ("tungsten", "Volfrám"), ("chromium", "Króm"), ("rubber", "Gumi")]


def num(v):
    v = float(v or 0)
    return str(int(v)) if v == int(v) else f"{v:.1f}".replace(".", ",")


async def main(out):
    ethno = json.load(open(os.path.join(ROOT, "data", "map", "ethno.json"), encoding="utf-8"))
    async with get_session() as s:
        states = await _collect_states_payload(s)
        gs = await s.scalar(select(GameState).limit(1))
    head = ["HOI4 azonosító", "Régió", "Településtípus", "Tulajdonos kódja", "Tulajdonos", "Játékos ország",
            "Úrország", "Alárendeltség", "Megszálló", "Megszállás (%)", "Kontinens", "Terep", "Lakosság",
            "Fejlettség", "Infrastruktúra"] + [n for _, n in RES] + ["Fő etnikum", "Fő vallás"]
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(head)
        for st in states:
            eth, rel = ethno["s"].get(str(st["hid"]), [None, None])
            occ = st["occ"] or {}
            w.writerow([
                st["hid"], st["n"], CAT.get(st["cat"], st["cat"]), "" if st["tag"] == "NINCS" else st["tag"], st["cname"],
                "igen" if st["act"] else "nem", st["lordn"] or "", SUB.get(st["sub"], st["sub"] or ""),
                occ.get("name", ""), num(occ["progress"]) if occ else "",
                CONT.get(st["cont"], st["cont"]), TERRAIN_LABELS_HU.get(st["terr"], st["terr"]),
                st["pop"], num(st["dev"]), num(st["inf"]),
                *[num(st["res"][k]) for k, _ in RES],
                ethno["g"].get(eth, [eth or ""])[0], ethno["r"].get(rel, [rel or ""])[0],
            ])
    year = (gs.start_year + int(gs.current_round * (gs.game_years_per_round or 1))) if gs else "?"
    print(f"{len(states)} régió -> {out} (állapot: {year}, {gs.current_round if gs else '?'}. kör)")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "export", "terkep_regiok.csv")))

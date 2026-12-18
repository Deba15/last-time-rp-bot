"""HOI4-alapú kutatási fa (1921–1949).

A fa szerkezetét (előfeltételek, kizáró párok, rácspozíció, évszám) a HOI4 alapjátékából
nyertük ki: tools/tech_hoi4.py -> data/tech_hoi4.json. Ide jön a magyar név, a hatás és
két saját ág (rakéta/atom és polgári tudomány), mert ezek a HOI4-ben nem kutatási fák.

Előfeltétel-szabály (HOI4): elég EGY bevezető technológia. Kizáró pár: ha az egyiket
kutattad, a másikat nem lehet.
"""
from __future__ import annotations

import json
import os
from typing import Dict, Iterable, List, Optional, Set

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

BRANCHES: Dict[str, Dict[str, str]] = {
    "infantry_weapons": {"name": "🪖 Gyalogság, támogatás és tüzérség", "short": "Gyalogság & tüzérség"},
    "armor_mechanization": {"name": "🛡️ Páncélosok", "short": "Páncélosok"},
    "aviation_radar": {"name": "🛩️ Légierő", "short": "Légierő"},
    "naval_engineering": {"name": "⚓ Haditengerészet", "short": "Haditengerészet"},
    "industry_logistics": {"name": "🏭 Ipar és nyersanyag", "short": "Ipar"},
    "electronics_intel": {"name": "📡 Elektronika, rejtjelezés és erődítés", "short": "Elektronika"},
    "rocketry_nuclear": {"name": "☢️ Rakéták és atomprogram", "short": "Rakéták & atom"},
    "economy_medicine": {"name": "🧬 Polgári tudomány és orvoslás", "short": "Polgári tudomány"},
}

HU: Dict[str, str] = {
    # gyalogság
    "infantry_weapons": "Gyalogsági fegyverzet (világháborús)", "infantry_weapons1": "Gyalogsági felszerelés I",
    "infantry_weapons2": "Javított gyalogsági felszerelés I", "improved_infantry_weapons": "Gyalogsági felszerelés II",
    "improved_infantry_weapons_2": "Javított gyalogsági felszerelés II", "infantry_at": "Gyalogsági páncéltörő fegyver I",
    "infantry_at2": "Gyalogsági páncéltörő fegyver II", "advanced_infantry_weapons": "Gyalogsági felszerelés III",
    "advanced_infantry_weapons2": "Javított gyalogsági felszerelés III", "paratroopers": "Ejtőernyősök I",
    "paratroopers2": "Ejtőernyősök II", "paratroopers3": "Ejtőernyősök III", "marines": "Tengerészgyalogság I",
    "marines2": "Tengerészgyalogság II", "marines3": "Tengerészgyalogság III", "tech_mountaineers": "Hegyi vadászok I",
    "tech_mountaineers2": "Hegyi vadászok II", "tech_mountaineers3": "Hegyi vadászok III",
    "rangers_tech2": "Rohamcsapatok II", "rangers_tech3": "Rohamcsapatok III",
    "tech_special_forces": "Különleges alakulatok", "advanced_special_forces": "Fejlett különleges kiképzés",
    "improved_special_forces": "Bővített különleges program", "extreme_environment_training": "Szélsőséges terepkiképzés",
    "survival_training": "Túlélőkiképzés", "elite_forces": "Elit alakulatok", "night_vision": "Éjjellátó eszközök I",
    "night_vision2": "Éjjellátó eszközök II", "support_weapons": "Támogató fegyverek I",
    "support_weapons2": "Támogató fegyverek II", "support_weapons3": "Támogató fegyverek III",
    "support_weapons4": "Támogató fegyverek IV", "tech_trucks": "Katonai teherautók", "motorised_infantry": "Gépkocsizó gyalogság",
    "armored_car2": "Páncélautók II", "armored_car3": "Páncélautók III", "mechanised_infantry": "Gépesített gyalogság I",
    "amphibious_mechanized_infantry_2": "Javított kétéltű szállítójárművek", "mechanised_infantry2": "Gépesített gyalogság II",
    "mechanised_infantry3": "Gépesített gyalogság III", "tech_support": "Támogató felszerelés",
    "tech_engineers": "Utászszázad I", "tech_engineers2": "Utászszázad II", "tech_engineers3": "Utászszázad III",
    "tech_engineers4": "Utászszázad IV", "tech_recon": "Felderítőszázad I", "tech_recon2": "Felderítőszázad II",
    "tech_recon3": "Felderítőszázad III", "tech_recon4": "Felderítőszázad IV", "tech_military_police": "Tábori csendőrség I",
    "tech_military_police2": "Tábori csendőrség II", "tech_military_police3": "Tábori csendőrség III",
    "tech_military_police4": "Tábori csendőrség IV", "tech_maintenance_company": "Javítószázad I",
    "tech_maintenance_company2": "Javítószázad II", "tech_maintenance_company3": "Javítószázad III",
    "tech_maintenance_company4": "Javítószázad IV", "tech_field_hospital": "Tábori kórház I",
    "tech_field_hospital2": "Tábori kórház II", "tech_field_hospital3": "Tábori kórház III",
    "tech_field_hospital4": "Tábori kórház IV", "tech_logistics_company": "Ellátószázad I",
    "tech_logistics_company2": "Ellátószázad II", "tech_logistics_company3": "Ellátószázad III",
    "tech_logistics_company4": "Ellátószázad IV", "tech_signal_company": "Híradószázad I",
    "tech_signal_company2": "Híradószázad II", "tech_signal_company3": "Híradószázad III",
    "tech_signal_company4": "Híradószázad IV", "basic_train": "Gőzmozdonyok", "railway_gun": "Vasúti lövegek",
    "wartime_train": "Hadi mozdonyok", "gw_artillery": "Világháborús tüzérség", "interwar_artillery": "Két háború közti tüzérség",
    "artillery1": "Tüzérség I", "artillery2": "Javított tüzérség I", "artillery3": "Javított tüzérség II",
    "artillery4": "Tüzérség IV", "artillery5": "Fejlett tüzérség", "rocket_artillery": "Rakéta-sorozatvetők",
    "rocket_artillery2": "Rakétatüzérség I", "rocket_artillery3": "Rakétatüzérség II", "rocket_artillery4": "Rakétatüzérség III",
    "interwar_antiair": "Légvédelmi ágyúk", "antiair1": "Javított légvédelem", "antiair2": "Légvédelem II",
    "antiair3": "Javított légvédelem I", "antiair4": "Javított légvédelem II", "antiair5": "Légvédelem V",
    "interwar_antitank": "Páncéltörő ágyúk", "antitank1": "Javított páncéltörők", "antitank2": "Páncéltörők II",
    "antitank3": "Javított páncéltörők I", "antitank4": "Javított páncéltörők II", "antitank5": "Páncéltörők V",
    # páncélosok
    "gwtank": "Világháborús harckocsi", "basic_light_tank": "Könnyű harckocsi I", "improved_light_tank": "Könnyű harckocsi II",
    "amphibious_tank_2": "Javított kétéltű harckocsi", "advanced_light_tank": "Könnyű harckocsi III",
    "basic_medium_tank": "Közepes harckocsi I", "improved_medium_tank": "Közepes harckocsi II",
    "advanced_medium_tank": "Közepes harckocsi III", "main_battle_tank": "Általános harckocsi",
    "basic_heavy_tank": "Nehéz harckocsi I", "improved_heavy_tank": "Nehéz harckocsi II",
    "advanced_heavy_tank": "Nehéz harckocsi III", "super_heavy_tank": "Szupernehéz harckocsi",
    # légierő
    "early_transport_plane": "Korai szállító repülőgép", "improved_transport_plane": "Javított szállító repülőgép",
    "strategic_airlifter": "Stratégiai szállító repülőgép", "early_fighter": "Kétfedelű vadászgép",
    "fighter1": "Vadászrepülő I", "fighter2": "Vadászrepülő II", "fighter3": "Vadászrepülő III",
    "CAS1": "Zuhanóbombázó I", "CAS2": "Zuhanóbombázó II", "CAS3": "Zuhanóbombázó III",
    "naval_bomber1": "Haditengerészeti bombázó I", "naval_bomber2": "Haditengerészeti bombázó II",
    "naval_bomber3": "Haditengerészeti bombázó III", "early_bomber": "Korai bombázó",
    "heavy_fighter1": "Nehézvadász I", "heavy_fighter2": "Nehézvadász II", "heavy_fighter3": "Nehézvadász III",
    "scout_plane2": "Felderítő repülőgép", "tactical_bomber1": "Taktikai bombázó I", "tactical_bomber2": "Taktikai bombázó II",
    "tactical_bomber3": "Taktikai bombázó III", "strategic_bomber1": "Nehézbombázó I", "strategic_bomber2": "Nehézbombázó II",
    "strategic_bomber3": "Nehézbombázó III",
    # flotta
    "early_destroyer": "Korai romboló", "basic_destroyer": "Romboló II", "improved_destroyer": "Romboló III",
    "advanced_destroyer": "Romboló IV", "early_light_cruiser": "Korai könnyűcirkáló", "basic_light_cruiser": "Könnyűcirkáló II",
    "improved_light_cruiser": "Könnyűcirkáló III", "advanced_light_cruiser": "Könnyűcirkáló IV",
    "early_heavy_cruiser": "Korai nehézcirkáló", "basic_heavy_cruiser": "Nehézcirkáló II",
    "improved_heavy_cruiser": "Nehézcirkáló III", "advanced_heavy_cruiser": "Nehézcirkáló IV",
    "early_battlecruiser": "Csatacirkáló I", "basic_battlecruiser": "Csatacirkáló II",
    "early_battleship": "Dreadnought csatahajó", "basic_battleship": "Csatahajó II", "improved_battleship": "Csatahajó III",
    "advanced_battleship": "Csatahajó IV", "transport": "Szállítóhajók", "landing_craft": "Partraszálló naszádok",
    "tank_landing_craft": "Harckocsi-partraszállító hajók", "early_carrier": "Korai repülőgép-hordozó",
    "basic_carrier": "Repülőgép-hordozó II", "improved_carrier": "Repülőgép-hordozó III",
    "advanced_carrier": "Repülőgép-hordozó IV", "early_submarine": "Korai tengeralattjáró",
    "basic_submarine": "Tengeralattjáró II", "improved_submarine": "Tengeralattjáró III", "advanced_submarine": "Tengeralattjáró IV",
    # ipar
    "basic_machine_tools": "Alapvető szerszámgépek", "improved_machine_tools": "Javított szerszámgépek",
    "advanced_machine_tools": "Fejlett szerszámgépek", "assembly_line_production": "Futószalagos gyártás",
    "flexible_line": "Rugalmas gyártósor", "streamlined_line": "Egyszerűsített gyártósor",
    "improved_equipment_conversion": "Széntüzelésű kazánok", "advanced_equipment_conversion": "Nagy hatásfokú turbinák",
    "concentrated_industry": "Összpontosított ipar I", "concentrated_industry2": "Összpontosított ipar II",
    "concentrated_industry3": "Összpontosított ipar III", "concentrated_industry4": "Összpontosított ipar IV",
    "concentrated_industry5": "Összpontosított ipar V", "dispersed_industry": "Szétszórt ipar I",
    "dispersed_industry2": "Szétszórt ipar II", "dispersed_industry3": "Szétszórt ipar III",
    "dispersed_industry4": "Szétszórt ipar IV", "dispersed_industry5": "Szétszórt ipar V",
    "fuel_silos": "Üzemanyagraktárak", "fuel_refining": "Kőolaj-finomítás I", "fuel_refining2": "Kőolaj-finomítás II",
    "fuel_refining3": "Kőolaj-finomítás III", "fuel_refining4": "Kőolaj-finomítás IV", "fuel_refining5": "Kőolaj-finomítás V",
    "synth_oil_experiments": "Szintetikus olaj kísérletek", "oil_processing": "Olajfeldolgozás",
    "improved_oil_processing": "Javított olajfeldolgozás", "advanced_oil_processing": "Fejlett olajfeldolgozás",
    "modern_oil_processing": "Modern olajfeldolgozás", "rubber_processing": "Gumifeldolgozás",
    "improved_rubber_processing": "Javított gumifeldolgozás", "advanced_rubber_processing": "Fejlett gumifeldolgozás",
    "modern_rubber_processing": "Modern gumifeldolgozás", "construction1": "Építőipar I", "construction2": "Építőipar II",
    "construction3": "Építőipar III", "construction4": "Építőipar IV", "construction5": "Építőipar V",
    "excavation1": "Bányászat I", "excavation2": "Bányászat II", "excavation3": "Bányászat III",
    "excavation4": "Bányászat IV", "excavation5": "Bányászat V",
    # elektronika
    "electronic_mechanical_engineering": "Elektromechanikai mérnökség", "radio": "Rádió", "improved_radio": "Javított rádió",
    "advanced_radio": "Fejlett rádió", "mechanical_computing": "Mechanikus számológépek",
    "computing_machine": "Számítógép", "improved_computing_machine": "Javított számítógép",
    "advanced_computing_machine": "Fejlett számítógép", "basic_encryption": "Rejtjelezés: többábécés kódok",
    "improved_encryption": "Rejtjelezés: forgótárcsás gépek", "advanced_encryption": "Rejtjelezés: impulzuskód-moduláció",
    "basic_decryption": "Kódfejtés: gyakoriságelemzés", "improved_decryption": "Kódfejtés: mellékcsatornás támadás",
    "advanced_decryption": "Kódfejtés: gépi következtetés", "basic_fortification_tech": "Alapvető erődítés",
    "land_fort_tech_1": "Javított szárazföldi erődök", "land_fort_tech_2": "Fejlett szárazföldi erődök",
    "coastal_fort_tech_1": "Javított parti erődök", "coastal_fort_tech_2": "Fejlett parti erődök",
    # rakéta / atom (HOI4)
    "experimental_rockets": "Kísérleti rakéták", "atomic_research": "Atomkutatás",
}

# Saját ágak: kulcs -> (ág, év, előfeltételek, név, rácsoszlop, hatás)
CUSTOM: Dict[str, tuple] = {
    "lt_rocket_theory": ("rocketry_nuclear", 1924, [], "Rakétaelmélet és szilárd hajtóanyag", 0, {"strat": 0.02}),
    "lt_liquid_rockets": ("rocketry_nuclear", 1929, ["lt_rocket_theory"], "Folyékony hajtóanyagú rakéták", 0, {"strat": 0.03}),
    "lt_ballistic_missile": ("rocketry_nuclear", 1943, ["experimental_rockets"], "Ballisztikus rakéták (V-2 típus)", 0, {"strat": 0.06}),
    "lt_mrbm": ("rocketry_nuclear", 1948, ["lt_ballistic_missile"], "Közepes hatótávolságú rakéták", 0, {"strat": 0.05}),
    "lt_icbm": ("rocketry_nuclear", 1953, ["lt_mrbm"], "Interkontinentális rakéták", 0, {"strat": 0.06}),
    "lt_nuclear_physics": ("rocketry_nuclear", 1925, [], "Magfizika", 3, {"rp": 0.02}),
    "lt_reactor": ("rocketry_nuclear", 1941, ["atomic_research"], "Kísérleti atomreaktor", 3, {"strat": 0.02}),
    "lt_atomic_bomb": ("rocketry_nuclear", 1945, ["lt_reactor"], "Atombomba", 3, {"strat": 0.05, "nuclear": 1}),
    "lt_nuclear_power": ("rocketry_nuclear", 1950, ["lt_reactor"], "Atomerőművek", 5, {"oil": 40.0}),
    "lt_hbomb": ("rocketry_nuclear", 1952, ["lt_atomic_bomb"], "Hidrogénbomba", 3, {"strat": 0.03}),
    "lt_fertilizer": ("economy_medicine", 1921, [], "Műtrágyagyártás (Haber–Bosch)", 0, {"growth": 0.002}),
    "lt_mech_agri": ("economy_medicine", 1926, ["lt_fertilizer"], "Gépesített mezőgazdaság", 0, {"growth": 0.003}),
    "lt_hybrid_seeds": ("economy_medicine", 1933, ["lt_mech_agri"], "Hibrid vetőmagok", 0, {"growth": 0.003}),
    "lt_ddt": ("economy_medicine", 1943, ["lt_hybrid_seeds"], "Növényvédő szerek (DDT)", 0, {"growth": 0.003, "stab": 0.002}),
    "lt_plastics": ("economy_medicine", 1938, ["lt_mech_agri"], "Műanyagok és szintetikus polimerek", 2, {"growth": 0.004, "rp": 0.04}),
    "lt_insulin": ("economy_medicine", 1923, [], "Inzulin és modern belgyógyászat", 4, {"stab": 0.002}),
    "lt_sulfa": ("economy_medicine", 1935, ["lt_insulin"], "Szulfonamidok", 4, {"stab": 0.002, "growth": 0.002}),
    "lt_bloodbank": ("economy_medicine", 1937, ["lt_sulfa"], "Vérbankok és tábori transzfúzió", 4, {"stab": 0.002, "inf": 0.01}),
    "lt_penicillin": ("economy_medicine", 1942, ["lt_bloodbank"], "Penicillin tömeggyártása", 4, {"stab": 0.003, "growth": 0.003, "rp": 0.04}),
    "lt_vaccines": ("economy_medicine", 1946, ["lt_penicillin"], "Nemzeti oltóprogramok", 4, {"stab": 0.003, "growth": 0.003, "rp": 0.04}),
    "lt_streptomycin": ("economy_medicine", 1948, ["lt_vaccines"], "Új antibiotikumok (sztreptomicin)", 4, {"stab": 0.002, "growth": 0.002, "rp": 0.04}),
    "lt_dna": ("economy_medicine", 1953, ["lt_streptomycin"], "Molekuláris biológia", 4, {"growth": 0.003, "rp": 0.04}),
}
# a HOI4 két rakéta/atom technológiája a saját lánc közepére kerül
CUSTOM_REQ = {"experimental_rockets": ["lt_liquid_rockets"], "atomic_research": ["lt_nuclear_physics"]}
# a HOI4-ben ezek előfeltétele DLC-s technológia volt; a szűrés után árván maradtak
EXTRA_REQ = {
    "rangers_tech2": ["tech_mountaineers"], "night_vision": ["improved_infantry_weapons"],
    "armored_car2": ["motorised_infantry"], "amphibious_mechanized_infantry_2": ["mechanised_infantry"],
    "amphibious_tank_2": ["improved_light_tank"], "scout_plane2": ["fighter1"],
    "strategic_bomber1": ["early_bomber"], "railway_gun": ["basic_train"], "tech_special_forces": ["infantry_weapons1"],
}

EFFECT_LABELS = {
    "inf": ("gyalogsági/tüzérségi harcérték", "%"), "arm": ("páncélos harcérték", "%"),
    "air": ("légierő harcérték", "%"), "nav": ("flotta harcérték", "%"), "air_def": ("légvédelem", "%"),
    "prod": ("gyártási költség", "-%"), "oil": ("szintetikus olaj", ""), "rubber": ("szintetikus gumi", ""),
    "steel": ("acél", ""), "alu": ("alumínium", ""), "cipher": ("kémelhárítás", ""),
    "elec": ("összharcérték (híradás)", "%"), "strat": ("stratégiai csapásmérő erő", "%"),
    "nuclear": ("atomhatalom", ""), "growth": ("GDP-növekedés", "%"), "stab": ("stabilitás körönként", "%"),
    "rp": ("kutatási sebesség", "%"),
}


# A HOI4-fa egyszerűsítése: ezek kimaradnak (fejlesztő lépcsők, ritka különleges egységek,
# támogató századok magas szintjei). A gyerekeik a kihagyott technológia előfeltételeit öröklik.
EXCLUDE = {
    "tech_military_police", "tech_military_police2", "tech_military_police3", "tech_military_police4",
    "tech_maintenance_company", "tech_maintenance_company2", "tech_maintenance_company3", "tech_maintenance_company4",
    "tech_field_hospital", "tech_field_hospital2", "tech_field_hospital3", "tech_field_hospital4",
    "tech_logistics_company", "tech_logistics_company2", "tech_logistics_company3", "tech_logistics_company4",
    "tech_signal_company", "tech_signal_company2", "tech_signal_company3", "tech_signal_company4",
    "tech_engineers3", "tech_engineers4", "tech_recon3", "tech_recon4",
    "rangers_tech2", "rangers_tech3", "tech_special_forces", "advanced_special_forces", "improved_special_forces",
    "extreme_environment_training", "survival_training", "elite_forces", "night_vision2",
    "paratroopers3", "marines3", "tech_mountaineers3", "amphibious_mechanized_infantry_2", "armored_car3",
    "mechanised_infantry3", "infantry_weapons2", "improved_infantry_weapons_2", "advanced_infantry_weapons2",
    "support_weapons4", "wartime_train", "railway_gun",
    "artillery2", "artillery3", "artillery5", "rocket_artillery2", "rocket_artillery3",
    "antiair1", "antiair3", "antiair4", "antitank1", "antitank3", "antitank4",
    "amphibious_tank_2", "super_heavy_tank", "scout_plane2", "strategic_airlifter", "heavy_fighter3",
    "tank_landing_craft", "concentrated_industry4", "concentrated_industry5", "dispersed_industry4",
    "dispersed_industry5", "fuel_refining4", "fuel_refining5", "construction4", "construction5",
    "excavation4", "excavation5", "modern_oil_processing", "modern_rubber_processing",
}


def _hoi4_effect(key: str, t: dict, n_branch: Dict[str, int]) -> Dict[str, float]:
    b = t["branch"]
    k = key
    if b == "infantry_weapons":
        if "antiair" in k:
            return {"air_def": 0.10}
        return {"inf": round(0.40 / max(1, n_branch[b] - 6), 4)}
    if b == "armor_mechanization":
        return {"arm": round(0.45 / n_branch[b], 4)}
    if b == "aviation_radar":
        return {"air": round(0.45 / n_branch[b], 4)}
    if b == "naval_engineering":
        return {"nav": round(0.45 / n_branch[b], 4)}
    if b == "industry_logistics":
        if "machine_tools" in k or k in ("assembly_line_production", "flexible_line", "streamlined_line") \
                or "equipment_conversion" in k:
            return {"prod": 0.03}
        if k.startswith(("concentrated", "dispersed")):
            return {"prod": 0.01, "growth": 0.001}
        if "rubber" in k:
            return {"rubber": 12.0}
        if "fuel" in k or "oil" in k:
            return {"oil": 10.0}
        if k.startswith("excavation"):
            return {"steel": 8.0, "alu": 8.0}
        if k.startswith("construction"):
            return {"growth": 0.001}
    if b == "electronics_intel":
        if "radio" in k or k == "electronic_mechanical_engineering":
            return {"elec": 0.04}
        if "comput" in k:
            return {"rp": 0.05}
        if "encryption" in k:
            return {"cipher": 10.0}
        if "decryption" in k:
            return {"cipher": 7.0}
        if "fort" in k:
            return {"inf": 0.01}
    if b == "rocketry_nuclear":
        return {"strat": 0.04}
    return {}


def _load() -> Dict[str, dict]:
    with open(os.path.join(ROOT, "data", "tech_hoi4.json"), encoding="utf-8") as f:
        raw = json.load(f)
    src = raw["techs"]
    # kihagyott technológiák kiiktatása: a gyerek a kihagyott szülő előfeltételeit örökli
    def real_reqs(k, seen=()):
        out = []
        for r in src[k]["req"] + EXTRA_REQ.get(k, []):
            if r in EXCLUDE:
                if r not in seen:
                    out += real_reqs(r, seen + (r,))
            elif r in src:
                out.append(r)
        return sorted(set(out))
    techs: Dict[str, dict] = {}
    n_branch: Dict[str, int] = {}
    for k, t in src.items():
        if k not in EXCLUDE:
            n_branch[t["branch"]] = n_branch.get(t["branch"], 0) + 1
    for k, t in src.items():
        if k in EXCLUDE:
            continue
        techs[k] = {
            "key": k, "branch": t["branch"], "name": HU.get(k, t["en"] or k), "en": t["en"],
            "year": t["year"], "hoi4_year": t["hoi4_year"], "cost": t["cost"],
            "req": real_reqs(k) + CUSTOM_REQ.get(k, []), "xor": [x for x in t["xor"] if x not in EXCLUDE],
            "x": {"experimental_rockets": 0, "atomic_research": 3}.get(k, t["x"]), "y": t["y"],
            "fx": _hoi4_effect(k, t, n_branch), "custom": False,
            "folder": "custom_" + t["branch"] if k in CUSTOM_REQ else t["folder"],
        }
    for k, (branch, year, req, name, col, fx) in CUSTOM.items():
        techs[k] = {
            "key": k, "branch": branch, "name": name, "en": "", "year": year, "hoi4_year": None,
            "cost": 1.5 if year < 1940 else 2.0, "req": list(req), "xor": [],
            "x": col, "y": None, "fx": dict(fx), "custom": True, "folder": "custom_" + branch,
        }
    # a kizáró párok a HOI4-ben néha csak az egyik oldalon szerepelnek
    for k, t in techs.items():
        for x in t["xor"]:
            if k not in techs[x]["xor"]:
                techs[x]["xor"].append(k)
    # a saját ágak sorai az évből jönnek (a HOI4 rács: @1918=0, 1936=2, utána évente 2)
    for t in techs.values():
        if t["y"] is None:
            y = t["year"]
            t["y"] = 0 if y <= 1921 else (1 if y < 1929 else 2 + (y - 1929))
    return techs


TECHS: Dict[str, dict] = _load()
with open(os.path.join(ROOT, "data", "tech_hoi4.json"), encoding="utf-8") as _f:
    START_1936: Dict[str, List[str]] = json.load(_f)["start_1936"]


FOLDERS: Dict[str, str] = {
    "infantry_folder": "Gyalogság", "support_folder": "Támogató egységek", "artillery_folder": "Tüzérség",
    "armour_folder": "Páncélosok", "air_techs_folder": "Légierő", "naval_folder": "Haditengerészet",
    "industry_folder": "Ipar", "electronics_folder": "Elektronika és erődítés",
    "custom_rocketry_nuclear": "Rakéták és atom", "custom_economy_medicine": "Polgári tudomány",
}


def layout(folder: str) -> Dict[str, tuple]:
    """Rácselrendezés egy mappához: kulcs -> (oszlop, sor).
    A sor az évszám szerinti sorrend, de egy technológia mindig az előfeltétele alá kerül;
    az oszlop lehetőleg az előfeltételé."""
    keys = [k for k, t in TECHS.items() if t["folder"] == folder]
    if not keys:
        return {}
    years = sorted({TECHS[k]["year"] for k in keys})
    row = {k: years.index(TECHS[k]["year"]) for k in keys}
    for _ in range(len(keys)):
        changed = False
        for k in keys:
            parents = [row[r] for r in TECHS[k]["req"] if r in row]
            need = min(parents) + 1 if parents else 0
            if row[k] < need:
                row[k] = need
                changed = True
        if not changed:
            break
    # üres sorok összenyomása
    used_rows = sorted(set(row.values()))
    row = {k: used_rows.index(r) for k, r in row.items()}
    if folder.startswith("custom_"):
        xs = sorted({int(TECHS[k]["x"]) for k in keys})
        return {k: (xs.index(int(TECHS[k]["x"])), row[k]) for k in keys}
    pos: Dict[str, tuple] = {}
    for r in sorted(set(row.values())):
        items = [k for k in keys if row[k] == r]

        def want(k):
            cols = [pos[p][0] for p in TECHS[k]["req"] if p in pos]
            return (min(cols) if cols else 99, TECHS[k]["year"], TECHS[k]["name"])
        used: Set[int] = set()
        for k in sorted(items, key=want):
            c = want(k)[0]
            c = 0 if c == 99 else c
            while c in used:
                c += 1
            used.add(c)
            pos[k] = (c, r)
    return pos


def tech_name(key: str) -> str:
    t = TECHS.get(key)
    return t["name"] if t else key


def effect_text(fx: Dict[str, float]) -> str:
    parts = []
    for k, v in fx.items():
        label, unit = EFFECT_LABELS.get(k, (k, ""))
        if k == "nuclear":
            parts.append("atomhatalmi státusz")
        elif unit == "%":
            parts.append(f"+{v * 100:.1f}% {label}")
        elif unit == "-%":
            parts.append(f"-{v * 100:.0f}% {label}")
        else:
            parts.append(f"+{v:.0f} {label}")
    return ", ".join(parts) or "nincs közvetlen hatás"


def is_available(key: str, have: Set[str]) -> bool:
    t = TECHS[key]
    if key in have:
        return False
    if t["req"] and not any(r in have for r in t["req"]):
        return False
    if any(x in have for x in t["xor"]):
        return False
    return True


def available(have: Set[str], branch: Optional[str] = None) -> List[dict]:
    out = [t for k, t in TECHS.items() if is_available(k, have) and (branch is None or t["branch"] == branch)]
    return sorted(out, key=lambda t: (t["year"], t["name"]))


def sum_effects(have: Iterable[str]) -> Dict[str, float]:
    total: Dict[str, float] = {}
    for k in have:
        t = TECHS.get(k)
        if not t:
            continue
        for e, v in t["fx"].items():
            total[e] = total.get(e, 0.0) + v
    return total


def branch_progress(have: Set[str]) -> Dict[str, tuple]:
    """ág -> (kutatott, összes)"""
    out = {}
    for b in BRANCHES:
        keys = [k for k, t in TECHS.items() if t["branch"] == b]
        out[b] = (sum(1 for k in keys if k in have), len(keys))
    return out


def branch_level(done: int, total: int) -> int:
    """Visszafelé kompatibilis 1–8-as ágszint (dashboard, régi kód)."""
    return 1 + round(7 * done / total) if total else 1


def cost_and_rp(key: str, current_year: int, gdp: float = 1_000_000.0) -> dict:
    t = TECHS[key]
    year_factor = 1.0 + max(0, t["year"] - 1921) * 0.05
    years_ahead = max(0, t["year"] - current_year)
    ahead = min(3.0, 1.0 + years_ahead * 0.20) if years_ahead else 1.0
    rp = round(30.0 * t["cost"] * year_factor * ahead, 1)
    money = round((2_500_000.0 + max(1_000_000.0, gdp) * 0.004) * t["cost"] * year_factor * ahead, 2)
    return {"required_rp": rp, "cost": money, "years_ahead": years_ahead, "ahead_mult": ahead, "year": t["year"]}


# 1921-es kezdőállapot ------------------------------------------------------

GREAT_POWERS = {"ENG", "FRA", "USA", "GER", "ITA", "JAP"}


def start_techs_1921(tag: str, overlord_tag: Optional[str] = None) -> Set[str]:
    """A HOI4 1936-os kezdőkészletéből az, ami 1921-ben már megvolt.
    Nagyhatalmak: a HOI4 1934 előtti technológiái (kb. 1927-ig előre); a többiek: 1922-ig.
    Akinek nincs HOI4-készlete (új gyarmatok), az ura készletének 1918-as részét kapja."""
    src = START_1936.get(tag)
    limit = 1933 if tag in GREAT_POWERS else 1922
    if not src:
        src = [k for k in START_1936.get(overlord_tag or "", []) if k in TECHS and TECHS[k]["hoi4_year"] and TECHS[k]["hoi4_year"] <= 1918]
        limit = 1918
    have = {k for k in src if k in TECHS and TECHS[k]["hoi4_year"] and TECHS[k]["hoi4_year"] <= limit}
    have.add("infantry_weapons")  # világháborús puskája 1921-ben mindenkinek van
    if tag in GREAT_POWERS:
        have |= {"lt_fertilizer", "lt_insulin"}
    # előfeltételek pótlása, hogy a fa összefüggő maradjon
    changed = True
    while changed:
        changed = False
        for k in list(have):
            req = TECHS[k]["req"]
            if req and not any(r in have for r in req):
                have.add(req[0])
                changed = True
    return have

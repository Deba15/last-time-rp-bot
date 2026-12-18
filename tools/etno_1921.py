"""Etnikai és vallási térkép 1921-re: data/map/ethno.json.

    python -X utf8 tools/etno_1921.py [HOI4 telepítési mappa]

Az alap a HOI4 régiófájlok magterülete (add_core_of): gyarmatokon ez a helyi nép
(pl. NGA, ALG), Európában a kisebbség (CAT, KUR). Az álnevek a politikai tageket
(PRE, BAY, a kínai klikkek...) egy néphez kötik, a FELULIRAS az 1921-es helyzetet
javítja ott, ahol a HOI4 1936-os magterületei félrevezetnek. Egy régió egyetlen
(többségi vagy legnagyobb) népet és vallást kap.

FUTTATÁS UTÁN: python -X utf8 tools/etno_megoszlas.py (ez írja vissza a régiók
nép- és vallásmegoszlását, amit ez az eszköz felülírna).
"""
import glob
import json
import os
import re
import sqlite3
import sys

HOI4 = "C:/Program Files (x86)/Steam/steamapps/common/Hearts of Iron IV"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# politikai / regionális tag -> nép kulcsa (None: figyelmen kívül)
ALIAS = {
    **{t: "GER" for t in "PRE HAN HES SHL SIL RHI BAY SAX WUR DNZ AUS".split()},
    **{t: "CHI" for t in "PRC HBC SND SIC XIC GDC GXC SHX YUN GSM MAN FNG ANH CQC HNC SHN KNG FOR XSM".split()},
    **{t: "SOV" for t in "FER VLA".split()},
    "MOL": "ROM", "KSH": "POL", "MNT": "SER", "KOS": "ALB", "SCO": "ENG", "WLS": "ENG", "NIR": "ENG",
    "BRI": "FRA", "OCC": "FRA", "TOS": "ITA", "EZO": "JAP", "KHI": "UZB", "BUK": "UZB",
    "MEN": "MON", "KAT": "COG", "RCG": "COG", "DJI": "SOM", "BEG": "ETH", "QEM": "ETH", "HAR": "ORO",
    "SAR": "DAY", "SAB": "DAY", "POK": "DAY", "WPG": "PNG", "BOU": "SOL", "FSM": "PLU", "CPS": "LAO",
    "CHM": "VIN", "RIG": "MEX", "WLA": "ARG", "NXM": "HUI", "SIK": "UYG", "KHM": "UYG", "KUM": "UYG",
    "PAK": None, "TRA": None, "YUG": None, "LBV": None, "HRZ": None, "SMI": None, "KAR": None,
    "CRI": None, "FSA": None, "ISR": None, "GBA": "ORO",
    "MEK": "GER", "PAP": "ITA", "TTS": "ITA", "SPM": "ITA", "COR": "FRA", "GLC": "SPR", "IMO": "ARA", "WES": "MRT",
    "RJP": "RAJ", "CIP": "RAJ", "KOL": "MAR", "RAS": "TAM", "MYS": "KAN", "WIS": "GUJ", "SKK": "NEP",
    "MPU": "ASM", "BLI": "BLI", "SSI": "MAL", "CRC": "CAY", "GDL": "CAY", "TRI": "AFK", "VAN": "SOL",
    # Amerika: kultúrrégiók országhatárok helyett
    **{t: "LAD" for t in "ELS HON NIC COS PAN".split()},
    **{t: "HKA" for t in "CUB DOM PUE".split()},
    **{t: "AFK" for t in "HAI JAM BAH CAY BRD CRC GDL BLZ".split()},
    "OVO": "SOV", "YAM": "NEN", "TAY": "NEN", "VGE": "VGE", "TML": "TML",
    # arab államok egy népként
    **{t: "ARA" for t in "SAU IRQ SYR LEB JOR PAL YEM OMA KUW QAT BHR UAE EGY LBA SUD".split()},
    **{t: "MAG" for t in "MOR ALG TUN".split()},
}
# birodalmi népek: ha más mag is van a régión, azt választjuk
IMPERIAL = {"ENG", "FRA", "ITA", "SPR", "POR", "HOL", "BEL", "JAP", "USA", "SOV", "TUR", "GER", "RAJ", "CHI", "SAF"}

# régió -> (nép, vallás); vallás None = a nép alapvallása
FELULIRAS = {
    119: ("ENG", "protestant"), 454: ("ARA", "sunni"), 97: ("POL", None), 91: ("UKR", "catholic"),
    89: ("UKR", "catholic"), 784: ("POL", None), 85: ("GER", "protestant"), 63: ("GER", "protestant"),
    762: ("POL", "catholic"), 66: ("GER", "protestant"), 664: ("HUN", "catholic"), 73: ("RUT", None),
    76: ("HUN", "protestant"), 45: ("HUN", "catholic"), 104: ("SER", None), 804: ("SER", None),
    970: ("ALB", None), 736: ("SLV", None), 852: ("CRO", None), 163: ("ITA", None), 39: ("GER", "catholic"),
    137: ("SOV", None), 196: ("UKR", None), 834: ("UKR", None), 766: ("ROM", None), 80: ("UKR", None),
    826: ("GEO", None), 420: ("PER", None), 419: ("AZR", None), 421: ("KUR", "shia"), 680: ("ARA", None),
    676: ("KUR", None), 618: ("KAZ", None), 611: ("CHI", None), 621: ("CHI", None), 612: ("MON", None),
    1043: ("MON", None), 746: ("MON", None), 1040: ("MON", None), 761: ("MON", None), 604: ("TIB", None),
    754: ("TIB", None), 755: ("TIB", None), 752: ("TIB", None), 751: ("YIP", None), 753: ("TIB", None),
    616: ("CHI", None), 1045: ("HUI", None), 655: ("SOV", None), 565: ("SOV", None), 564: ("SOV", None),
    823: ("KKP", None), 832: ("TMS", None), 742: ("TAJ", None), 443: ("SIN", None), 444: ("BLC", None),
    988: ("BLC", None), 1012: ("BLC", None), 445: ("BLC", None), 987: ("NWF", None), 442: ("NWF", None),
    440: ("KHL", "sunni"), 986: ("KHL", "hindu"), 441: ("KAS", None), 787: ("KAS", None),
    430: ("BAN", "sunni"), 432: ("ASM", None), 426: ("ODI", None), 424: ("TEL", None), 423: ("TAM", None),
    429: ("MAR", None), 707: ("RAJ", None), 268: ("SOM", None), 836: ("ORO", "sunni"), 835: ("ORO", "sunni"),
    837: ("SID", None), 271: ("ETH", None), 838: ("ORO", None), 843: ("ETH", None), 889: ("COG", None),
    981: ("BAR", None), 781: ("NGR", None), 903: ("SOM", None), 290: ("RIF", None), 659: ("ARA", None),
    992: ("ARA", None), 1016: ("ARA", None), 1056: ("TNE", None), 1022: ("DAY", None), 1059: ("DAY", None),
    1021: ("CHI", None), 286: ("VIN", None), 1068: ("LAO", None), 1070: ("SOL", None), 647: ("PLU", None),
    474: ("YUC", None), 688: ("PAR", None), 948: ("RAP", None), 101: ("GRN", None), 147: ("FIN", None),
    1007: ("UZB", None), 1005: ("TAJ", None), 1032: ("CHI", None), 283: ("CHI", None), 466: ("FNT", None),
    60: ("GER", "protestant"), 93: ("UKR", None), 70: ("SLO", None), 71: ("SLO", None),
    862: ("QUE", None), 468: ("QUE", None), 863: ("QUE", None), 861: ("QUE", None), 860: ("QUE", None),
    333: ("DAY", None), 1024: ("DAY", None), 902: ("SOK", None), 901: ("SOK", None), 839: ("ORO", None),
    842: ("TIG", None), 1052: ("BLI", None),
    # Észak-Amerika
    370: ("AFR", None), 364: ("AFR", None), 376: ("HSP", None), 463: ("ALN", None), 650: ("ALN", None),
    629: ("JAP", "buddhist"), 357: ("USA", "catholic"), 358: ("USA", "catholic"), 359: ("USA", "catholic"),
    371: ("USA", "catholic"), 683: ("GRN", None), 332: ("GRN", None), 472: ("FNT", None),
    739: ("FNT", None), 867: ("FNT", None), 865: ("FNT", None), 866: ("FNT", None), 331: ("NFL", None),
    # Karib-térség és Guyanák
    696: ("AFK", None), 692: ("AFK", "catholic"), 308: ("AFK", None), 694: ("AFK", "catholic"),
    695: ("AFK", "catholic"), 310: ("AFK", "catholic"), 309: ("AFK", None), 311: ("AFK", "catholic"),
    318: ("AFK", "catholic"), 691: ("AFK", "catholic"), 687: ("GYA", None),
    # Mexikó, Brazília, Andok
    476: ("ZAP", None), 475: ("YUC", None), 499: ("AFB", None), 936: ("AFB", None), 497: ("AFB", None),
    **{h: ("AMZ", None) for h in (961, 962, 963, 964, 965, 966, 967, 968, 969, 942, 491, 490, 688)},
    495: ("CAB", None), 938: ("CAB", None), 940: ("CAB", None), 939: ("CAB", None), 487: ("CMB", None),
}

# nép -> (magyar név, alapvallás)
NEP = {
    "GER": ("német", "protestant"), "AUS": ("német", "catholic"), "ENG": ("brit", "protestant"),
    "IRE": ("ír", "catholic"), "FRA": ("francia", "catholic"), "ITA": ("olasz", "catholic"),
    "SPR": ("spanyol", "catholic"), "CAT": ("katalán", "catholic"), "BAS": ("baszk", "catholic"),
    "POR": ("portugál", "catholic"), "HOL": ("holland", "protestant"), "BEL": ("belga (flamand–vallon)", "catholic"),
    "LUX": ("luxemburgi", "catholic"), "SWI": ("svájci", "protestant"), "DEN": ("dán", "protestant"),
    "NOR": ("norvég", "protestant"), "SWE": ("svéd", "protestant"), "FIN": ("finn", "protestant"),
    "ICE": ("izlandi", "protestant"), "EST": ("észt", "protestant"), "LAT": ("lett", "protestant"),
    "LIT": ("litván", "catholic"), "POL": ("lengyel", "catholic"), "CZE": ("cseh", "catholic"),
    "SLO": ("szlovák", "catholic"), "HUN": ("magyar", "catholic"), "ROM": ("román", "orthodox"),
    "RUT": ("ruszin", "catholic"), "UKR": ("ukrán", "orthodox"), "BLR": ("belarusz", "orthodox"),
    "SOV": ("orosz", "orthodox"), "SER": ("szerb", "orthodox"), "CRO": ("horvát", "catholic"),
    "SLV": ("szlovén", "catholic"), "BOS": ("bosnyák", "sunni"), "MAC": ("macedón szláv", "orthodox"),
    "ALB": ("albán", "sunni"), "BUL": ("bolgár", "orthodox"), "GRE": ("görög", "orthodox"),
    "CYP": ("ciprusi görög", "orthodox"), "MLT": ("máltai", "catholic"), "TUR": ("török", "sunni"),
    "GEO": ("grúz", "orthodox"), "ABK": ("abház", "orthodox"), "ARM": ("örmény", "orthodox"),
    "AZR": ("azeri", "shia"), "DAG": ("dagesztáni", "sunni"), "KBK": ("kabard–balkár", "sunni"),
    "TAT": ("tatár", "sunni"), "BSK": ("baskír", "sunni"), "CHU": ("csuvas", "orthodox"),
    "UDM": ("udmurt", "orthodox"), "KOM": ("komi", "orthodox"), "KAL": ("kalmük", "buddhist"),
    "NEN": ("nyenyec", "animist"), "YAK": ("jakut", "animist"), "EVE": ("evenki", "animist"),
    "BYA": ("burját", "buddhist"), "CKK": ("csukcs", "animist"), "ALT": ("altaji", "animist"),
    "TAN": ("tuvai", "buddhist"), "MON": ("mongol", "buddhist"), "KAZ": ("kazah", "sunni"),
    "UZB": ("üzbég", "sunni"), "TMS": ("türkmén", "sunni"), "KYR": ("kirgiz", "sunni"),
    "TAJ": ("tádzsik", "sunni"), "KKP": ("karakalpak", "sunni"), "UYG": ("ujgur", "sunni"),
    "HUI": ("hui", "sunni"), "TIB": ("tibeti", "buddhist"), "YIP": ("ji", "animist"),
    "CHI": ("han kínai", "chinese"), "KOR": ("koreai", "chinese"), "JAP": ("japán", "shinto"),
    "OKN": ("rjúkjúi", "shinto"), "ANU": ("ainu", "animist"), "ARA": ("arab", "sunni"),
    "MAG": ("maghrebi arab–berber", "sunni"), "RIF": ("rifi berber", "sunni"), "ASY": ("asszír", "orthodox"),
    "KUR": ("kurd", "sunni"), "PER": ("perzsa", "shia"), "BLC": ("beludzs", "sunni"),
    "AFG": ("pastu", "sunni"), "NWF": ("pastu", "sunni"), "RAJ": ("hindusztáni", "hindu"),
    "BAN": ("bengáli", "hindu"), "KHL": ("pandzsábi", "sunni"), "SIN": ("szindhi", "sunni"),
    "KAS": ("kasmíri", "sunni"), "HYD": ("telugu", "hindu"), "TEL": ("telugu", "hindu"),
    "TAM": ("tamil", "hindu"), "MAR": ("maráthi", "hindu"), "ODI": ("orija", "hindu"),
    "ASM": ("asszámi", "hindu"), "NEP": ("nepáli", "hindu"), "BHU": ("bhutáni", "buddhist"),
    "SRL": ("szingaléz", "buddhist"), "MLD": ("maldív", "sunni"), "BRM": ("burmai", "buddhist"),
    "SIA": ("thai", "buddhist"), "LAO": ("lao", "buddhist"), "CAM": ("khmer", "buddhist"),
    "VIN": ("vietnámi", "buddhist"), "MAL": ("maláj", "sunni"), "BRN": ("maláj", "sunni"),
    "DAY": ("dajak", "animist"), "INS": ("jávai–indonéz", "sunni"), "ATJ": ("acehi", "sunni"),
    "GOW": ("bugi", "sunni"), "TNE": ("minahasza", "protestant"), "PHI": ("filippínó", "catholic"),
    "PNG": ("pápua", "animist"), "SOL": ("melanéz", "animist"), "FIJ": ("fidzsi", "protestant"),
    "HAW": ("hawaii", "protestant"), "TAH": ("polinéz", "protestant"), "SAM": ("szamoai", "protestant"),
    "RAP": ("polinéz", "catholic"), "PLU": ("mikronéz", "catholic"), "GUM": ("csamorró", "catholic"),
    "AST": ("ausztrál", "protestant"), "NZL": ("új-zélandi", "protestant"),
    "USA": ("angolszász amerikai", "protestant"), "AFR": ("afroamerikai", "protestant"),
    "HSP": ("hispano (új-mexikói)", "catholic"), "ALN": ("alaszkai őslakos", "animist"),
    "FNT": ("első nemzetek (indián)", "animist"), "NFL": ("új-fundlandi", "protestant"),
    "AFK": ("afrokaribi", "protestant"), "HKA": ("hispán karibi (kreol)", "catholic"),
    "LAD": ("ladino (közép-amerikai mesztic)", "catholic"), "ZAP": ("zapoték–mixték", "catholic"),
    "AFB": ("afro-brazil (pardo)", "catholic"), "CAB": ("kabokló (amazóniai mesztic)", "catholic"),
    "AMZ": ("amazóniai és chacói őslakos", "animist"), "CMB": ("kreol–mesztic (camba)", "catholic"), "CAN": ("angol-kanadai", "protestant"),
    "QUE": ("francia-kanadai", "catholic"), "GRN": ("inuit", "protestant"),
    "MEX": ("mexikói mesztic", "catholic"), "YUC": ("maja", "catholic"), "GUA": ("maja", "catholic"),
    "BOL": ("kecsua–ajmara", "catholic"), "PRU": ("kecsua", "catholic"), "PAR": ("guarani–paraguayi", "catholic"),
    "BRA": ("luzo-brazil", "catholic"), "ARG": ("argentin (kreol–olasz)", "catholic"), "CHL": ("chilei mesztic", "catholic"),
    "URG": ("uruguayi", "catholic"), "COL": ("kolumbiai mesztic", "catholic"), "VEN": ("venezuelai (pardo)", "catholic"),
    "ECU": ("ecuadori mesztic", "catholic"), "HON": ("hondurasi", "catholic"), "ELS": ("salvadori", "catholic"),
    "NIC": ("nicaraguai", "catholic"), "COS": ("Costa Rica-i", "catholic"), "PAN": ("panamai", "catholic"),
    "CUB": ("kubai", "catholic"), "HAI": ("haiti", "catholic"), "DOM": ("dominikai", "catholic"),
    "PUE": ("Puerto Ricó-i", "catholic"), "JAM": ("jamaicai", "protestant"), "BAH": ("bahamai", "protestant"),
    "BLZ": ("belize-i", "catholic"), "GYA": ("indo-karibi", "hindu"), "SUR": ("suriname-i", "hindu"),
    "TRI": ("trinidadi", "catholic"), "CAY": ("karibi", "protestant"), "BRD": ("karibi", "protestant"),
    "NAV": ("baszk", "catholic"), "KAN": ("kannada", "hindu"), "GUJ": ("gudzsaráti", "hindu"),
    "BLI": ("balinéz", "hindu"), "TML": ("timori", "animist"), "VGE": ("volgai német", "protestant"),
    "CIN": ("csecsen–ingus", "sunni"), "KHA": ("hakasz", "animist"), "MEL": ("mari", "orthodox"),
    "NOA": ("oszét", "orthodox"), "CAR": ("bantu–ubangi", "animist"), "VOL": ("moszi", "animist"),
    "ETH": ("amhara", "orthodox"), "TIG": ("tigrinya", "orthodox"), "ERI": ("tigrinya", "orthodox"),
    "ORO": ("oromo", "animist"), "SID": ("szidama", "animist"), "SOM": ("szomáli", "sunni"),
    "AFA": ("afar", "sunni"), "KEN": ("kikuju és rokonaik", "animist"), "UGA": ("ganda", "animist"),
    "TZN": ("szuahéli–bantu", "animist"), "RWA": ("ruandai", "animist"), "COG": ("kongó–luba", "animist"),
    "GAB": ("fang", "animist"), "CMR": ("kameruni", "animist"), "CHA": ("szara–csádi", "animist"),
    "NGR": ("hausza", "sunni"), "SOK": ("hausza–fulbe", "sunni"), "NGA": ("joruba", "animist"),
    "BIA": ("igbo", "animist"), "MLI": ("bambara", "sunni"), "SEN": ("volof", "sunni"),
    "GAM": ("mandinka", "sunni"), "GNB": ("guineai", "animist"), "GNA": ("fulbe", "sunni"),
    "SIE": ("mende–temne", "animist"), "LIB": ("libériai", "animist"), "IVO": ("akan–baule", "animist"),
    "GHA": ("akan", "animist"), "TOG": ("eve", "animist"), "DAH": ("fon", "animist"),
    "MRT": ("mór", "sunni"), "ANG": ("ovimbundu–mbundu", "animist"), "MZB": ("makua", "animist"),
    "MAD": ("malgas", "animist"), "ZAM": ("bemba", "animist"), "BAR": ("lozi", "animist"),
    "MLW": ("csewa", "animist"), "ZIM": ("sona", "animist"), "BOT": ("tswana", "animist"),
    "NMB": ("ovambo", "animist"), "SAF": ("dél-afrikai bantu", "protestant"), "EQG": ("fang", "animist"),
    "CBV": ("zöld-foki kreol", "catholic"), "DJI": ("szomáli", "sunni"),
}

VALLAS = {
    "catholic": ("katolikus", "#e8c547"), "protestant": ("protestáns", "#4a78c2"),
    "orthodox": ("ortodox / keleti keresztény", "#9b4fc4"), "sunni": ("szunnita iszlám", "#2e9e55"),
    "shia": ("síita iszlám", "#17604a"), "hindu": ("hindu", "#e07b28"), "buddhist": ("buddhista", "#c2185b"),
    "chinese": ("kínai népi / konfuciánus", "#d64545"), "shinto": ("sintó", "#f2a6b8"),
    "jewish": ("zsidó", "#6fb3e0"), "animist": ("törzsi / hagyományos", "#8a6b4a"),
}

# néhány nép saját színt kap (nincs HOI4 tagje, vagy a tag színe mást jelöl)
SZIN = {"ARA": "#5f8a3a", "MAG": "#9aa84a", "UYG": "#4fa3a5", "HUI": "#7fb06a", "RUT": "#a9c0e0",
        "DAY": "#5a7d3a", "YIP": "#b07a50", "TEL": "#d4a055", "TAM": "#c4603a", "MAR": "#e0b070",
        "ODI": "#b88a40", "ASM": "#8fbf6a", "BAS": "#3f7a5a", "KHL": "#3f8f9a", "NWF": "#7a8a4a",
        "RAJ": "#d9a05a", "KAN": "#c9904a", "GUJ": "#e6b85c", "VGE": "#5a6f8a", "SOK": "#2f7a4a",
        "USA": "#3d6fb0", "AFR": "#6b4a2e", "HSP": "#c98a3a", "ALN": "#7a9a8a", "FNT": "#9a5a3a",
        "NFL": "#5f8fb0", "AFK": "#8a5a7a", "HKA": "#d07a4a", "LAD": "#5aa07a", "ZAP": "#b0603a",
        "AFB": "#a0704a", "NAV": "#b5413a", "CAB": "#c2b45a", "AMZ": "#2f6a3a", "CMB": "#c0a050", "GRN": "#cfe0ea"}


def cores_by_state():
    out = {}
    for f in glob.glob(os.path.join(HOI4, "history", "states", "*.txt")):
        t = re.sub(r"#.*", "", open(f, encoding="utf-8-sig", errors="ignore").read())
        m = re.search(r"\bid\s*=\s*(\d+)", t)
        if m:
            out[int(m.group(1))] = sorted(set(re.findall(r"add_core_of\s*=\s*([A-Z0-9]{3})", t)))
    return out


def pick(cores, owner):
    groups = []
    for t in cores:
        g = ALIAS.get(t, t)
        if g and g not in groups:
            groups.append(g)
    if len(groups) > 1:
        rest = [g for g in groups if g not in IMPERIAL]
        groups = rest or groups
    if not groups:
        return ALIAS.get(owner) or owner, False
    return groups[0], len(groups) > 1


def main():
    db = sqlite3.connect(os.path.join(ROOT, "game.db"))
    rows = db.execute("select s.hoi4_state_id, s.name, c.tag, s.current_population from states s "
                      "join countries c on c.id = s.country_id").fetchall()
    cores = cores_by_state()
    colors = json.load(open(os.path.join(ROOT, "data", "map", "colors.json"), encoding="utf-8"))
    states, unsure, missing = {}, [], set()
    for hid, name, owner, pop in rows:
        c = cores.get(hid, [])
        if hid in FELULIRAS:
            eth, rel = FELULIRAS[hid]
        else:
            eth, amb = pick(c, owner)
            rel = None
            if amb:
                unsure.append((hid, name, c, eth))
        if eth not in NEP:
            missing.add(eth)
            continue
        if rel is None:
            # a régió eredeti magtagje adhat pontosabb vallást (pl. BAY katolikus)
            rel = NEP[eth][1]
            if eth == "GER" and set(c) & {"BAY", "RHI", "SIL", "AUS"}:
                rel = "catholic"
        states[hid] = [eth, rel]
    used = sorted({e for e, _ in states.values()})
    groups = {g: [NEP[g][0], SZIN.get(g) or colors.get(g) or "#888888"] for g in used}
    out = {"g": groups, "r": {k: list(v) for k, v in VALLAS.items()}, "s": states}
    p = os.path.join(ROOT, "data", "map", "ethno.json")
    json.dump(out, open(p, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print(f"{len(states)} régió, {len(groups)} nép -> {p}")
    if missing:
        print("HIÁNYZÓ népnév:", sorted(missing))
    for u in unsure:
        print("több jelölt:", u)


if __name__ == "__main__":
    main()

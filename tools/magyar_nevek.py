"""Magyar országnevek az 1921-es állapothoz.

A többi 1921-es szkript (vilag, kina, orosz, alattvalok) angol neveket ír,
ezért ezt mindig UTOLSÓKÉNT kell futtatni. Idempotens.

Használat: python tools/magyar_nevek.py [db ...]   (alapból game.db + backups/*.db)
A data/map/names.json-ban is átírja a neveket (a térkép ezt használja tartaléknak).
"""
import glob
import json
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

HU = {
    "AEF": "Francia Egyenlítői Afrika", "AFA": "Aussza Szultánság", "AFG": "Afganisztán",
    "ALB": "Albánia", "ALG": "Francia Algéria", "ANG": "Portugál Angola", "ANH": "Anhuj klikk",
    "AOF": "Francia Nyugat-Afrika", "ARG": "Argentína", "ARM": "Örmény SZSZK", "AST": "Ausztrália",
    "AUS": "Ausztria", "AZR": "Azerbajdzsáni SZSZK", "BAS": "Baszmacsok", "BEL": "Belgium",
    "BHR": "Bahrein", "BHU": "Bhután", "BLR": "Belorusz SZSZK", "BOL": "Bolívia",
    "BOT": "Becsuánaföld", "BRA": "Brazília", "BRM": "Burma", "BUK": "Buharai Népköztársaság",
    "BUL": "Bulgária", "BWI": "Brit Nyugat-India", "CAN": "Kanada", "CHI": "Kínai Köztársaság (Csili)",
    "CHL": "Chile", "CLT": "Közép-Litvánia", "CMR": "Francia Kamerun", "COG": "Belga Kongó",
    "COL": "Kolumbia", "COS": "Costa Rica", "CQC": "Csungkingi klikk", "CUB": "Kuba",
    "CZE": "Csehszlovákia", "DEN": "Dánia", "DOM": "Dominikai Köztársaság", "ECU": "Ecuador",
    "EGY": "Egyiptomi Szultánság", "ELS": "Salvador", "ENG": "Egyesült Királyság", "ERI": "Olasz Eritrea",
    "EST": "Észtország", "ETH": "Etiópia", "FER": "Távol-keleti Köztársaság", "FIN": "Finnország",
    "FNG": "Fengtieni klikk", "FOR": "Tajvan (japán főkormányzóság)", "FRA": "Franciaország",
    "FSA": "Adeni Protektorátus", "GAM": "Gambia", "GDC": "Kuangtungi klikk",
    "GEO": "Grúz Demokratikus Köztársaság", "GER": "Németország", "GHA": "Aranypart",
    "GIL": "Gilani Szovjet Köztársaság", "GRE": "Görögország", "GUA": "Guatemala",
    "GXC": "Régi kuanghszi klikk", "GYA": "Brit Guyana", "HAI": "Haiti", "HNC": "Hunani klikk",
    "HOL": "Hollandia", "HON": "Honduras", "HUN": "Magyarország", "ICE": "Izland",
    "INC": "Francia Indokína", "INS": "Holland Kelet-India", "IRE": "Írország", "IRQ": "Irak",
    "ITA": "Olaszország", "JAP": "Japán", "JOR": "Transzjordánia", "KEN": "Kenya",
    "KHO": "Horezmi Népköztársaság", "KNG": "Kangi klikk", "KOR": "Csoszon (Korea)",
    "KUM": "Kumuli Kánság", "KUW": "Kuvait", "LAT": "Lettország", "LBA": "Olasz Líbia",
    "LEB": "Libanon", "LIB": "Libéria", "LIT": "Litvánia", "LUX": "Luxemburg",
    "MAD": "Madagaszkár", "MAL": "Brit Malájföld", "MAN": "Mandzsúria", "MEN": "Belső-Mongólia",
    "MEX": "Mexikó", "MLW": "Nyaszaföld", "MON": "Mongólia", "MOR": "Francia Marokkó",
    "MZB": "Portugál Mozambik", "NEP": "Nepál", "NFL": "Új-Fundland", "NGA": "Nigéria",
    "NHC": "Ninghsziai klikk", "NIC": "Nicaragua", "NOR": "Norvégia", "NZL": "Új-Zéland",
    "OMA": "Omán", "PAL": "Palesztina", "PAN": "Panama", "PAR": "Paraguay", "PER": "Perzsia",
    "PGF": "Távol-keleti Ideiglenes Kormány", "PHI": "Fülöp-szigetek", "POL": "Lengyelország",
    "POR": "Portugália", "PRC": "Kínai Népköztársaság", "PRU": "Peru", "PUE": "Puerto Rico",
    "QAT": "Katar", "RAJ": "Brit India", "ROM": "Románia", "RWA": "Ruanda-Urundi",
    "SAF": "Dél-afrikai Unió", "SAU": "Szaúd-Arábia", "SHN": "Sanhszi klikk (Saan)",
    "SHX": "Sanhszi klikk", "SIA": "Sziám", "SIE": "Sierra Leone", "SIK": "Hszincsiangi klikk",
    "SOM": "Olasz Szomáliföld", "SOV": "Orosz SZSZK", "SPR": "Spanyolország", "SRL": "Ceylon",
    "SUD": "Angol–Egyiptomi Szudán", "SWE": "Svédország", "SWI": "Svájc", "SYR": "Szíria",
    "TAN": "Tuva", "TIB": "Tibet", "TMB": "Tambovi Partizánhadsereg", "TOG": "Francia Togo",
    "TUN": "Tunézia", "TUR": "Törökország", "TZN": "Tanganyika", "UAE": "Szerződéses Államok",
    "UGA": "Uganda", "UKR": "Ukrán SZSZK", "UNG": "Ungern-Sternberg Ázsiai Hadosztálya",
    "URG": "Uruguay", "USA": "Egyesült Államok", "VEN": "Venezuela", "XSM": "Ma klikk",
    "YEM": "Jemen", "YUG": "Szerb–Horvát–Szlovén Királyság", "YUN": "Jünnani klikk",
    "ZAM": "Észak-Rodézia", "ZIM": "Dél-Rodézia",
}

# Csak a térkép tartalék-neveihez (nem 1921-es ország, de előfordulhat magként)
EXTRA = {
    "NAV": "Baszkföld", "CAT": "Katalónia", "GAL": "Galícia", "SCO": "Skócia", "WLS": "Wales",
    "NIR": "Észak-Írország", "BAY": "Bajorország", "SAX": "Szászország", "PRE": "Poroszország",
    "SLO": "Szlovákia", "CRO": "Horvátország", "SER": "Szerbia", "SLV": "Szlovénia",
    "BOS": "Bosznia", "MNT": "Montenegró", "MAC": "Macedónia", "CYP": "Ciprus", "MLT": "Málta",
    "KUR": "Kurdisztán", "KAZ": "Kazahsztán", "UZB": "Üzbegisztán", "TMS": "Türkmenisztán",
    "KYR": "Kirgizisztán", "TAJ": "Tádzsikisztán", "ISR": "Izrael", "CAM": "Kambodzsa",
    "LAO": "Laosz", "VIN": "Vietnám", "PAK": "Pakisztán", "BAN": "Banglades", "SCH": "Schleswig",
}


def update_db(path):
    db = sqlite3.connect(path)
    n = 0
    for tag, name in HU.items():
        n += db.execute("update countries set name=? where tag=? and name<>?", (name, tag, name)).rowcount
    missing = [t for (t,) in db.execute("select tag from countries") if t not in HU]
    db.commit()
    db.close()
    print(f"{os.path.relpath(path, ROOT)}: {n} név átírva" + (f", NINCS magyar neve: {missing}" if missing else ""))


def update_names_json():
    p = os.path.join(ROOT, "data", "map", "names.json")
    names = json.load(open(p, encoding="utf-8"))
    for tag, name in {**EXTRA, **HU}.items():
        if tag in names:
            names[tag] = name
    json.dump(names, open(p, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    dbs = sys.argv[1:] or [os.path.join(ROOT, "game.db")] + sorted(glob.glob(os.path.join(ROOT, "backups", "*.db")))
    for d in dbs:
        update_db(d)
    update_names_json()

"""Az országok 1921-es pénzneme: tag -> (név, jel).

Az összegek a játékban közös egységben vannak (nincs árfolyam-átszámítás); a pénznem az
ország saját pénzének neve és jele a kijelzéshez. A nemzetközi összegek (világ-GDP,
jóvátétel) továbbra is $-ban látszanak. Ami nincs a listában, az ura pénznemét kapja
(gyarmat, báb), különben dollár marad. A GM a /gm set paranccsal bármikor átírhatja.
"""

PENZNEM = {
    # Nagyhatalmak
    "USA": ("dollár", "$"), "ENG": ("font sterling", "£"), "FRA": ("frank", "fr"), "GER": ("márka", "M"),
    "ITA": ("líra", "L"), "JAP": ("jen", "¥"), "SOV": ("rubel", "rbl"),
    # Közép- és Kelet-Európa
    "HUN": ("korona", "K"), "AUS": ("korona", "K"), "CZE": ("csehszlovák korona", "Kč"), "POL": ("lengyel márka", "mk"),
    "ROM": ("lej", "lej"), "YUG": ("dinár", "din"), "BUL": ("leva", "lv"), "GRE": ("drachma", "dr"),
    "ALB": ("frank", "fr"), "TUR": ("török líra", "LT"), "FIN": ("finn márka", "mk"), "EST": ("észt márka", "mk"),
    "LAT": ("lett rubel", "LR"), "LIT": ("auksinas", "auks"), "CLT": ("lengyel márka", "mk"), "DNZ": ("danzigi márka", "M"), "MEM": ("márka", "M"),
    "UKR": ("karbovanec", "krb"), "BLR": ("rubel", "rbl"), "ARM": ("rubel", "rbl"), "AZR": ("rubel", "rbl"),
    "GEO": ("grúz manát", "manát"), "TMB": ("rubel", "rbl"), "FER": ("rubel", "rbl"), "PGF": ("rubel", "rbl"),
    "BUK": ("buharai tanga", "tanga"), "KHO": ("rubel", "rbl"), "BAS": ("rubel", "rbl"), "TAN": ("rubel", "rbl"),
    # Nyugat- és Észak-Európa
    "HOL": ("holland forint", "ƒ"), "BEL": ("belga frank", "BF"), "LUX": ("luxemburgi frank", "LF"),
    "SWI": ("svájci frank", "CHF"), "SPA": ("peseta", "pta"), "SPR": ("peseta", "pta"), "POR": ("escudo", "esc"),
    "SWE": ("svéd korona", "kr"), "NOR": ("norvég korona", "kr"), "DEN": ("dán korona", "kr"),
    "ICE": ("izlandi korona", "kr"), "IRE": ("font sterling", "£"),
    # Domíniumok
    "CAN": ("kanadai dollár", "$"), "AST": ("ausztrál font", "£"), "NZL": ("új-zélandi font", "£"),
    "SAF": ("dél-afrikai font", "£"), "NFL": ("új-fundlandi dollár", "$"), "RAJ": ("rúpia", "Rs"), "SRL": ("rúpia", "Rs"),
    # Ázsia
    "CHI": ("jüan", "jüan"), "ANH": ("jüan", "jüan"), "CQC": ("jüan", "jüan"), "FNG": ("jüan", "jüan"),
    "GDC": ("jüan", "jüan"), "GXC": ("jüan", "jüan"), "HNC": ("jüan", "jüan"), "KNG": ("jüan", "jüan"),
    "NHC": ("jüan", "jüan"), "SHN": ("jüan", "jüan"), "SHX": ("jüan", "jüan"), "SIK": ("jüan", "jüan"),
    "XSM": ("jüan", "jüan"), "YUN": ("jüan", "jüan"), "KUM": ("jüan", "jüan"), "MON": ("jüan", "jüan"),
    "UNG": ("rubel", "rbl"), "TIB": ("tangka", "tangka"), "SIA": ("tikal", "tikal"), "NEP": ("nepáli rúpia", "Rs"),
    "BHU": ("rúpia", "Rs"), "AFG": ("kabuli rúpia", "Rs"), "PER": ("tomán", "tomán"), "GIL": ("tomán", "tomán"),
    "PHI": ("fülöp-szigeteki peso", "₱"), "BRM": ("rúpia", "Rs"), "AFA": ("Mária Terézia-tallér", "MTT"),
    "PUE": ("dollár", "$"), "MAN": ("jüan", "jüan"), "MEN": ("jüan", "jüan"), "PRC": ("jüan", "jüan"),
    # Közel-Kelet, Afrika
    "EGY": ("egyiptomi font", "E£"), "SUD": ("egyiptomi font", "E£"), "PAL": ("egyiptomi font", "E£"),
    "JOR": ("egyiptomi font", "E£"), "SYR": ("szíriai font", "LS"), "LEB": ("szíriai font", "LS"),
    "IRQ": ("rúpia", "Rs"), "SAU": ("rijál", "rijál"), "HEJ": ("hidzsázi rijál", "rijál"), "SHM": ("Mária Terézia-tallér", "MTT"),
    "ASR": ("Mária Terézia-tallér", "MTT"), "IMO": ("Mária Terézia-tallér", "MTT"), "YEM": ("Mária Terézia-tallér", "MTT"),
    "OMA": ("rúpia", "Rs"), "KUW": ("rúpia", "Rs"), "BHR": ("rúpia", "Rs"), "QAT": ("rúpia", "Rs"),
    "UAE": ("rúpia", "Rs"), "FSA": ("rúpia", "Rs"), "ETH": ("Mária Terézia-tallér", "MTT"),
    "LIB": ("libériai dollár", "$"),
    # Amerika
    "MEX": ("mexikói peso", "$"), "ARG": ("argentin peso", "$"), "BRA": ("milréis", "Rs"), "CHL": ("chilei peso", "$"),
    "COL": ("kolumbiai peso", "$"), "VEN": ("bolívar", "Bs"), "PRU": ("perui font", "Lp"), "BOL": ("boliviano", "Bs"),
    "ECU": ("sucre", "S/"), "PAR": ("paraguayi peso", "$"), "URG": ("uruguayi peso", "$"), "CUB": ("kubai peso", "$"),
    "DOM": ("dollár", "$"), "HAI": ("gourde", "G"), "GUA": ("guatemalai peso", "$"), "HON": ("hondurasi peso", "$"),
    "NIC": ("córdoba", "C$"), "ELS": ("colón", "₡"), "COS": ("colón", "₡"), "PAN": ("balboa", "B/."),
}

# Ezek a jelek a szám elé kerülnek ($1,2 milliárd); a többi betűjel a szám után (1,2 milliárd K).
ELOTAG_JELEK = {"$", "£", "¥", "₱", "₡", "E£", "C$", "B/.", "S/", "ƒ"}

"""Az országpanel kezdőadatai az 1921-es állapothoz.

Használat (a bot álljon le előtte): python -X utf8 tools/adatlapok_1921.py [db ...]   (alapból game.db)

Csak az ÜRES mezőket tölti ki, a kézzel átírt adatokhoz nem nyúl, ezért
bármikor újra futtatható. A játékosok által irányított országoknál csak a
hivatalos nevet tölti ki, mert ott a vezető és a párt a játékosé. A szimulációt
(government_type, economic_system) nem módosítja.
"""
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FIELDS = ("official_name", "leader_name", "leader_title", "state_form", "ideology", "state_religion")
ABS, CON, REG, EMP, ISL = "absolute_monarchy", "constitutional_monarchy", "regency", "empire", "islamic_monarchy"
PAR, PRE, SOV, MIL, DOM, COL = "parliamentary_republic", "presidential_republic", "soviet_republic", "military_rule", "dominion", "colonial"

# tag: (hivatalos név, vezető, cím, államforma, ideológia, államvallás, kormánypárt)
DATA = {
    "HUN": ("Magyar Királyság", "Horthy Miklós", "Kormányzó", REG, "conservatism", "none", "Keresztény Nemzeti Egyesülés Pártja"),
    "AUS": ("Osztrák Köztársaság", "Michael Hainisch", "Szövetségi elnök", PAR, "conservatism", "none", "Keresztényszociális Párt"),
    "CZE": ("Csehszlovák Köztársaság", "Tomáš Garrigue Masaryk", "Köztársasági elnök", PAR, "democracy", "none", None),
    "GER": ("Német Birodalom", "Friedrich Ebert", "Birodalmi elnök", PAR, "democracy", "none", "Weimari koalíció"),
    "POL": ("Lengyel Köztársaság", "Józef Piłsudski", "Államfő", PAR, "nationalism", None, None),
    "ROM": ("Román Királyság", "I. Ferdinánd", "Király", CON, "conservatism", "orthodox", "Néppárt"),
    "YUG": ("Szerb–Horvát–Szlovén Királyság", "I. Sándor", "Uralkodó", CON, "monarchism", "none", "Nemzeti Radikális Párt"),
    "BUL": ("Bolgár Cárság", "III. Borisz", "Cár", CON, "democracy", "orthodox", "Bolgár Földműves Népi Szövetség"),
    "GRE": ("Görög Királyság", "I. Konstantin", "Király", CON, "monarchism", "orthodox", "Néppárt"),
    "ALB": ("Albán Fejedelemség", None, "Régenstanács", REG, "conservatism", "none", None),
    "ITA": ("Olasz Királyság", "III. Viktor Emánuel", "Király", CON, "liberalism", "catholic", None),
    "FRA": ("Francia Köztársaság", "Alexandre Millerand", "Köztársasági elnök", PAR, "conservatism", "none", "Nemzeti Blokk"),
    "ENG": ("Nagy-Britannia és Írország Egyesült Királysága", "V. György", "Király", CON, "democracy", "anglican", "Liberális–konzervatív koalíció"),
    "SPR": ("Spanyol Királyság", "XIII. Alfonz", "Király", CON, "conservatism", "catholic", "Konzervatív Párt"),
    "POR": ("Portugál Köztársaság", "António José de Almeida", "Köztársasági elnök", PAR, "liberalism", "none", None),
    "BEL": ("Belga Királyság", "I. Albert", "Király", CON, "democracy", "none", None),
    "HOL": ("Holland Királyság", "Vilma", "Királynő", CON, "conservatism", "none", None),
    "LUX": ("Luxemburgi Nagyhercegség", "Sarolta", "Nagyhercegnő", CON, "conservatism", "none", "Jobboldali Párt"),
    "SWI": ("Svájci Államszövetség", "Edmund Schulthess", "Szövetségi elnök", PAR, "democracy", "none", None),
    "DEN": ("Dán Királyság", "X. Keresztély", "Király", CON, "liberalism", "protestant", "Venstre"),
    "ICE": ("Izlandi Királyság", "X. Keresztély", "Király", CON, "democracy", "protestant", None),
    "NOR": ("Norvég Királyság", "VII. Haakon", "Király", CON, "democracy", "protestant", None),
    "SWE": ("Svéd Királyság", "V. Gusztáv", "Király", CON, "democracy", "protestant", None),
    "FIN": ("Finn Köztársaság", "Kaarlo Juho Ståhlberg", "Köztársasági elnök", PAR, "democracy", None, None),
    "EST": ("Észt Köztársaság", "Konstantin Päts", "Államvén", PAR, "democracy", "none", None),
    "LAT": ("Lett Köztársaság", "Jānis Čakste", "Államfő", PAR, "democracy", "none", None),
    "LIT": ("Litván Köztársaság", "Aleksandras Stulginskis", "Köztársasági elnök", PAR, "democracy", "none", None),
    "CLT": ("Közép-Litván Köztársaság", "Lucjan Żeligowski", "Tábornok", MIL, "nationalism", None, None),
    "SOV": ("Orosz Szovjet Szövetségi Szocialista Köztársaság", "Vlagyimir Iljics Lenin", "A Népbiztosok Tanácsának elnöke", SOV, "communism", "atheist", "Oroszországi Kommunista (bolsevik) Párt"),
    "UKR": ("Ukrán Szovjet Szocialista Köztársaság", "Hrisztian Rakovszkij", "A Népbiztosok Tanácsának elnöke", SOV, "communism", "atheist", "Ukrajna Kommunista (bolsevik) Pártja"),
    "BLR": ("Belorusz Szovjet Szocialista Köztársaság", "Alekszandr Cservjakov", "A Központi Végrehajtó Bizottság elnöke", SOV, "communism", "atheist", "Belorusz Kommunista (bolsevik) Párt"),
    "ARM": ("Örmény Szovjet Szocialista Köztársaság", None, None, SOV, "communism", "atheist", None),
    "AZR": ("Azerbajdzsáni Szovjet Szocialista Köztársaság", "Nariman Narimanov", "A Népbiztosok Tanácsának elnöke", SOV, "communism", "atheist", None),
    "GEO": ("Grúz Demokratikus Köztársaság", "Noe Zsordania", "Kormányfő", PAR, "social_democracy", None, "Grúz Szociáldemokrata Párt"),
    "FER": ("Távol-keleti Köztársaság", "Alekszandr Krasznoscsokov", "Kormányfő", PRE, "communism", None, None),
    "BUK": ("Buharai Szovjet Népköztársaság", None, None, SOV, "communism", None, None),
    "KHO": ("Horezmi Szovjet Népköztársaság", None, None, SOV, "communism", None, None),
    "TMB": (None, "Alekszandr Antonov", "Felkelővezér", MIL, None, None, None),
    "UNG": (None, "Roman von Ungern-Sternberg", "Altábornagy", MIL, "monarchism", None, None),
    "TUR": ("Oszmán Birodalom", "VI. Mehmed", "Szultán", EMP, "monarchism", "sunni", None),
    "USA": ("Amerikai Egyesült Államok", "Warren G. Harding", "Elnök", PRE, "liberalism", "none", "Republikánus Párt"),
    "CAN": ("Kanadai Domínium", "Arthur Meighen", "Miniszterelnök", DOM, "conservatism", "none", "Konzervatív Párt"),
    "AST": ("Ausztrál Államszövetség", "Billy Hughes", "Miniszterelnök", DOM, "nationalism", "none", "Nacionalista Párt"),
    "NZL": ("Új-Zélandi Domínium", "William Massey", "Miniszterelnök", DOM, "conservatism", "none", "Reformpárt"),
    "SAF": ("Dél-afrikai Unió", "Jan Smuts", "Miniszterelnök", DOM, "conservatism", "none", "Dél-afrikai Párt"),
    "IRE": ("Ír Köztársaság", "Éamon de Valera", "Elnök", PAR, "nationalism", None, "Sinn Féin"),
    "RAJ": ("Brit Indiai Birodalom", "Lord Reading", "Alkirály", COL, None, "none", None),
    "MAL": ("Brit Malájföld", None, None, COL, None, None, None),
    "KEN": ("Kenyai Gyarmat és Protektorátus", None, None, COL, None, None, None),
    "INS": ("Holland Kelet-India", "Dirk Fock", "Főkormányzó", COL, None, None, None),
    "FOR": ("Tajvani Főkormányzóság", "Den Kendzsiró", "Főkormányzó", COL, None, "shinto", None),
    "PAL": ("Palesztinai Brit Mandátum", "Herbert Samuel", "Főbiztos", COL, None, None, None),
    "LEB": ("Nagy-Libanon", "Henri Gouraud", "Főbiztos", COL, None, None, None),
    "JAP": ("Japán Birodalom", "Josihito (Taisó)", "Császár", EMP, "conservatism", "shinto", "Rikken Szeijúkai"),
    "CHI": ("Kínai Köztársaság", "Hszü Si-csang", "Elnök", PRE, "militarism", "none", "Csili klikk"),
    "FNG": (None, "Csang Co-lin", "Hadúr", MIL, "militarism", None, None),
    "ANH": (None, "Tuan Csi-zsuj", "Hadúr", MIL, "militarism", None, None),
    "SHX": (None, "Jen Hszi-san", "Hadúr", MIL, "militarism", None, None),
    "SIK": (None, "Jang Ceng-hszin", "Kormányzó", MIL, "authoritarian", None, None),
    "GDC": (None, "Csen Csiung-ming", "Tábornok", MIL, "nationalism", None, None),
    "MON": ("Mongólia", "Bogd kán", "Kán", ABS, "clericalism", "buddhist", None),
    "TIB": ("Tibet", "Thubten Gyaco", "A 13. dalai láma", "theocracy", "clericalism", "buddhist", None),
    "NEP": ("Nepáli Királyság", "Tribhuvan", "Király", ABS, "monarchism", "hindu", None),
    "BHU": ("Bhutáni Királyság", "Ugyen Wangcsuk", "Király", ABS, "monarchism", "buddhist", None),
    "SIA": ("Sziámi Királyság", "VI. Ráma (Vadzsiravudh)", "Király", ABS, "monarchism", "buddhist", None),
    "AFG": ("Afganisztáni Emírség", "Amanullah kán", "Emír", ISL, "monarchism", "sunni", None),
    "PER": ("Perzsa Birodalom", "Ahmad sah Kádzsár", "Sah", EMP, "monarchism", "shia", None),
    "GIL": ("Perzsa Szovjet Szocialista Köztársaság", "Mirza Kucsik kán", "Forradalmi vezető", SOV, "communism", None, None),
    "IRQ": ("Iraki Királyság", "I. Fejszál", "Király", CON, "monarchism", None, None),
    "JOR": ("Transzjordániai Emírség", "Abdulláh", "Emír", ISL, "monarchism", "sunni", None),
    "SAU": ("Nedzsdi Szultánság", "Ibn Szaúd", "Szultán", ISL, "clericalism", "sunni", None),
    "YEM": ("Jemeni Mutavakkilita Királyság", "Jahja Muhammad Hamid ed-Din", "Imám és király", ABS, "clericalism", "shia", None),
    "KUW": ("Kuvaiti Sejkség", "Ahmad al-Dzsáber al-Szabáh", "Sejk", ISL, "monarchism", None, None),
    "OMA": ("Maszkati és Ománi Szultánság", "Tajmúr bin Fejszál", "Szultán", ISL, "monarchism", None, None),
    "ETH": ("Etióp Birodalom", "Zauditu", "Császárnő", EMP, "monarchism", "orthodox", None),
    "LIB": ("Libériai Köztársaság", "Charles D. B. King", "Elnök", PRE, None, "none", "Igaz Whig Párt"),
    "MEX": ("Mexikói Egyesült Államok", "Álvaro Obregón", "Elnök", PRE, None, "none", None),
    "BRA": ("Brazil Egyesült Államok", "Epitácio Pessoa", "Elnök", PRE, None, "none", None),
    "ARG": ("Argentin Köztársaság", "Hipólito Yrigoyen", "Elnök", PRE, "democracy", None, "Radikális Polgári Unió"),
    "CHL": ("Chilei Köztársaság", "Arturo Alessandri", "Elnök", PRE, "liberalism", "catholic", "Liberális Szövetség"),
    "PRU": ("Perui Köztársaság", "Augusto B. Leguía", "Elnök", PRE, "authoritarian", "catholic", None),
    "BOL": ("Bolíviai Köztársaság", "Bautista Saavedra", "Elnök", PRE, None, "catholic", "Republikánus Párt"),
    "VEN": ("Venezuelai Egyesült Államok", "Juan Vicente Gómez", "Diktátor", MIL, "authoritarian", None, None),
    "COL": ("Kolumbiai Köztársaság", None, "Elnök", PRE, "conservatism", "catholic", "Konzervatív Párt"),
    "ECU": ("Ecuadori Köztársaság", "José Luis Tamayo", "Elnök", PRE, "liberalism", "none", "Liberális Párt"),
    "PAR": ("Paraguayi Köztársaság", None, "Elnök", PRE, "liberalism", "catholic", "Liberális Párt"),
    "URG": ("Uruguayi Keleti Köztársaság", "Baltasar Brum", "Elnök", PRE, "democracy", "none", "Colorado Párt"),
    "CUB": ("Kubai Köztársaság", "Alfredo Zayas", "Elnök", PRE, None, "none", None),
    "PAN": ("Panamai Köztársaság", "Belisario Porras", "Elnök", PRE, "liberalism", None, "Liberális Párt"),
    "COS": ("Costa Rica-i Köztársaság", "Julio Acosta García", "Elnök", PRE, "democracy", "catholic", None),
    "GUA": ("Guatemalai Köztársaság", None, "Elnök", PRE, None, None, None),
    "HON": ("Hondurasi Köztársaság", None, "Elnök", PRE, None, None, None),
    "NIC": ("Nicaraguai Köztársaság", "Diego Manuel Chamorro", "Elnök", PRE, "conservatism", None, "Konzervatív Párt"),
    "ELS": ("Salvadori Köztársaság", "Jorge Meléndez", "Elnök", PRE, None, None, None),
    "HAI": ("Haiti Köztársaság", "Philippe Sudré Dartiguenave", "Elnök", PRE, None, "catholic", None),
    "DOM": ("Dominikai Köztársaság", None, "Amerikai katonai kormányzó", MIL, None, None, None),
}


def update_db(path):
    if not os.path.exists(path):
        sys.exit(f"Nincs ilyen adatbázis: {path}")
    db = sqlite3.connect(path)
    cols = {r[1] for r in db.execute("pragma table_info(countries)")}
    for f in FIELDS:
        if f not in cols:
            db.execute(f"alter table countries add column {f} varchar")
    has_party = db.execute("select 1 from sqlite_master where type='table' and name='political_profiles'").fetchone()
    # ahol már vannak pártok (tools/politika_1921.py), ott a kormánypárt onnan jön
    partos = {r[0] for r in db.execute("select distinct country_id from political_parties")} if db.execute(
        "select 1 from sqlite_master where type='table' and name='political_parties'").fetchone() else set()
    filled = 0
    for tag, (*values, party) in DATA.items():
        row = db.execute("select id, discord_user_id from countries where tag=?", (tag,)).fetchone()
        if not row:
            continue
        cid, player = row
        fields = list(zip(FIELDS, values))[:1 if player is not None else None]
        for field, value in fields:
            if value:
                filled += db.execute(
                    f"update countries set {field}=? where id=? and ({field} is null or {field}='')", (value, cid)
                ).rowcount
        if party and has_party and player is None and cid not in partos:
            # a "Nemzeti Kormány" a bot alapértéke, az felülírható
            filled += db.execute(
                "update political_profiles set ruling_party=? where country_id=? and coalesce(ruling_party,'') in ('','Nemzeti Kormány')",
                (party, cid),
            ).rowcount
            filled += db.execute(
                """insert into political_profiles (country_id, political_power, ruling_party, opposition_strength, last_emergency_round)
                   select ?, 50.0, ?, 0.2, -10 where not exists (select 1 from political_profiles where country_id=?)""",
                (cid, party, cid),
            ).rowcount
    db.commit()
    db.close()
    print(f"{os.path.basename(path)}: {filled} mező kitöltve" + ("" if has_party else " (a pártokhoz előbb egyszer el kell indítani a botot)"))


if __name__ == "__main__":
    for d in sys.argv[1:] or [os.path.join(ROOT, "game.db")]:
        update_db(d)

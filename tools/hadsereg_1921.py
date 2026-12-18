"""1921. januári haderők. A HOI4 1936-os kezdőseregei helyett a valós 1921-es állapot.

A többi 1921-es eszköz után kell futtatni (a bot álljon le):
    python -X utf8 tools/hadsereg_1921.py game.db [további.db ...]

Mit csinál:
  - Minden ország haderejét felülírja az alábbi táblával; aki nincs a táblában, annak nincs hadereje
    (rendőrség, csendőrség nem számít).
  - Beállítja a katonai profilt: doktrína, felszereltség, sorozási arány, békeszerződéses korlát.
  - A katonai költségvetést (economic_policies.military_ratio) a tényleges fenntartáshoz igazítja,
    hogy senki ne fusson hiányba már az első körben.
  - A régi hadseregcsoportokat törli, és az új haderőt alapbeosztásba szervezi.

Léptékek (cogs/military.py): gyalogos hadosztály 12 000 fő, lovas dandár 6 000, milícia 10 000,
tüzérezred 2 500, csatahajó-kötelék kb. 3-4 dreadnought. Az „aktív/tartalék” párból a tartalék a
mozgósítható, félig feltöltött kötelék. A flották a washingtoni egyezmény előtti állapotot mutatják,
nagy részük tartalékban (a háború után sok hajót leállítottak).
"""
import asyncio
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

RÖVID = {
    "inf": "infantry", "mil": "militia", "mtn": "mountaineers", "mar": "marines", "cav": "cavalry",
    "ac": "armored_car", "lt": "light_armor", "art": "field_artillery", "hart": "heavy_artillery",
    "eng": "engineers", "rec": "recon_air", "ftr": "fighter", "bmb": "bomber",
    "pat": "coastal_patrol", "dd": "destroyer", "cr": "cruiser", "ss": "submarine", "bb": "battleship",
    "cv": "carrier",
}

# tag: haderő ("kód=aktív/tartalék"), doktrína, felszereltség, sorozási arány
HADERO = {
    # --- nagyhatalmak
    "FRA": ("inf=45/20 cav=8/2 art=14/4 hart=3/2 lt=5/2 ac=2 eng=3 rec=6 ftr=4/2 bmb=1 "
            "bb=1/2 cr=1/2 dd=3/2 ss=2/2 pat=2", "trench_defense", "standard", 0.03),
    "ENG": ("inf=16/10 cav=4/2 art=7/3 hart=2/1 lt=3/2 ac=4 eng=2 rec=4 ftr=4/2 bmb=1 "
            "bb=3/5 cv=0/1 cr=3/4 dd=5/4 ss=2/3 pat=2", "grand_fleet", "standard", 0.025),
    "USA": ("inf=12/10 cav=4/2 mar=2 art=5/4 lt=1/2 ac=1 eng=2 rec=3 ftr=2/2 "
            "bb=3/4 cr=1/2 dd=6/8 ss=2/3 pat=1", "grand_fleet", "standard", 0.025),
    "JAP": ("inf=21/10 cav=4 art=6/3 hart=1 eng=2 rec=2 ftr=1/1 "
            "bb=2/2 cr=2/2 dd=4/3 ss=1/2 pat=1", "grand_fleet", "standard", 0.025),
    "ITA": ("inf=22/14 cav=4/2 mtn=4/2 art=7/4 hart=2 lt=1 ac=1 eng=2 rec=3 ftr=2/2 bmb=1 "
            "bb=1/2 cr=1/1 dd=3/2 ss=2/2 pat=2", "trench_defense", "standard", 0.025),
    "SOV": ("inf=60/40 cav=20/5 mil=8 art=10/5 ac=3 rec=2 ftr=1 bb=0/2 cr=0/1 dd=1/2 ss=1/1 pat=2",
            "mass_assault", "austerity", 0.03),
    "GER": ("inf=7 cav=3 cr=1/1 dd=1/1 pat=2", "mobile_warfare", "elite", 0.015),  # versailles-i Reichswehr
    # --- Közép- és Kelet-Európa
    "POL": ("inf=35/15 cav=10/2 art=10/4 hart=2 lt=1 ac=1 eng=2 rec=3 ftr=2/1 pat=1",
            "mass_assault", "austerity", 0.035),
    "CLT": ("inf=2 cav=1", "mass_assault", "austerity", 0.025),  # Żeligowski hadosztályai
    "AUS": ("inf=2 cav=1", "trench_defense", "standard", 0.015),  # Saint-Germain: 30 000 fő
    "HUN": ("inf=2 cav=1 art=1", "trench_defense", "standard", 0.015),  # Trianon: 35 000 fő
    "BUL": ("inf=1 cav=1", "trench_defense", "standard", 0.015),  # Neuilly: 20 000 fő
    "CZE": ("inf=10/4 cav=2 mtn=2 art=4/2 hart=1 ac=1 eng=1 rec=1 ftr=1", "trench_defense", "standard", 0.025),
    "ROM": ("inf=12/8 cav=3/1 mtn=2 art=4/2 eng=1 rec=1 ftr=1 pat=1 dd=0/1", "trench_defense", "austerity", 0.025),
    "YUG": ("inf=12/6 cav=2 mtn=1 art=3/1 eng=1 rec=1 pat=1", "trench_defense", "austerity", 0.025),
    "GRE": ("inf=14/4 cav=2 art=4/1 hart=1 eng=1 rec=1 cr=1 dd=2 pat=1", "trench_defense", "standard", 0.04),
    "ALB": ("mil=1", "trench_defense", "austerity", 0.025),
    "FIN": ("inf=3/2 mtn=1 art=1 pat=1", "trench_defense", "standard", 0.025),
    "EST": ("inf=2 pat=1", "trench_defense", "austerity", 0.025),
    "LAT": ("inf=2", "trench_defense", "austerity", 0.025),
    "LIT": ("inf=2/1 cav=1", "trench_defense", "austerity", 0.025),
    # --- Nyugat- és Észak-Európa
    "SPR": ("inf=14/6 cav=3 mtn=2 art=4/2 hart=1 ac=1 eng=1 rec=2 bb=0/1 cr=1 dd=1 ss=1 pat=1",
            "trench_defense", "standard", 0.025),
    "POR": ("inf=3/2 art=1 dd=1 pat=1", "trench_defense", "austerity", 0.025),
    "BEL": ("inf=5/3 cav=1 art=2 eng=1 rec=1", "trench_defense", "standard", 0.025),
    "HOL": ("inf=3/3 cav=1 art=1 rec=1 cr=1 dd=1 ss=1 pat=1", "trench_defense", "standard", 0.025),
    "SWE": ("inf=4/4 cav=1 art=2 rec=1 cr=1 dd=1 ss=1 pat=2", "trench_defense", "standard", 0.025),
    "NOR": ("inf=2/2 art=1 pat=2", "trench_defense", "standard", 0.025),
    "DEN": ("inf=2/1 pat=1", "trench_defense", "standard", 0.025),
    "SWI": ("mil=6/6 mtn=2 art=1", "trench_defense", "standard", 0.025),  # milíciahadsereg
    "IRE": ("mil=1", "mass_assault", "austerity", 0.025),  # IRA-oszlopok a függetlenségi háborúban
    # --- polgárháborús és szovjet államok
    "UKR": ("inf=4/2 cav=2", "mass_assault", "austerity", 0.025),
    "BLR": ("inf=1", "mass_assault", "austerity", 0.025),
    "AZR": ("inf=1", "mass_assault", "austerity", 0.025),
    "ARM": ("inf=1", "mass_assault", "austerity", 0.025),
    "GEO": ("inf=2/1 mil=2 mtn=1 art=1", "trench_defense", "austerity", 0.025),
    "FER": ("inf=5/2 cav=2 art=1", "mass_assault", "austerity", 0.025),  # Néphadsereg
    "PGF": ("inf=1 cav=1 mil=1", "trench_defense", "austerity", 0.025),  # Kappel-féle fehérek
    "UNG": ("cav=1", "mobile_warfare", "austerity", 0.025),  # Ázsiai Lovashadosztály
    "TMB": ("mil=4 cav=2", "mass_assault", "austerity", 0.025),  # Antonov parasztserege
    "BAS": ("cav=2", "mass_assault", "austerity", 0.025),
    "BUK": ("inf=1 mil=1", "mass_assault", "austerity", 0.025),
    "KHO": ("mil=1", "mass_assault", "austerity", 0.025),
    "GIL": ("mil=1", "mass_assault", "austerity", 0.025),
    # --- Közel-Kelet
    "TUR": ("inf=10/4 cav=4/1 mil=3 art=3/1 eng=1", "mass_assault", "austerity", 0.04),  # ankarai Nagy Nemzetgyűlés
    "PER": ("inf=1 cav=2 mil=1", "trench_defense", "austerity", 0.025),  # perzsa kozákdandár
    "AFG": ("inf=2 cav=2 mil=2", "mass_assault", "austerity", 0.025),
    "SAU": ("cav=2 mil=1", "mobile_warfare", "austerity", 0.025),  # ihván
    "HEJ": ("cav=1 mil=1", "trench_defense", "austerity", 0.025),
    "SHM": ("cav=1", "mobile_warfare", "austerity", 0.025),
    "YEM": ("mil=3", "trench_defense", "austerity", 0.025),
    "EGY": ("mil=1", "trench_defense", "austerity", 0.025),
    "IRQ": ("mil=1", "trench_defense", "austerity", 0.025),  # asszír és arab levik
    "SYR": ("inf=2 mil=1", "trench_defense", "standard", 0.025),  # Levantei Hadsereg
    # --- Ázsia
    "RAJ": ("inf=12/4 cav=4 mtn=2 art=3 ac=1 rec=1 pat=1", "trench_defense", "standard", 0.025),
    "SIA": ("inf=4/2 cav=1 art=1 dd=0/1 pat=1", "trench_defense", "austerity", 0.025),
    "NEP": ("mil=2", "trench_defense", "austerity", 0.025),
    "TIB": ("mil=2 cav=1", "trench_defense", "austerity", 0.025),
    "INS": ("inf=2 mil=1 pat=1", "trench_defense", "standard", 0.025),  # KNIL
    "INC": ("inf=1 mil=1", "trench_defense", "standard", 0.025),
    "MAL": ("mil=1", "trench_defense", "standard", 0.025),
    "PHI": ("mil=1", "trench_defense", "standard", 0.025),  # Fülöp-szigeteki felderítők
    # --- kínai hadurak
    "CHI": ("inf=15/5 mil=5 cav=3 art=3", "mass_assault", "austerity", 0.025),
    "FNG": ("inf=12/3 cav=4 mil=3 art=3", "mass_assault", "austerity", 0.025),
    "ANH": ("inf=3 mil=2", "mass_assault", "austerity", 0.025),
    "CQC": ("inf=4 mil=6", "mass_assault", "austerity", 0.025),
    "GDC": ("inf=4/1 mil=2 pat=1", "mass_assault", "austerity", 0.025),
    "GXC": ("inf=4 mil=2", "mass_assault", "austerity", 0.025),
    "HNC": ("inf=3 mil=2", "mass_assault", "austerity", 0.025),
    "YUN": ("inf=4 mil=2 mtn=1", "mass_assault", "austerity", 0.025),
    "SHX": ("inf=4 mil=2 art=1", "trench_defense", "austerity", 0.025),
    "SHN": ("inf=2 mil=2", "mass_assault", "austerity", 0.025),
    "XSM": ("cav=3 mil=1", "mobile_warfare", "austerity", 0.025),
    "SIK": ("inf=1 cav=1 mil=1", "trench_defense", "austerity", 0.025),
    "NHC": ("cav=1 mil=1", "mobile_warfare", "austerity", 0.025),
    "KNG": ("mil=1", "trench_defense", "austerity", 0.025),
    # --- Afrika
    "ETH": ("mil=5 cav=2", "mass_assault", "austerity", 0.025),
    "LIB": ("mil=1", "trench_defense", "austerity", 0.025),
    "ALG": ("inf=2", "trench_defense", "standard", 0.025),  # XIX. hadtest
    "MOR": ("inf=3 cav=1 mil=1", "trench_defense", "standard", 0.025),
    "TUN": ("inf=1", "trench_defense", "standard", 0.025),
    "AOF": ("inf=1/1 mil=1", "trench_defense", "austerity", 0.025),  # szenegáli lövészek
    "AEF": ("mil=1", "trench_defense", "austerity", 0.025),
    "MAD": ("mil=1", "trench_defense", "austerity", 0.025),
    "LBA": ("inf=1", "trench_defense", "standard", 0.025),
    "ERI": ("mil=1", "trench_defense", "austerity", 0.025),
    "SOM": ("mil=1", "trench_defense", "austerity", 0.025),
    "COG": ("mil=1", "trench_defense", "austerity", 0.025),  # Force Publique
    "ANG": ("mil=1", "trench_defense", "austerity", 0.025),
    "MZB": ("mil=1", "trench_defense", "austerity", 0.025),
    "SAF": ("inf=1/1 mil=2 cav=1", "trench_defense", "standard", 0.025),
    "NGA": ("mil=1", "trench_defense", "austerity", 0.025),  # Nyugat-afrikai Határvédelem
    "GHA": ("mil=1", "trench_defense", "austerity", 0.025),
    "KEN": ("mil=1", "trench_defense", "austerity", 0.025),  # King's African Rifles
    "SUD": ("mil=1", "trench_defense", "austerity", 0.025),
    # --- Dominiumok
    "CAN": ("inf=1/2 mil=2 pat=1", "trench_defense", "standard", 0.025),
    "AST": ("inf=1/3 mil=2 cr=1 dd=1 pat=1", "trench_defense", "standard", 0.025),
    "NZL": ("mil=1", "trench_defense", "standard", 0.025),
    # --- Amerika
    "ARG": ("inf=4/4 cav=2 mtn=1 art=2 bb=1 cr=1 dd=1 pat=1", "trench_defense", "standard", 0.025),
    "BRA": ("inf=6/4 cav=2 art=2 bb=1 cr=1 dd=1 pat=1", "trench_defense", "austerity", 0.025),
    "CHL": ("inf=3/2 cav=1 mtn=1 art=1 bb=0/1 cr=0/1 dd=1 ss=1", "trench_defense", "standard", 0.025),
    "MEX": ("inf=6/2 cav=4 mil=3 art=1 pat=1", "mass_assault", "austerity", 0.025),
    "PRU": ("inf=2 cav=1 art=1 cr=1", "trench_defense", "austerity", 0.025),
    "COL": ("inf=2 mil=1", "trench_defense", "austerity", 0.025),
    "VEN": ("inf=2", "trench_defense", "austerity", 0.025),
    "BOL": ("inf=2/1 cav=1", "trench_defense", "austerity", 0.025),
    "PAR": ("inf=1 mil=1", "trench_defense", "austerity", 0.025),
    "URG": ("inf=1/1 cav=1 pat=1", "trench_defense", "standard", 0.025),
    "ECU": ("inf=1 mil=1", "trench_defense", "austerity", 0.025),
    "CUB": ("inf=1 pat=1", "trench_defense", "austerity", 0.025),
    "GUA": ("mil=1", "trench_defense", "austerity", 0.025),
    "HON": ("mil=1", "trench_defense", "austerity", 0.025),
    "ELS": ("mil=1", "trench_defense", "austerity", 0.025),
    "NIC": ("mil=1", "trench_defense", "austerity", 0.025),
    "COS": ("mil=1", "trench_defense", "austerity", 0.025),
}

# békeszerződéses létszámkorlát (fő); a cogs/military.py TREATY_CAPS-szal egyezik
KORLATOZOTT = {"GER", "AUS", "HUN", "BUL"}


def bont(sor: str) -> dict:
    ki = {}
    for darab in sor.split():
        kod, szam = darab.split("=")
        akt, _, tart = szam.partition("/")
        ki[RÖVID[kod]] = (int(akt), int(tart or 0))
    return ki


async def _semafrissites() -> None:
    """A bot indításkori sémafrissítése (init_db + a cogok cog_load-migrációi), hogy régi mentésen is fusson."""
    import glob
    import importlib
    import inspect
    import types

    from discord.ext import commands

    E = sys.modules["database.engine"]
    await E.init_db()
    gyoker = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for f in sorted(glob.glob(os.path.join(gyoker, "cogs", "*.py"))):
        m = importlib.import_module("cogs." + os.path.basename(f)[:-3])
        for _, cl in inspect.getmembers(m, inspect.isclass):
            if (issubclass(cl, commands.Cog) and cl.__module__ == m.__name__ and "cog_load" in cl.__dict__
                    and cl.__name__ != "KonyveloCog"):
                try:
                    await cl.cog_load(types.SimpleNamespace(bot=None))
                except Exception as e:  # egy-egy cog háttérfeladata bot nélkül nem indul, a migráció lefutott
                    print(f"  ({cl.__name__}: {e.__class__.__name__})")


async def apply(db_path: str) -> None:
    from sqlalchemy import delete, select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    import database.engine  # noqa: F401  (a DATABASE_URL-t a főprogram állítja be)
    await _semafrissites()

    from cogs.military import (MilitaryProfile, MilitaryUnit, MilitaryVariant, calculate_manpower_stats,
                               calculate_military_summary)
    from database.models import Country, Hadseregcsoport, HadseregcsoportEgyseg
    from simulation import hadseregcsoport as hcs
    from simulation.economy import EconomicPolicy

    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    Session = async_sessionmaker(engine, expire_on_commit=False)
    jelentes = []
    async with Session() as s:
        orszagok = (await s.scalars(select(Country))).all()
        ismeretlen = set(HADERO) - {c.tag for c in orszagok}
        if ismeretlen:
            raise SystemExit(f"Nincs ilyen ország az adatbázisban: {sorted(ismeretlen)}")

        await s.execute(delete(HadseregcsoportEgyseg))
        await s.execute(delete(Hadseregcsoport))
        await s.execute(delete(MilitaryVariant))
        await s.execute(delete(MilitaryUnit))
        await s.flush()

        for c in orszagok:
            sor = HADERO.get(c.tag)
            prof = await s.scalar(select(MilitaryProfile).where(MilitaryProfile.country_id == c.id))
            if not prof:
                prof = MilitaryProfile(country_id=c.id, loyalty=0.8, fortification_level=0, support_focus="balanced")
                s.add(prof)
            prof.treaty_restricted = c.tag in KORLATOZOTT
            if sor:
                egysegek, doktrina, felsz, sorozas = sor
                prof.doctrine, prof.equipment_tier, prof.conscription_rate = doktrina, felsz, sorozas
                for kod, (akt, tart) in bont(egysegek).items():
                    s.add(MilitaryUnit(country_id=c.id, unit_code=kod, active_count=akt, reserve_count=tart,
                                       training_count=0, training_rounds_left=0))
            else:
                prof.doctrine, prof.equipment_tier, prof.conscription_rate = "trench_defense", "austerity", 0.025
        await s.flush()

        # katonai költségvetés a fenntartáshoz, létszám a sorozási kerethez
        for c in orszagok:
            if c.tag not in HADERO or not c.gdp:
                continue
            osszegzes = await calculate_military_summary(s, c)
            fenntartas = float(osszegzes["upkeep"])
            arany = max(0.02, math.ceil(fenntartas / c.gdp * 200) / 200)  # fél százalékra felfelé
            pol = await s.scalar(select(EconomicPolicy).where(EconomicPolicy.country_id == c.id))
            if not pol:
                pol = EconomicPolicy(country_id=c.id)
                s.add(pol)
            pol.military_ratio = arany
            prof = osszegzes["profile"]
            keret, lekotve, _ = await calculate_manpower_stats(s, c, prof)
            # háborúzó, felkelő és törzsi haderőknél a sorozási arány a valós mozgósításhoz igazodik
            if lekotve > keret and not prof.treaty_restricted and c.total_population:
                kell = lekotve / c.total_population * 1.05
                prof.conscription_rate = min(0.15, math.ceil(kell * 200) / 200)
                keret, lekotve, _ = await calculate_manpower_stats(s, c, prof)
            jelentes.append((c.tag, fenntartas / c.gdp * 100, arany * 100, lekotve, keret, prof.conscription_rate))

        for c in orszagok:
            await hcs.alap_beosztas(s, c)
        await s.commit()
    await engine.dispose()

    print(f"{db_path}: {len(HADERO)} ország haderővel")
    tul = [j for j in jelentes if j[3] > j[4]]
    for tag, f, a, lek, ker, sor in sorted(jelentes, key=lambda j: -j[1])[:15]:
        print(f"  {tag}: fenntartás a GDP {f:.1f}%-a, katonai keret {a:.1f}%, létszám {lek:,} / {ker:,} ({sor:.1%})")
    for tag, f, a, lek, ker, _s in tul:
        print(f"  FIGYELEM {tag}: a lekötött létszám ({lek:,}) nagyobb a sorozási keretnél ({ker:,})")


if __name__ == "__main__":
    import subprocess
    if sys.argv[1:2] == ["--egy"]:
        asyncio.run(apply(sys.argv[2]))
    else:
        # adatbázisonként külön folyamat, mert a database.engine a DATABASE_URL-t importkor olvassa
        for db in sys.argv[1:]:
            ut = os.path.abspath(db).replace("\\", "/")
            env = dict(os.environ, DATABASE_URL=f"sqlite+aiosqlite:///{ut}")
            subprocess.run([sys.executable, "-X", "utf8", os.path.abspath(__file__), "--egy", ut], env=env, check=True)

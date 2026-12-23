from typing import AsyncGenerator
from contextlib import asynccontextmanager
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from config import Config
from database.models import Base

# SQLite-nál egyszerre csak egy író lehet. Ha épp más ír (pl. körzárás), a parancs ne dobjon
# azonnal „database is locked” hibát 5 mp után, hanem várjon legfeljebb 60 másodpercig (a körzárás SRK-n ennyi is lehet).
_connect_args = {"timeout": 60} if Config.DATABASE_URL.startswith("sqlite") else {}
engine = create_async_engine(Config.DATABASE_URL, echo=False, connect_args=_connect_args)
SessionLocal = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)


def _migrate_sqlite_columns(sync_conn) -> None:
    """Safely add new columns to existing SQLite tables without data loss."""
    result = sync_conn.execute(text("PRAGMA table_info(countries)"))
    existing_cols = {row[1] for row in result.fetchall()}
    if not existing_cols:
        return

    migrations = [
        ("intel_level", "INTEGER DEFAULT 1"),
        ("counter_intel_level", "INTEGER DEFAULT 1"),
        ("construction_used_this_round", "FLOAT DEFAULT 0.0"),
        ("spy_cooldowns", "JSON DEFAULT '{}'"),
        ("military_budget_ratio", "FLOAT DEFAULT 0.03"),
        ("civil_budget_ratio", "FLOAT DEFAULT 0.03"),
        ("research_budget_ratio", "FLOAT DEFAULT 0.02"),
        ("infrastructure_budget_ratio", "FLOAT DEFAULT 0.02"),
        ("education_budget_ratio", "FLOAT DEFAULT 0.03"),
        ("healthcare_budget_ratio", "FLOAT DEFAULT 0.03"),
        ("status", "VARCHAR DEFAULT 'active'"),
        ("occupier_country_id", "INTEGER"),
        ("exiled_in_country_id", "INTEGER"),
        ("resistance_strength", "FLOAT DEFAULT 0.0"),
        ("overlord_id", "INTEGER"),
        ("subject_type", "VARCHAR"),
        ("autonomy", "FLOAT DEFAULT 0.0"),
        ("tribute_rate", "FLOAT DEFAULT 0.0"),
        ("official_name", "VARCHAR"),
        ("leader_name", "VARCHAR"),
        ("leader_title", "VARCHAR"),
        ("leader_image", "VARCHAR"),
        ("state_form", "VARCHAR"),
        ("ideology", "VARCHAR"),
        ("state_religion", "VARCHAR"),
        ("klikk_tomb", "VARCHAR"),
        ("klikk_szerep", "VARCHAR"),
    ]
    for col_name, col_def in migrations:
        if col_name not in existing_cols:
            sync_conn.execute(text(f"ALTER TABLE countries ADD COLUMN {col_name} {col_def}"))

    prov_cols = {row[1] for row in sync_conn.execute(text("PRAGMA table_info(provinces)")).fetchall()}
    if prov_cols and "coal" not in prov_cols:
        sync_conn.execute(text("ALTER TABLE provinces ADD COLUMN coal FLOAT DEFAULT 0.0"))

    cs_cols = {row[1] for row in sync_conn.execute(text("PRAGMA table_info(hadseregcsoportok)")).fetchall()}
    for nev, tipus in (("kikuldve_ido", "DATETIME"), ("kikuldve_haboru", "INTEGER")):
        if cs_cols and nev not in cs_cols:
            sync_conn.execute(text(f"ALTER TABLE hadseregcsoportok ADD COLUMN {nev} {tipus}"))

    sec_tbl = sync_conn.execute(
        text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sectors'")
    ).first()
    if sec_tbl:
        sync_conn.execute(
            text(
                """
                DELETE FROM sectors
                WHERE id NOT IN (
                    SELECT MIN(id)
                    FROM sectors
                    GROUP BY country_id, name
                )
                """
            )
        )
        sync_conn.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_country_sector ON sectors(country_id, name)"
            )
        )

    mon_tbl = sync_conn.execute(
        text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='monetary_states'")
    ).first()
    if mon_tbl:
        sync_conn.execute(
            text("UPDATE monetary_states SET auto_monetize_deficit = 0 WHERE money_printed_total = 0")
        )


async def init_db() -> None:
    """Initialize the database and create tables if they do not exist."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_migrate_sqlite_columns)
        await conn.run_sync(_magyar_orszagnevek)
        await conn.run_sync(_magyar_regionevek)
        await conn.run_sync(_penznemek_1921)
        await conn.run_sync(_usa_iranyzatok)
        await conn.run_sync(_usa_uj_allamok)


def _usa_uj_allamok(sync_conn) -> None:
    """Alaszka, Hawaii és Puerto Rico tagállam: 6 új szenátusi és 3 új képviselőházi hely egy futó játékban.
    A meglévő helyekhez nem nyúl, és másodszorra nem csinál semmit."""
    from simulation.usa_valasztas import HAZ, UJ_ALLAMOK
    usa = sync_conn.execute(text("SELECT id FROM countries WHERE tag = 'USA'")).scalar()
    if usa is None:
        return
    van = {r[0] for r in sync_conn.execute(text("SELECT DISTINCT allam FROM usa_szenatorok"))}
    if van:  # üres táblát a szenatus_alapallapot tölt fel
        for allam, (part, osztalyok) in UJ_ALLAMOK.items():
            if allam not in van:
                for o in osztalyok:
                    sync_conn.execute(text("INSERT INTO usa_szenatorok (allam, osztaly, part) VALUES (:a, :o, :p)"),
                                      {"a": allam, "o": o, "p": part})
    if sync_conn.execute(text("UPDATE electoral_systems SET seats_total = :uj WHERE country_id = :c AND seats_total = 435"),
                         {"uj": HAZ, "c": usa}).rowcount:
        ossz = sync_conn.execute(text("SELECT SUM(seats) FROM political_parties WHERE country_id = :c"), {"c": usa}).scalar()
        if ossz == 435:
            for part, n in (("REP", 2), ("DEM", 1)):
                sync_conn.execute(text("UPDATE political_parties SET seats = seats + :n WHERE country_id = :c AND short = :p"),
                                  {"n": n, "c": usa, "p": part})


def _usa_iranyzatok(sync_conn) -> None:
    """Régi adatbázis javítása: ebben a korban a demokraták a konzervatívok, a republikánusok a liberálisok."""
    for short, regi, uj in (("REP", "konz", "lib"), ("DEM", "lib", "konz")):
        sync_conn.execute(text(
            "UPDATE political_parties SET ideology = :uj WHERE short = :short AND ideology = :regi "
            "AND country_id IN (SELECT id FROM countries WHERE tag = 'USA')"), {"uj": uj, "short": short, "regi": regi})


def _penznemek_1921(sync_conn) -> None:
    """Az alapértelmezett dollárt az ország 1921-es pénznemére cseréli (gyarmat, báb: az uráé).
    Amit a GM már átírt (nem 'Dollar' / '$'), azt nem bántja."""
    from data.penznemek_1921 import PENZNEM
    try:
        sorok = sync_conn.execute(text(
            "SELECT c.id, c.tag, c.currency_name, c.currency_symbol, u.tag FROM countries c "
            "LEFT JOIN countries u ON u.id = c.overlord_id")).fetchall()
    except Exception:
        return
    for cid, tag, nev, jel, ur in sorok:
        if (nev or "Dollar") != "Dollar" or (jel or "$") != "$":
            continue
        uj = PENZNEM.get(tag) or PENZNEM.get(ur or "")
        if uj:
            sync_conn.execute(text("UPDATE countries SET currency_name = :n, currency_symbol = :s WHERE id = :i"),
                              {"n": uj[0], "s": uj[1], "i": cid})


def _magyar_regionevek(sync_conn) -> None:
    """A régiónevek magyarítása (data/regio_nevek_hu.py). Csak a névtárban szereplő neveket írja át."""
    from data.regio_nevek_hu import magyar_nev
    try:
        sorok = sync_conn.execute(text(
            "SELECT s.id, s.name, COALESCE(c.tag, '') FROM states s LEFT JOIN countries c ON c.id = s.country_id")).fetchall()
    except Exception:
        return
    for sid, nev, tag in sorok:
        uj = magyar_nev(nev, tag)
        if uj != nev:
            sync_conn.execute(text("UPDATE states SET name = :n WHERE id = :i"), {"n": uj, "i": sid})


def _magyar_orszagnevek(sync_conn) -> None:
    """Az import angol vagy tag-alapnevét magyarra cseréli. Egyedi (átnevezett) nevet nem bánt."""
    from data.orszag_nevek_hu import HU
    from data.hoi4_importer import COUNTRY_NAME_MAP
    try:
        sorok = sync_conn.execute(text("SELECT id, tag, name FROM countries")).fetchall()
    except Exception:
        return
    for cid, tag, nev in sorok:
        uj = HU.get(tag)
        if uj and nev != uj and (not nev or nev == tag or nev == COUNTRY_NAME_MAP.get(tag)):
            sync_conn.execute(text("UPDATE countries SET name = :n WHERE id = :i"), {"n": uj, "i": cid})


@asynccontextmanager
async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """Provide a transactional scope around a series of operations."""
    async with SessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
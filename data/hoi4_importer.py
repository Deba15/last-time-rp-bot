import csv
import os

from data.regio_nevek_hu import magyar_nev
from data.orszag_nevek_hu import HU as ORSZAG_HU
from typing import Dict, Any, Tuple
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from database.models import Country, State, Province, Sector
from simulation.constants import (
    STATE_CATEGORY_BASE_POPULATION,
    STATE_CATEGORY_DEVELOPMENT,
    SECTOR_DEFINITIONS,
)

COUNTRY_NAME_MAP = {
    "HUN": "Hungary", "USA": "United States", "SOV": "Soviet Union", "GER": "Germany",
    "FRA": "France", "ENG": "United Kingdom", "JAP": "Japan", "ITA": "Italy",
    "CHI": "China", "PRC": "People's Republic of China", "POL": "Poland", "ROM": "Romania",
    "YUG": "Yugoslavia", "GRE": "Greece", "TUR": "Turkey", "SPA": "Spain",
    "SPR": "Republican Spain", "POR": "Portugal", "SWE": "Sweden", "NOR": "Norway",
    "DEN": "Denmark", "FIN": "Finland", "BEL": "Belgium", "HOL": "Netherlands",
    "LUX": "Luxembourg", "SWI": "Switzerland", "AUS": "Austria", "CZE": "Czechoslovakia",
    "CAN": "Canada", "AST": "Australia", "NZL": "New Zealand", "SAF": "South Africa",
    "RAJ": "British Raj", "BRA": "Brazil", "ARG": "Argentina", "CHL": "Chile",
    "PER": "Persia", "PRU": "Peru", "COL": "Colombia", "VEN": "Venezuela", "MEX": "Mexico",
    "CUB": "Cuba", "PHI": "Philippines", "SIA": "Siam", "MAN": "Manchukuo",
    "MEN": "Mengkukuo", "IRQ": "Iraq", "AFG": "Afghanistan",
    "SAU": "Saudi Arabia", "ETH": "Ethiopia", "IRE": "Ireland", "BUL": "Bulgaria",
}


def _hoi4_names() -> Dict[str, str]:
    """A HOI4 angol országnevei (data/map/names.json) a listában nem szereplő tagekhez."""
    import json
    import os
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "map", "names.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _clamp(val: float, low: float, high: float) -> float:
    return max(low, min(high, val))


class HOI4Importer:
    """Idempotent importer for HOI4 province, state, and initial economic data."""

    def __init__(self, csv_path: str):
        self.csv_path = csv_path

    async def import_all(self, session: AsyncSession) -> Dict[str, int]:
        """Full idempotent import + initial economy & sector generation pipeline."""
        rows = self._parse_csv()
        countries = await self._upsert_countries(rows, session)
        state_count, province_count = await self._upsert_states_and_provinces(rows, countries, session)
        sector_count = await self._initialize_country_economies(countries, session)

        return {
            "countries": len(countries),
            "states": state_count,
            "provinces": province_count,
            "sectors": sector_count,
        }

    def _parse_csv(self) -> list[Dict[str, Any]]:
        """Parse the CSV file handling BOM, semicolon separator and European decimals."""
        rows = []
        if not os.path.exists(self.csv_path):
            return rows

        with open(self.csv_path, mode="r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f, delimiter=";", quotechar='"')
            for row in reader:
                if not row or "province_id" not in row or not row["province_id"].strip():
                    continue
                rows.append(row)
        return rows

    def _parse_decimal(self, value: str) -> float:
        """Convert European decimal (comma -> dot)."""
        if not value:
            return 0.0
        try:
            return float(value.replace(",", "."))
        except ValueError:
            return 0.0

    async def _upsert_countries(self, rows: list[Dict[str, Any]], session: AsyncSession) -> Dict[str, Country]:
        """Load existing Country rows or create missing ones for each unique owner tag."""
        unique_tags = sorted({row.get("owner", "").strip() for row in rows if row.get("owner", "").strip()})

        existing_rows = (await session.scalars(select(Country))).all()
        countries: Dict[str, Country] = {c.tag: c for c in existing_rows}
        hoi4_names = _hoi4_names()

        for tag in unique_tags:
            mapped_name = ORSZAG_HU.get(tag) or hoi4_names.get(tag) or COUNTRY_NAME_MAP.get(tag) or tag
            if tag in countries:
                # csak a gépi alapnevet cseréljük (tag vagy angol), a GM/játékos által adott nevet nem
                if countries[tag].name in (tag, COUNTRY_NAME_MAP.get(tag)) and mapped_name != countries[tag].name:
                    countries[tag].name = mapped_name
            else:
                country = Country(tag=tag, name=mapped_name)
                session.add(country)
                countries[tag] = country

        await session.flush()
        return countries

    async def _upsert_states_and_provinces(
        self, rows: list[Dict[str, Any]], countries: Dict[str, Country], session: AsyncSession
    ) -> Tuple[int, int]:
        """Group rows by state_id and upsert States and Provinces without duplicate inserts."""
        existing_states = {s.hoi4_state_id: s for s in (await session.scalars(select(State))).all()}
        states_by_id: Dict[int, State] = dict(existing_states)

        for row in rows:
            state_id_str = row.get("state_id", "").strip()
            if not state_id_str:
                continue
            try:
                state_id = int(state_id_str)
            except ValueError:
                continue

            owner_tag = row.get("owner", "").strip()
            country = countries.get(owner_tag)
            country_id = country.id if country else None
            state_cat = row.get("state_cat", "").strip()
            base_pop = STATE_CATEGORY_BASE_POPULATION.get(state_cat, 1_000_000)
            dev_level = STATE_CATEGORY_DEVELOPMENT.get(state_cat, 5.0)

            if state_id not in states_by_id:
                state = State(
                    hoi4_state_id=state_id,
                    name=magyar_nev(row.get("state_name", ""), country.tag if country else ""),
                    state_key=row.get("state_key", "").strip(),
                    category=state_cat,
                    country_id=country_id,
                    base_population=base_pop,
                    current_population=base_pop,
                    development_level=dev_level,
                )
                session.add(state)
                states_by_id[state_id] = state
            else:
                st = states_by_id[state_id]
                if st.country_id is None and country_id is not None:
                    st.country_id = country_id
                if (st.base_population or 0) <= 0:
                    st.base_population = base_pop
                if (st.current_population or 0) <= 0:
                    st.current_population = base_pop

        await session.flush()

        existing_provs = {p.hoi4_province_id: p for p in (await session.scalars(select(Province))).all()}
        processed_provs = set()

        for row in rows:
            state_id_str = row.get("state_id", "").strip()
            if not state_id_str:
                continue
            try:
                state_id = int(state_id_str)
                prov_id = int(row.get("province_id", 0))
            except ValueError:
                continue

            state = states_by_id.get(state_id)
            if not state or prov_id in processed_provs:
                continue
            processed_provs.add(prov_id)

            continent_str = row.get("continent", "").strip()
            try:
                continent = int(continent_str) if continent_str else 0
            except ValueError:
                continent = 0

            if prov_id not in existing_provs:
                province = Province(
                    hoi4_province_id=prov_id,
                    type=row.get("type", "").strip(),
                    coastal=(row.get("coastal", "").lower() == "true"),
                    terrain=row.get("terrain", "").strip(),
                    continent=continent,
                    state_id=state.id,
                    aluminium=self._parse_decimal(row.get("aluminium_prov", "0")),
                    chromium=self._parse_decimal(row.get("chromium_prov", "0")),
                    oil=self._parse_decimal(row.get("oil_prov", "0")),
                    rubber=self._parse_decimal(row.get("rubber_prov", "0")),
                    steel=self._parse_decimal(row.get("steel_prov", "0")),
                    tungsten=self._parse_decimal(row.get("tungsten_prov", "0")),
                    coal=self._parse_decimal(row.get("coal_prov", "0")),
                )
                session.add(province)
                existing_provs[prov_id] = province
            else:
                prov = existing_provs[prov_id]
                if prov.state_id is None:
                    prov.state_id = state.id

        await session.flush()
        return len(states_by_id), len(existing_provs)

    async def _initialize_country_economies(
        self, countries: Dict[str, Country], session: AsyncSession
    ) -> int:
        """Populate total_population, starting GDP, treasury, and 8 Sector rows if uninitialized."""
        all_states = (await session.scalars(select(State))).all()
        states_by_country: Dict[int, list[State]] = {}
        for st in all_states:
            if st.country_id is not None:
                states_by_country.setdefault(st.country_id, []).append(st)

        existing_sectors = (await session.scalars(select(Sector))).all()
        sectors_by_country: Dict[int, set[str]] = {}
        for sec in existing_sectors:
            sectors_by_country.setdefault(sec.country_id, set()).add(sec.name)

        created_sectors = 0

        for country in countries.values():
            c_states = states_by_country.get(country.id, [])
            pop_sum = sum(int(st.current_population or st.base_population or 0) for st in c_states)
            if pop_sum <= 0:
                pop_sum = 500_000

            if (country.total_population or 0) <= 0:
                country.total_population = pop_sum

            if c_states and pop_sum > 0:
                weighted_dev = sum(
                    float(st.development_level or 3.0) * int(st.current_population or st.base_population or 0)
                    for st in c_states
                ) / pop_sum
            else:
                weighted_dev = 3.0

            if (country.infrastructure_level or 3.0) == 3.0:
                country.infrastructure_level = round(_clamp(weighted_dev * 0.75, 1.5, 8.5), 2)
            if (country.urbanization_rate or 0.3) == 0.3:
                country.urbanization_rate = round(_clamp(weighted_dev / 11.0, 0.15, 0.85), 3)

            if (country.gdp or 0.0) <= 0.0:
                working_pop = country.total_population * 0.65
                per_worker_gdp = 1_200.0 + (weighted_dev * 450.0)
                country.gdp = round(max(1_000_000.0, working_pop * per_worker_gdp), 2)

            if (country.treasury or 0.0) <= 0.0:
                country.treasury = round(country.gdp * 0.15, 2)

            # Blend developing vs. developed sector shares based on average state development
            dev_factor = _clamp((weighted_dev - 2.0) / 6.0, 0.0, 1.0)
            existing_names = sectors_by_country.get(country.id, set())

            for sec_key, sec_def in SECTOR_DEFINITIONS.items():
                if sec_key in existing_names:
                    continue
                w_dev = sec_def["gdp_weight_developing"]
                w_adv = sec_def["gdp_weight_developed"]
                weight = (w_dev * (1.0 - dev_factor)) + (w_adv * dev_factor)
                sec_output = round(country.gdp * weight, 2)

                session.add(
                    Sector(
                        country_id=country.id,
                        name=sec_key,
                        output=sec_output,
                        employment=round(weight, 4),
                        growth_rate=0.02,
                        efficiency=round(_clamp(0.45 + (weighted_dev * 0.05), 0.35, 0.95), 2),
                        tax_contribution=round(sec_output * (country.tax_rate or 0.25) * 0.7, 2),
                    )
                )
                created_sectors += 1

        await session.flush()
        return created_sectors

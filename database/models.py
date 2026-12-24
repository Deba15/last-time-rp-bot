import datetime
from typing import Optional, List, Any
from sqlalchemy import (String, Float, Integer, Boolean, ForeignKey, DateTime, JSON, Text, BigInteger,
                        Column, UniqueConstraint)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

class Base(DeclarativeBase):
    pass

class GameState(Base):
    """Stores general game state information."""
    __tablename__ = "game_states"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    current_round: Mapped[int] = mapped_column(Integer, default=0)
    round_duration_days: Mapped[float] = mapped_column(Float, default=1.0)
    game_years_per_round: Mapped[float] = mapped_column(Float, default=0.5)
    era_name: Mapped[str] = mapped_column(String, default='Modern')
    start_year: Mapped[int] = mapped_column(Integer, default=2024)
    last_round_close: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime, nullable=True)
    config: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True)

    def __repr__(self) -> str:
        return f"<GameState(id={self.id}, current_round={self.current_round}, era_name='{self.era_name}')>"


class Country(Base):
    """Represents a playable or non-playable country."""
    __tablename__ = "countries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tag: Mapped[str] = mapped_column(String, unique=True, index=True)
    name: Mapped[str] = mapped_column(String)
    discord_user_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    status: Mapped[str] = mapped_column(String, default="active", index=True)  # active / resistance / dissolved
    occupier_country_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    exiled_in_country_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    resistance_strength: Mapped[float] = mapped_column(Float, default=0.0)
    # alárendeltség: gyarmat ('colony') vagy báb ('puppet'); overlord_id a hűbérúr
    overlord_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True, index=True)
    subject_type: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    autonomy: Mapped[float] = mapped_column(Float, default=0.0)  # 0–100, 100-nál kiválhat
    tribute_rate: Mapped[float] = mapped_column(Float, default=0.0)  # a bevétel ennyi része megy az úrnak
    # országpanel (térkép): csak megjelenítés, kulcsok a utils/country_profile.py-ban
    official_name: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    leader_name: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    leader_title: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    leader_image: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    state_form: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    ideology: Mapped[Optional[str]] = mapped_column(String, nullable=True)  # üres: government_type szerint
    state_religion: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    # kínai hadúri szövetségi tömb és szerep (simulation/kina_klikkek.py); NULL = 1921-es alap
    klikk_tomb: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    klikk_szerep: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tag: Mapped[str] = mapped_column(String, unique=True, index=True)
    name: Mapped[str] = mapped_column(String)
    discord_user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    government_type: Mapped[str] = mapped_column(String, default='democracy')
    economic_system: Mapped[str] = mapped_column(String, default='hybrid')
    tax_rate: Mapped[float] = mapped_column(Float, default=0.25)
    gdp: Mapped[float] = mapped_column(Float, default=0.0)
    gdp_growth_rate: Mapped[float] = mapped_column(Float, default=0.0)
    national_debt: Mapped[float] = mapped_column(Float, default=0.0)
    treasury: Mapped[float] = mapped_column(Float, default=0.0)
    stability: Mapped[float] = mapped_column(Float, default=0.5)
    corruption: Mapped[float] = mapped_column(Float, default=0.3)
    total_population: Mapped[int] = mapped_column(Integer, default=0)
    literacy_rate: Mapped[float] = mapped_column(Float, default=0.5)
    urbanization_rate: Mapped[float] = mapped_column(Float, default=0.3)
    infrastructure_level: Mapped[float] = mapped_column(Float, default=3.0)
    technology_level: Mapped[float] = mapped_column(Float, default=3.0)
    currency_name: Mapped[str] = mapped_column(String, default='Dollar')
    currency_symbol: Mapped[str] = mapped_column(String, default='$')
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    intel_level: Mapped[int] = mapped_column(Integer, default=1)
    counter_intel_level: Mapped[int] = mapped_column(Integer, default=1)
    construction_used_this_round: Mapped[float] = mapped_column(Float, default=0.0)
    spy_cooldowns: Mapped[Optional[Any]] = mapped_column(JSON, default=dict, nullable=True)
    military_budget_ratio: Mapped[float] = mapped_column(Float, default=0.03)
    civil_budget_ratio: Mapped[float] = mapped_column(Float, default=0.03)
    research_budget_ratio: Mapped[float] = mapped_column(Float, default=0.02)
    infrastructure_budget_ratio: Mapped[float] = mapped_column(Float, default=0.02)
    education_budget_ratio: Mapped[float] = mapped_column(Float, default=0.03)
    healthcare_budget_ratio: Mapped[float] = mapped_column(Float, default=0.03)

    states: Mapped[List["State"]] = relationship("State", back_populates="country")
    sectors: Mapped[List["Sector"]] = relationship("Sector", back_populates="country")
    budgets: Mapped[List["Budget"]] = relationship("Budget", back_populates="country")
    modifiers: Mapped[List["Modifier"]] = relationship("Modifier", back_populates="country")
    round_logs: Mapped[List["RoundLog"]] = relationship("RoundLog", back_populates="country")
    internal_affairs: Mapped[List["InternalAffair"]] = relationship("InternalAffair", back_populates="country")

    def __repr__(self) -> str:
        return f"<Country(id={self.id}, tag='{self.tag}', name='{self.name}')>"


class State(Base):
    """Represents a geographic region made of provinces."""
    __tablename__ = "states"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hoi4_state_id: Mapped[int] = mapped_column(Integer, index=True)
    name: Mapped[str] = mapped_column(String)
    state_key: Mapped[str] = mapped_column(String)
    country_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("countries.id"), nullable=True, index=True)
    category: Mapped[str] = mapped_column(String)
    base_population: Mapped[int] = mapped_column(Integer, default=0)
    current_population: Mapped[int] = mapped_column(Integer, default=0)
    urbanization: Mapped[float] = mapped_column(Float, default=0.0)
    infrastructure: Mapped[float] = mapped_column(Float, default=1.0)
    development_level: Mapped[float] = mapped_column(Float, default=1.0)

    country: Mapped[Optional["Country"]] = relationship("Country", back_populates="states")
    provinces: Mapped[List["Province"]] = relationship("Province", back_populates="state")
    demographic_groups: Mapped[List["DemographicGroup"]] = relationship("DemographicGroup", back_populates="state")

    def __repr__(self) -> str:
        return f"<State(id={self.id}, name='{self.name}', country_id={self.country_id})>"


class NszUgy(Base):
    """Egy ügy a Népszövetség előtt (simulation/nepszovetseg.py)."""
    __tablename__ = "nepszovetseg_ugyek"

    id = Column(Integer, primary_key=True)
    tipus = Column(String, nullable=False)              # TIPUSOK kulcsa
    testulet = Column(String, nullable=False)           # tanacs / kozgyules
    eloterjeszto_id = Column(Integer, nullable=True)
    cel_id = Column(Integer, nullable=True, index=True)
    state_id = Column(Integer, nullable=True)
    war_id = Column(Integer, nullable=True)             # háborús ügy: teljesült, ha a háború véget ért
    megszallas_id = Column(Integer, nullable=True)      # teljesült, ha a megszálló kivonult
    ertek = Column(Float, nullable=True)                # összeg / fokozat / leváltott tanácstag / népszavazás %-a
    cim = Column(String, nullable=False)
    indoklas = Column(Text, default="")
    statusz = Column(String, default="szavazas", index=True)
    kor = Column(Integer, default=0)
    nyitva = Column(DateTime, default=datetime.datetime.utcnow)
    hatarido_kor = Column(Integer, nullable=True)
    kizartak = Column(JSON, default=list)               # az érintett felek nem szavaznak
    szavazatok = Column(JSON, default=dict)             # {country_id: "i" / "n" / "t"}
    csatorna_id = Column(BigInteger, nullable=True)
    uzenet_id = Column(BigInteger, nullable=True)
    ertesites = Column(Text, nullable=True)             # körzáráskor keletkezett hír, a bot kiküldi és törli


class NszSzankcio(Base):
    __tablename__ = "nepszovetseg_szankciok"

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, index=True, nullable=False)
    szint = Column(Integer, default=1)                  # 1 elítélés, 2 embargó, 3 blokád
    kezdet_kor = Column(Integer, default=0)
    vege_kor = Column(Integer, nullable=True)           # NULL: él
    ugy_id = Column(Integer, nullable=True)             # ha ez az ügy teljesül, a szankció megszűnik


class NszKolcson(Base):
    __tablename__ = "nepszovetseg_kolcsonok"

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, index=True, nullable=False)
    osszeg = Column(Float, default=0.0)
    hatralek = Column(Float, default=0.0)
    kezdet_kor = Column(Integer, default=0)


class BekesMegszallas(Base):
    """Háború nélküli megszállás: a régió a tulajdonosé marad, a hasznát részben a megszálló kapja."""
    __tablename__ = "bekes_megszallasok"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    state_id: Mapped[int] = mapped_column(Integer, ForeignKey("states.id"), index=True)
    owner_id: Mapped[int] = mapped_column(Integer, ForeignKey("countries.id"), index=True)
    occupier_id: Mapped[int] = mapped_column(Integer, ForeignKey("countries.id"), index=True)
    kezdet_kor: Mapped[int] = mapped_column(Integer, default=0)
    vege_kor: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)     # NULL: még tart
    ado_arany: Mapped[float] = mapped_column(Float, default=0.5)
    nyersanyag_arany: Mapped[float] = mapped_column(Float, default=1.0)
    ellenallas: Mapped[float] = mapped_column(Float, default=0.0)
    koltseg: Mapped[Optional[float]] = mapped_column(Float, nullable=True)      # évente; NULL: automatikus


class Province(Base):
    """Represents a HOI4 map province."""
    __tablename__ = "provinces"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    hoi4_province_id: Mapped[int] = mapped_column(Integer, index=True)
    state_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("states.id"), nullable=True, index=True)
    terrain: Mapped[str] = mapped_column(String)
    type: Mapped[str] = mapped_column(String)
    coastal: Mapped[bool] = mapped_column(Boolean, default=False)
    continent: Mapped[int] = mapped_column(Integer, default=0)
    aluminium: Mapped[float] = mapped_column(Float, default=0.0)
    chromium: Mapped[float] = mapped_column(Float, default=0.0)
    oil: Mapped[float] = mapped_column(Float, default=0.0)
    rubber: Mapped[float] = mapped_column(Float, default=0.0)
    steel: Mapped[float] = mapped_column(Float, default=0.0)
    tungsten: Mapped[float] = mapped_column(Float, default=0.0)
    coal: Mapped[float] = mapped_column(Float, default=0.0)  # csak térképes megjelenítés, nem kereskedhető

    state: Mapped[Optional["State"]] = relationship("State", back_populates="provinces")

    def __repr__(self) -> str:
        return f"<Province(id={self.id}, hoi4_province_id={self.hoi4_province_id})>"


class Sector(Base):
    """Represents an economic sector of a country."""
    __tablename__ = "sectors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    country_id: Mapped[int] = mapped_column(Integer, ForeignKey("countries.id"), index=True)
    name: Mapped[str] = mapped_column(String)
    output: Mapped[float] = mapped_column(Float, default=0.0)
    employment: Mapped[float] = mapped_column(Float, default=0.0)
    growth_rate: Mapped[float] = mapped_column(Float, default=0.02)
    efficiency: Mapped[float] = mapped_column(Float, default=0.5)
    tax_contribution: Mapped[float] = mapped_column(Float, default=0.0)

    country: Mapped["Country"] = relationship("Country", back_populates="sectors")

    def __repr__(self) -> str:
        return f"<Sector(id={self.id}, name='{self.name}', country_id={self.country_id})>"


class Budget(Base):
    """Represents a budget iteration for a country per round."""
    __tablename__ = "budgets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    country_id: Mapped[int] = mapped_column(Integer, ForeignKey("countries.id"), index=True)
    round_number: Mapped[int] = mapped_column(Integer)
    tax_revenue: Mapped[float] = mapped_column(Float, default=0.0)
    sector_income: Mapped[float] = mapped_column(Float, default=0.0)
    trade_income: Mapped[float] = mapped_column(Float, default=0.0)
    military_spending: Mapped[float] = mapped_column(Float, default=0.0)
    civil_spending: Mapped[float] = mapped_column(Float, default=0.0)
    research_spending: Mapped[float] = mapped_column(Float, default=0.0)
    infrastructure_spending: Mapped[float] = mapped_column(Float, default=0.0)
    education_spending: Mapped[float] = mapped_column(Float, default=0.0)
    healthcare_spending: Mapped[float] = mapped_column(Float, default=0.0)
    debt_interest: Mapped[float] = mapped_column(Float, default=0.0)
    total_income: Mapped[float] = mapped_column(Float, default=0.0)
    total_expenses: Mapped[float] = mapped_column(Float, default=0.0)
    balance: Mapped[float] = mapped_column(Float, default=0.0)

    country: Mapped["Country"] = relationship("Country", back_populates="budgets")

    def __repr__(self) -> str:
        return f"<Budget(id={self.id}, round_number={self.round_number}, country_id={self.country_id})>"


class Modifier(Base):
    """Temporary or permanent buffs/debuffs for a country."""
    __tablename__ = "modifiers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    country_id: Mapped[int] = mapped_column(Integer, ForeignKey("countries.id"), index=True)
    name: Mapped[str] = mapped_column(String)
    modifier_type: Mapped[str] = mapped_column(String)
    value: Mapped[float] = mapped_column(Float)
    target_sector: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    applied_round: Mapped[int] = mapped_column(Integer)
    expires_round: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    country: Mapped["Country"] = relationship("Country", back_populates="modifiers")

    def __repr__(self) -> str:
        return f"<Modifier(id={self.id}, name='{self.name}', type='{self.modifier_type}')>"


class DemographicGroup(Base):
    """Demographics tracking for a specific state."""
    __tablename__ = "demographic_groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    state_id: Mapped[int] = mapped_column(Integer, ForeignKey("states.id"), index=True)
    ethnicity: Mapped[str] = mapped_column(String, default='default')
    religion: Mapped[str] = mapped_column(String, default='default')
    language: Mapped[str] = mapped_column(String, default='default')
    age_0_14: Mapped[int] = mapped_column(Integer, default=0)
    age_15_24: Mapped[int] = mapped_column(Integer, default=0)
    age_25_54: Mapped[int] = mapped_column(Integer, default=0)
    age_55_64: Mapped[int] = mapped_column(Integer, default=0)
    age_65_plus: Mapped[int] = mapped_column(Integer, default=0)
    birth_rate: Mapped[float] = mapped_column(Float, default=0.015)
    death_rate: Mapped[float] = mapped_column(Float, default=0.008)
    migration_rate: Mapped[float] = mapped_column(Float, default=0.0)

    state: Mapped["State"] = relationship("State", back_populates="demographic_groups")

    def __repr__(self) -> str:
        return f"<DemographicGroup(id={self.id}, ethnicity='{self.ethnicity}', state_id={self.state_id})>"


class RoundLog(Base):
    """Log entries for events happening in each round."""
    __tablename__ = "round_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    round_number: Mapped[int] = mapped_column(Integer)
    country_id: Mapped[Optional[int]] = mapped_column(Integer, ForeignKey("countries.id"), nullable=True, index=True)
    event_type: Mapped[str] = mapped_column(String)
    description: Mapped[str] = mapped_column(Text)
    data: Mapped[Optional[Any]] = mapped_column(JSON, nullable=True)
    timestamp: Mapped[datetime.datetime] = mapped_column(DateTime, default=datetime.datetime.utcnow)

    country: Mapped[Optional["Country"]] = relationship("Country", back_populates="round_logs")

    def __repr__(self) -> str:
        return f"<RoundLog(id={self.id}, round_number={self.round_number}, event_type='{self.event_type}')>"


class InternalAffair(Base):
    """Represents a player-submitted internal affair for GM review."""
    __tablename__ = "internal_affairs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    country_id: Mapped[int] = mapped_column(Integer, ForeignKey("countries.id"), index=True)
    round_number: Mapped[int] = mapped_column(Integer, default=0)
    title: Mapped[str] = mapped_column(String)
    description: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String, default='pending')  # pending/approved/rejected/partial
    gm_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    thread_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    channel_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    message_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)
    is_secret: Mapped[bool] = mapped_column(Boolean, default=False)
    submitted_at: Mapped[datetime.datetime] = mapped_column(DateTime, default=datetime.datetime.utcnow)
    reviewed_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime, nullable=True)

    country: Mapped["Country"] = relationship("Country", back_populates="internal_affairs")

    def __repr__(self) -> str:
        return f"<InternalAffair(id={self.id}, country_id={self.country_id}, status='{self.status}')>"


class Treaty(Base):
    """Represents a bilateral treaty between two countries."""
    __tablename__ = "treaties"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    country_a_id: Mapped[int] = mapped_column(Integer, ForeignKey("countries.id"), index=True)
    country_b_id: Mapped[int] = mapped_column(Integer, ForeignKey("countries.id"), index=True)
    treaty_type: Mapped[str] = mapped_column(String)  # 'trade', 'non_aggression', 'alliance'
    created_round: Mapped[int] = mapped_column(Integer, default=0)
    expires_round: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)

    country_a: Mapped["Country"] = relationship("Country", foreign_keys=[country_a_id])
    country_b: Mapped["Country"] = relationship("Country", foreign_keys=[country_b_id])

    def __repr__(self) -> str:
        return f"<Treaty(id={self.id}, type='{self.treaty_type}', a={self.country_a_id}, b={self.country_b_id})>"


# ---------------------------------------------------------------- kutatás (cogs/research.py)

class ResearchProfile(Base):
    """Kutatási fókusz + ágszintek (1–8, a kutatott technológiák arányából; régi kód ezt olvassa)."""
    __tablename__ = "research_profiles"

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), unique=True, index=True, nullable=False)
    infantry_weapons = Column(Integer, default=1)
    armor_mechanization = Column(Integer, default=1)
    aviation_radar = Column(Integer, default=1)
    naval_engineering = Column(Integer, default=1)
    industry_logistics = Column(Integer, default=1)
    rocketry_nuclear = Column(Integer, default=1)
    electronics_intel = Column(Integer, default=1)
    economy_medicine = Column(Integer, default=1)
    research_focus = Column(String, default="balanced")


class ResearchProject(Base):
    """Régi, ágszintes projekt-tábla. Már nem használjuk, csak a régi mentések miatt marad."""
    __tablename__ = "research_projects"
    __table_args__ = (UniqueConstraint("country_id", "branch", name="uq_country_research_branch"),)

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    branch = Column(String, index=True, nullable=False)
    target_level = Column(Integer, nullable=False)
    progress_rp = Column(Float, default=0.0)
    required_rp = Column(Float, nullable=False)
    is_licensed = Column(Boolean, default=False)
    is_active = Column(Boolean, default=True)


class ResearchedTech(Base):
    __tablename__ = "researched_techs"
    __table_args__ = (UniqueConstraint("country_id", "tech_key", name="uq_country_tech"),)

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    tech_key = Column(String, nullable=False)
    researched_round = Column(Integer, default=0)


class TechProject(Base):
    __tablename__ = "tech_projects"
    __table_args__ = (UniqueConstraint("country_id", "tech_key", name="uq_country_tech_project"),)

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    tech_key = Column(String, nullable=False)
    progress_rp = Column(Float, default=0.0)
    required_rp = Column(Float, nullable=False)
    is_licensed = Column(Boolean, default=False)


# ---------------------------------------------------------------- választások (cogs/elections.py)

class ElectoralSystem(Base):
    """Egy ország választási rendszere. has_elections=False: nincs versengő választás."""
    __tablename__ = "electoral_systems"

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), unique=True, index=True, nullable=False)
    regime = Column(String, default="")
    has_elections = Column(Boolean, default=False)
    system = Column(String, default="arányos")       # arányos / többségi
    seats_total = Column(Integer, default=100)
    cycle_years = Column(Integer, default=4)
    next_election_year = Column(Integer, nullable=True)
    last_election_year = Column(Integer, nullable=True)
    suffrage = Column(String, default="")
    rigging = Column(Float, default=0.0)              # a kormánypárt előnye (százalékpont) irányított választáson
    early_kind = Column(String, nullable=True)        # "előrehozott", ha a következő választást kiírták


class PoliticalParty(Base):
    __tablename__ = "political_parties"

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    short = Column(String, default="")
    name = Column(String, nullable=False)
    ideology = Column(String, default="lib")
    support = Column(Float, default=0.0)              # támogatottság, %
    seats = Column(Integer, default=0)
    in_government = Column(Boolean, default=False)
    is_banned = Column(Boolean, default=False)
    founded_round = Column(Integer, default=0)
    founder_discord_id = Column(String, nullable=True)
    last_campaign_round = Column(Integer, default=-1)


class Election(Base):
    __tablename__ = "elections"

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    round_number = Column(Integer, default=0)
    year = Column(Integer, default=0)
    kind = Column(String, default="rendes")          # rendes / előrehozott
    status = Column(String, default="jóváhagyásra vár")  # jóváhagyásra vár / kihirdetve
    turnout = Column(Float, default=0.0)
    results_json = Column(String, default="[]")       # [{party_id, short, name, ideology, share, seats}]
    government_json = Column(String, default="[]")    # a kormányt alkotó pártok id-i
    approved_by = Column(String, nullable=True)

class KonyveloAllapot(Base):
    """Miről szólt már a könyvelő (cogs/konyvelo.py) az ország játékosának; csoportonként egy sor."""
    __tablename__ = "konyvelo_allapot"
    __table_args__ = (UniqueConstraint("country_id", "csoport", name="uq_konyvelo_csoport"),)

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    user_id = Column(BigInteger, nullable=False)  # játékoscsere után tiszta lappal indul
    csoport = Column(String, nullable=False)
    kulcs = Column(String, default="", nullable=False)
    suly = Column(Integer, default=0, nullable=False)
    kor = Column(Integer, default=0, nullable=False)  # az utolsó üzenet köre
    mikor = Column(DateTime, nullable=False)


class OrszagArculat(Base):
    """Az ország vezetője és képei. Ha nincs sor, az 1921-es alapadat (data/arculat_1921.py) érvényes;
    a portre/zaszlo a data/kepek alatti relatív út (játékos vagy GM által feltöltött kép)."""
    __tablename__ = "orszag_arculat"

    country_id = Column(Integer, ForeignKey("countries.id"), primary_key=True)
    vezeto_nev = Column(String, nullable=True)
    vezeto_cim = Column(String, nullable=True)
    portre = Column(String, nullable=True)
    zaszlo = Column(String, nullable=True)


class UsaValasztas(Base):
    """Az amerikai választás részletei (elnök, képviselőház, szenátus, tagállamonként); az Election sorhoz."""
    __tablename__ = "usa_valasztas"

    election_id = Column(Integer, ForeignKey("elections.id"), primary_key=True)
    adat_json = Column(Text, default="{}")


class UsaSzenator(Base):
    """A szenátus helyei: tagállamonként 2, három osztályban (kétévente egy osztály választ)."""
    __tablename__ = "usa_szenatorok"
    __table_args__ = (UniqueConstraint("allam", "osztaly", name="uq_usa_szenator"),)

    id = Column(Integer, primary_key=True)
    allam = Column(String, nullable=False)
    osztaly = Column(Integer, nullable=False)
    part = Column(String, nullable=False)  # a párt rövid neve (REP, DEM, ...)


class Hadseregcsoport(Base):
    """Az ország haderejének egy része, amely egy háború frontjára küldhető (war_id), vagy otthon áll (None)."""
    __tablename__ = "hadseregcsoportok"
    __table_args__ = (UniqueConstraint("country_id", "nev", name="uq_hadseregcsoport_nev"),)

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    nev = Column(String, nullable=False)
    war_id = Column(Integer, nullable=True, index=True)
    kikuldve_kor = Column(Integer, nullable=True)  # utolsó kiküldés köre
    kikuldve_ido = Column(DateTime, nullable=True)  # utolsó kiküldés ideje (UTC), a másik frontra menetel várakozásához
    kikuldve_haboru = Column(Integer, nullable=True)  # melyik háborúba küldték ki utoljára


class HadseregcsoportEgyseg(Base):
    """Egy hadseregcsoportba beosztott alakulatok. kulcs: 'u:<egységkód>' vagy 'v:<variánskód>'."""
    __tablename__ = "hadseregcsoport_egysegek"
    __table_args__ = (UniqueConstraint("csoport_id", "kulcs", name="uq_hcs_egyseg"),)

    id = Column(Integer, primary_key=True)
    csoport_id = Column(Integer, ForeignKey("hadseregcsoportok.id"), index=True, nullable=False)
    kulcs = Column(String, nullable=False)
    darab = Column(Integer, default=0)


class UsaJelolt(Base):
    """Elnökjelölt egy választási évre. A REP és a DEM mindig indul (itt csak a jelölt neve van);
    más párt sora harmadik jelöltet jelent, ebből évenként egy lehet."""
    __tablename__ = "usa_jeloltek"
    __table_args__ = (UniqueConstraint("ev", "part", name="uq_usa_jelolt"),)

    id = Column(Integer, primary_key=True)
    ev = Column(Integer, nullable=False)
    part = Column(String, nullable=False)          # a párt rövid neve
    nev = Column(String, default="", nullable=False)
    bazis = Column(String, nullable=True)          # harmadik jelölt erős országrésze (usa_valasztas.REGIOK kulcsa)


class UsaTenyezo(Base):
    """Játékvezető által felvett befolyásoló tényező (történet, belügy) az elnökválasztáshoz."""
    __tablename__ = "usa_tenyezok"

    id = Column(Integer, primary_key=True)
    nev = Column(String, nullable=False)           # nyilvánosan látszik a weboldalon
    part = Column(String, nullable=False)          # ennek a pártnak kedvez
    terulet = Column(String, default="orszagos", nullable=False)  # orszagos / REGIOK kulcsa / állam rövidítése
    ertek = Column(Float, default=0.0, nullable=False)            # százalékpont
    ev = Column(Integer, nullable=True)            # melyik elnökválasztásig él; üres: állandó
    affair_id = Column(Integer, nullable=True)     # ha belügyhöz tartozik, az automatikus értékelés kihagyja


class HadiiparAllapot(Base):
    """Az ország hadiipara: gyártósorok elosztása (%), hadianyag-készlet és az utolsó körzárás gyártása.
    A JSON-mezők szótárak: tipus -> érték (lásd simulation/hadiipar.py)."""
    __tablename__ = "hadiipar_allapot"

    country_id = Column(Integer, ForeignKey("countries.id"), primary_key=True)
    sorok = Column(Text, default="{}")      # tipus -> százalék (0-100)
    keszlet = Column(Text, default="{}")    # tipus -> darab (float)
    utolso = Column(Text, default="{}")     # utolsó körzárás jelentése
    utolso_kor = Column(Integer, nullable=True)


class PiacAjanlat(Base):
    """Hirdetés a nyersanyagpiacon (simulation/piac.py). Elfogadáskor szállítási szerződés lesz belőle."""
    __tablename__ = "piac_ajanlatok"

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    irany = Column(String, nullable=False)             # elad / keres
    resource = Column(String, nullable=False)
    mennyiseg = Column(Integer, nullable=False)        # ennyi van még belőle körönként
    egysegar = Column(Float, nullable=False)
    futamido = Column(Integer, default=3, nullable=False)
    kor = Column(Integer, nullable=False)              # a feladás köre
    lejar_kor = Column(Integer, nullable=False)        # eddig a körig (azt is beleértve) elfogadható
    gepi = Column(Boolean, default=False, nullable=False)
    statusz = Column(String, default="nyitott", index=True, nullable=False)   # nyitott / kesz / visszavont / lejart


class NyersanyagHiany(Base):
    """Mióta nincs meg egy ország nyersanyag-szükséglete (simulation/szukseglet.py)."""
    __tablename__ = "nyersanyag_hianyok"
    __table_args__ = (UniqueConstraint("country_id", "resource", name="uq_nyersanyag_hiany"),)

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    resource = Column(String, nullable=False)
    korok = Column(Float, default=0.0, nullable=False)

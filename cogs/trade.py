from simulation.utils import nz
import logging
import math
from typing import Dict, Any, Optional, List

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import (
    Column,
    Integer,
    Float,
    String,
    Boolean,
    ForeignKey,
    UniqueConstraint,
    select,
    func,
    text,
)
from sqlalchemy.ext.asyncio import AsyncSession

from database.engine import engine, get_session
from database.models import Base, Country, State, Province, Sector, GameState, RoundLog, Treaty, PiacAjanlat
from simulation.utils import clamp
from utils.formatters import nevelo, format_currency
from utils.audit import send_audit_log
from cogs.country import country_autocomplete
from simulation import piac


# =====================================================================
# STRATÉGIAI NYERSANYAGOK ÉS PIACI PARAMÉTEREK
# =====================================================================

RESOURCE_META: Dict[str, Dict[str, Any]] = {
    "steel": {
        "name": "🔩 Acél",
        "short": "Acél",
        "base_price": 1_800_000.0,
        "dev_base_cost": 6000.0,
        "yield_per_level": 5.0,
    },
    "oil": {
        "name": "🛢️ Kőolaj",
        "short": "Olaj",
        "base_price": 2_600_000.0,
        "dev_base_cost": 8500.0,
        "yield_per_level": 4.0,
    },
    "aluminium": {
        "name": "🪙 Alumínium",
        "short": "Alumínium",
        "base_price": 2_400_000.0,
        "dev_base_cost": 8000.0,
        "yield_per_level": 4.0,
    },
    "rubber": {
        "name": "🌳 Kaucsuk / Gumi",
        "short": "Gumi",
        "base_price": 2_800_000.0,
        "dev_base_cost": 9500.0,
        "yield_per_level": 3.0,
    },
    "tungsten": {
        "name": "⚙️ Volfrám",
        "short": "Volfrám",
        "base_price": 3_400_000.0,
        "dev_base_cost": 11000.0,
        "yield_per_level": 3.0,
    },
    "chromium": {
        "name": "🛡️ Króm",
        "short": "Króm",
        "base_price": 3_400_000.0,
        "dev_base_cost": 11000.0,
        "yield_per_level": 3.0,
    },
}

RESOURCE_CHOICES = [
    app_commands.Choice(name="🔩 Acél (steel)", value="steel"),
    app_commands.Choice(name="🛢️ Kőolaj (oil)", value="oil"),
    app_commands.Choice(name="🪙 Alumínium (aluminium)", value="aluminium"),
    app_commands.Choice(name="🌳 Kaucsuk / Gumi (rubber)", value="rubber"),
    app_commands.Choice(name="⚙️ Volfrám (tungsten)", value="tungsten"),
    app_commands.Choice(name="🛡️ Króm (chromium)", value="chromium"),
]

EQUILIBRIUM_STOCK = 500.0
MIN_MARKET_BUFFER = 40.0
MAX_MARKET_QUOTA_PER_ROUND = 25.0
BUY_TARIFF_MULT = 1.10      # +10% vételi felár / importvám
SELL_FREIGHT_MULT = 0.90    # -10% eladási levonás / fuvardíj


# =====================================================================
# ADATBÁZIS MODELLEK
# =====================================================================

class ResourceDevelopment(Base):
    """Országonkénti kitermelés-fejlesztési szintek (0..10)."""
    __tablename__ = "resource_developments"

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), unique=True, index=True, nullable=False)
    steel_level = Column(Integer, default=0)
    oil_level = Column(Integer, default=0)
    aluminium_level = Column(Integer, default=0)
    rubber_level = Column(Integer, default=0)
    tungsten_level = Column(Integer, default=0)
    chromium_level = Column(Integer, default=0)


class WorldMarketStock(Base):
    """Világpiaci készletek és árfolyam-állapot nyersanyagonként."""
    __tablename__ = "world_market_stocks"

    id = Column(Integer, primary_key=True)
    resource = Column(String, unique=True, index=True, nullable=False)
    stock = Column(Float, default=EQUILIBRIUM_STOCK, nullable=False)
    last_round_volume = Column(Float, default=0.0, nullable=False)


class MarketQuotaUsage(Base):
    """Körönkénti világpiaci kereskedelmi kvóta és azonnali készletmódosítás követése."""
    __tablename__ = "market_quota_usages"
    __table_args__ = (
        UniqueConstraint("country_id", "round_number", "resource", name="uq_country_round_res_quota"),
    )

    id = Column(Integer, primary_key=True)
    country_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    round_number = Column(Integer, index=True, nullable=False)
    resource = Column(String, nullable=False)
    bought_qty = Column(Float, default=0.0, nullable=False)
    sold_qty = Column(Float, default=0.0, nullable=False)


class TradeContract(Base):
    """Kétoldalú, többkörös nyersanyag-szállítási szerződés."""
    __tablename__ = "trade_contracts"

    id = Column(Integer, primary_key=True)
    seller_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    buyer_id = Column(Integer, ForeignKey("countries.id"), index=True, nullable=False)
    resource = Column(String, nullable=False)
    quantity_per_round = Column(Float, nullable=False)
    price_per_round = Column(Float, nullable=False)
    created_round = Column(Integer, default=1)
    expires_round = Column(Integer, nullable=False)
    is_active = Column(Boolean, default=True, index=True)


# =====================================================================
# SEGÉDFÜGGVÉNYEK ÉS PIACI MATEMATIKA
# =====================================================================

def _is_gm(interaction: discord.Interaction) -> bool:
    if interaction.permissions.administrator:
        return True
    roles = getattr(interaction.user, "roles", [])
    return any(r.name.lower() in ("gm", "game master", "admin") for r in roles)


async def get_or_create_res_dev(session: AsyncSession, country_id: int) -> ResourceDevelopment:
    dev = await session.scalar(
        select(ResourceDevelopment).where(ResourceDevelopment.country_id == country_id)
    )
    if not dev:
        dev = ResourceDevelopment(country_id=country_id)
        session.add(dev)
        await session.flush()
    return dev


async def get_or_create_market_stock(session: AsyncSession, resource: str) -> WorldMarketStock:
    item = await session.scalar(
        select(WorldMarketStock).where(WorldMarketStock.resource == resource)
    )
    if not item:
        item = WorldMarketStock(resource=resource, stock=EQUILIBRIUM_STOCK, last_round_volume=0.0)
        session.add(item)
        await session.flush()
    return item


async def get_or_create_quota(
    session: AsyncSession, country_id: int, round_number: int, resource: str
) -> MarketQuotaUsage:
    q = await session.scalar(
        select(MarketQuotaUsage).where(
            MarketQuotaUsage.country_id == country_id,
            MarketQuotaUsage.round_number == round_number,
            MarketQuotaUsage.resource == resource,
        )
    )
    if not q:
        q = MarketQuotaUsage(
            country_id=country_id,
            round_number=round_number,
            resource=resource,
            bought_qty=0.0,
            sold_qty=0.0,
        )
        session.add(q)
        await session.flush()
    return q


def calculate_spot_price(resource: str, stock: float) -> float:
    """Kereslet-kínálati árfolyam-számítás biztonságos padlóval és plafonnal."""
    base = RESOURCE_META[resource]["base_price"]
    safe_stock = max(50.0, float(stock))
    mult = clamp((EQUILIBRIUM_STOCK / safe_stock) ** 0.65, 0.55, 2.75)
    return round(base * mult, 2)


# A világgazdasági ciklus hatása a becsült nyersanyagárra
CIKLUS_ARSZORZO = {"boom": 1.10, "overheated": 1.25, "depression": 0.70, "recovery": 0.95}
CIKLUS_NEV = {"boom": "fellendülés", "overheated": "túlfűtött piac", "depression": "válság", "recovery": "kilábalás"}


async def becsult_arak(session: AsyncSession) -> tuple[Dict[str, float], str]:
    """Tájékoztató egységár nyersanyagonként a szerződések árazásához (világpiac nincs, ez csak becslés)."""
    fazis = "boom"
    try:
        from simulation.crisis import get_or_create_global_economy
        fazis = getattr(await get_or_create_global_economy(session), "phase", "boom") or "boom"
    except Exception:
        pass
    sz = CIKLUS_ARSZORZO.get(fazis, 1.0)
    return {r: round(m["base_price"] * sz, -3) for r, m in RESOURCE_META.items()}, CIKLUS_NEV.get(fazis, fazis)


def get_max_market_quota(country: Optional[Country]) -> float:
    """Dinamikus körönkénti világpiaci kvóta az ország GDP-je és infrastruktúrája alapján."""
    if not country:
        return MAX_MARKET_QUOTA_PER_ROUND
    gdp = float(country.gdp or 0.0)
    infra = float(country.infrastructure_level or 3.0)
    return float(int(25 + (gdp / 5_000_000_000.0) * 15 + infra * 5))


def calculate_upgrade_cost(country: Country, resource: str, current_level: int, raw_deposit: float) -> Dict[str, Any]:
    """Kiszámítja a következő kitermelési szint árát, követelményeit és hozamát."""
    meta = RESOURCE_META[resource]
    next_level = current_level + 1
    has_deposit = raw_deposit > 0.0
    max_level = 10 if has_deposit else 5

    gdp = max(500_000.0, float(country.gdp or 1_000_000.0))
    deposit_mult = 1.0 if has_deposit else 1.60  # Lelőhely nélkül +60% költség (mélyfúrás/szintetikus)
    base_dev = max(meta["dev_base_cost"] * 1_000.0, gdp * 0.012)

    cost = round(base_dev * (1.55 ** current_level) * deposit_mult, 2)
    req_infra = round(1.5 + next_level * 0.55, 2)
    req_tech = round(1.5 + next_level * 0.45, 2)
    yield_gain = meta["yield_per_level"] if has_deposit else round(meta["yield_per_level"] * 0.6, 1)

    return {
        "next_level": next_level,
        "max_level": max_level,
        "has_deposit": has_deposit,
        "cost": cost,
        "req_infra": req_infra,
        "req_tech": req_tech,
        "yield_gain": yield_gain,
    }


async def get_raw_province_resources(session: AsyncSession, country_id: int) -> Dict[str, float]:
    """Csak a nyers HOI4 tartományi lelőhelyeket összegzi."""
    stmt = (
        select(
            func.coalesce(func.sum(Province.steel), 0.0),
            func.coalesce(func.sum(Province.oil), 0.0),
            func.coalesce(func.sum(Province.aluminium), 0.0),
            func.coalesce(func.sum(Province.tungsten), 0.0),
            func.coalesce(func.sum(Province.chromium), 0.0),
            func.coalesce(func.sum(Province.rubber), 0.0),
        )
        .join(State, Province.state_id == State.id)
        .where(State.country_id == country_id)
    )
    row = (await session.execute(stmt)).one()
    return {
        "steel": float(row[0] or 0.0),
        "oil": float(row[1] or 0.0),
        "aluminium": float(row[2] or 0.0),
        "tungsten": float(row[3] or 0.0),
        "chromium": float(row[4] or 0.0),
        "rubber": float(row[5] or 0.0),
    }


async def _get_synthetic_research_resources(session: AsyncSession, country_id: int) -> Dict[str, float]:
    """Lekéri a K+F által biztosított szintetikus/virtuális nyersanyag-kapacitásokat."""
    synth = {r: 0.0 for r in RESOURCE_META}
    try:
        from cogs.research import get_research_bonuses
        bonuses = await get_research_bonuses(session, country_id)
        synth["steel"] = float(bonuses.get("synthetic_steel", 0.0) or 0.0)
        synth["oil"] = float(bonuses.get("synthetic_oil", 0.0) or 0.0)
        synth["aluminium"] = float(bonuses.get("synthetic_aluminium", 0.0) or 0.0)
        synth["rubber"] = float(bonuses.get("synthetic_rubber", 0.0) or 0.0)
    except Exception:
        pass
    return synth


async def get_effective_resource_adjustments(session: AsyncSession, country_id: int) -> Dict[str, float]:
    """
    Visszaadja az ország fizikai és kereskedelmi nyersanyag-módosítóit az alap HOI4 lelőhelyeken felül:
    + Kitermelés-fejlesztésből származó többlet
    + Aktív, még le nem járt kétoldalú importok
    - Aktív, még le nem járt kétoldalú exportok
    """
    adj = {r: 0.0 for r in RESOURCE_META}

    raw = await get_raw_province_resources(session, country_id)
    dev = await session.scalar(
        select(ResourceDevelopment).where(ResourceDevelopment.country_id == country_id)
    )
    if dev:
        for r, meta in RESOURCE_META.items():
            lvl = int(getattr(dev, f"{r}_level", 0) or 0)
            if lvl > 0:
                per_lvl = meta["yield_per_level"] if raw[r] > 0 else meta["yield_per_level"] * 0.6
                adj[r] += lvl * per_lvl

    gs = await session.scalar(select(GameState).limit(1))
    rnd = gs.current_round if gs else 1

    # Aktív kétoldalú kereskedelmi szerződések (csak a még érvényesek)
    imports = (
        await session.scalars(
            select(TradeContract).where(
                TradeContract.buyer_id == country_id,
                TradeContract.is_active == True,
                TradeContract.expires_round > rnd,
            )
        )
    ).all()
    from simulation.nepszovetseg import elo_szerzodesek   # szankció alatt szünetelnek
    imports = await elo_szerzodesek(session, imports)
    for imp in imports:
        if imp.resource in adj:
            adj[imp.resource] += float(imp.quantity_per_round or 0.0)

    exports = (
        await session.scalars(
            select(TradeContract).where(
                TradeContract.seller_id == country_id,
                TradeContract.is_active == True,
                TradeContract.expires_round > rnd,
            )
        )
    ).all()
    exports = await elo_szerzodesek(session, exports)
    for exp in exports:
        if exp.resource in adj:
            adj[exp.resource] -= float(exp.quantity_per_round or 0.0)

    # Békebeli megszállás: a régió nyersanyaga a tulajdonostól a megszállóhoz megy
    from simulation.megszallas import nyersanyag_mozgas
    for r, menny in (await nyersanyag_mozgas(session, country_id)).items():
        adj[r] += menny

    return adj


async def get_full_resource_breakdown(session: AsyncSession, country_id: int) -> Dict[str, Dict[str, float]]:
    """Részletes bontást ad minden nyersanyagról (alap, fejlesztett, K+F szintetikus, nettó kereskedelem, összesen)."""
    raw = await get_raw_province_resources(session, country_id)
    # csak olvasunk: a bontás lekérése (mérleg, weboldal) ne írjon az adatbázisba
    dev = await session.scalar(select(ResourceDevelopment).where(ResourceDevelopment.country_id == country_id))
    synth = await _get_synthetic_research_resources(session, country_id)

    gs = await session.scalar(select(GameState).limit(1))
    rnd = gs.current_round if gs else 1

    imports = (
        await session.scalars(
            select(TradeContract).where(
                TradeContract.buyer_id == country_id,
                TradeContract.is_active == True,
                TradeContract.expires_round > rnd,
            )
        )
    ).all()
    exports = (
        await session.scalars(
            select(TradeContract).where(
                TradeContract.seller_id == country_id,
                TradeContract.is_active == True,
                TradeContract.expires_round > rnd,
            )
        )
    ).all()
    from simulation.nepszovetseg import elo_szerzodesek   # szankció alatt szünetelnek
    imports, exports = await elo_szerzodesek(session, imports), await elo_szerzodesek(session, exports)
    from simulation.megszallas import nyersanyag_mozgas
    megsz = await nyersanyag_mozgas(session, country_id)
    quotas: list = []   # világpiac nincs, csak szerződéses kereskedelem

    breakdown: Dict[str, Dict[str, float]] = {}
    for r, meta in RESOURCE_META.items():
        lvl = int(getattr(dev, f"{r}_level", 0) or 0) if dev else 0
        per_lvl = meta["yield_per_level"] if raw[r] > 0 else meta["yield_per_level"] * 0.6
        dev_bonus = round(lvl * per_lvl, 1)
        synth_bonus = round(synth.get(r, 0.0), 1)

        imp_qty = sum(float(c.quantity_per_round) for c in imports if c.resource == r)
        exp_qty = sum(float(c.quantity_per_round) for c in exports if c.resource == r)
        mkt_net = sum(float(q.bought_qty - q.sold_qty) for q in quotas if q.resource == r)

        total_avail = max(0.0, raw[r] + dev_bonus + synth_bonus + megsz[r] + imp_qty - exp_qty + mkt_net)
        # Exportálni csak valós fizikai kitermelésből lehet (virtuális szintetikus kapacitás nem dömpingelhető)
        exportable = max(
            0.0,
            raw[r] + dev_bonus + megsz[r] - exp_qty - sum(float(q.sold_qty) for q in quotas if q.resource == r),
        )

        breakdown[r] = {
            "raw": raw[r],
            "level": float(lvl),
            "dev_bonus": dev_bonus,
            "synthetic": synth_bonus,
            "megszallas": round(megsz[r], 1),
            "import_qty": imp_qty,
            "export_qty": exp_qty,
            "market_net": mkt_net,
            "total": round(total_avail, 1),
            "exportable": round(exportable, 1),
        }
    return breakdown


async def _get_construction_remaining(session: AsyncSession, country: Country, round_number: int) -> tuple[float, float]:
    """
    Visszaadja a (maradék_ÉK, max_ÉK) párost az economy_actions.py képletével 100%-os összhangban:
    ratio = 0.15 + (infra * 0.02) + (industry_share * 0.25)
    """
    gdp = max(500_000.0, float(country.gdp or 1_000_000.0))
    infra = float(country.infrastructure_level or 3.0)

    ind_out = float(
        (
            await session.scalar(
                select(func.coalesce(func.sum(Sector.output), 0.0)).where(
                    Sector.country_id == country.id,
                    Sector.name.in_(["industry", "military_industry"]),
                )
            )
        )
        or 0.0
    )
    industry_share = clamp(ind_out / gdp, 0.0, 0.60) if ind_out > 0 else 0.20
    ratio = 0.15 + (infra * 0.02) + (industry_share * 0.25)
    max_cap = gdp * ratio

    used_cap = 0.0
    try:
        res = await session.execute(
            text("SELECT COALESCE(SUM(amount), 0.0) FROM round_investments WHERE country_id = :cid AND round_number = :rnd"),
            {"cid": country.id, "rnd": round_number},
        )
        used_cap = float(res.scalar() or 0.0)
    except Exception:
        used_cap = float(getattr(country, "construction_used_this_round", 0.0) or 0.0)

    return max(0.0, max_cap - used_cap), max_cap


async def _record_construction_spend(session: AsyncSession, country: Country, round_number: int, amount: float) -> None:
    country.construction_used_this_round = float(getattr(country, "construction_used_this_round", 0.0) or 0.0) + amount
    try:
        await session.execute(
            text("INSERT INTO round_investments (country_id, round_number, amount) VALUES (:cid, :rnd, :amt)"),
            {"cid": country.id, "rnd": round_number, "amt": amount},
        )
    except Exception:
        pass


# =====================================================================
# KÖRZÁRÁSI FELDOLGOZÓ (round_manager.py hívja meg)
# =====================================================================

async def process_trade_round(session: AsyncSession, current_round: int) -> Dict[str, Any]:
    """
    Körzáráskor futó kereskedelmi ciklus (világpiac nincs):
    1. Lezárja és naplózza a lejárt kétoldalú szállítási szerződéseket
    2. Elszámolja az aktív szerződések pénzügyi kifizetéseit (vámkedvezménnyel)
    """
    contracts = (
        await session.scalars(select(TradeContract).where(TradeContract.is_active == True))
    ).all()
    egyezmeny = {frozenset(p) for p in (await session.execute(select(Treaty.country_a_id, Treaty.country_b_id).where(
        Treaty.is_active == True, Treaty.treaty_type == "trade"))).all()}

    from simulation.nepszovetseg import elo_szerzodesek
    elo = {c.id for c in await elo_szerzodesek(session, list(contracts))}
    settled_count = 0
    expired_count = 0

    for c in contracts:
        buyer = await session.get(Country, c.buyer_id)
        seller = await session.get(Country, c.seller_id)

        if not buyer or not seller:
            c.is_active = False
            expired_count += 1
            continue

        if c.expires_round <= current_round:
            c.is_active = False
            expired_count += 1
            if not (buyer.discord_user_id or seller.discord_user_id):
                continue    # gépi országok egymás közti, egykörös üzlete
            meta = RESOURCE_META.get(c.resource, {"short": c.resource})
            session.add(
                RoundLog(
                    round_number=current_round,
                    country_id=buyer.id,
                    event_type="TRADE_EXPIRED",
                    description=(
                        f"Lejárt a {c.id}. számú nyersanyag-szerződés ({seller.tag} → {buyer.tag}: "
                        f"{c.quantity_per_round:.0f} {meta['short']}/kör)."
                    ),
                )
            )
            continue

        if c.id not in elo:   # népszövetségi embargó vagy háború: nincs szállítás, nincs fizetés
            continue

        # Aktív kereskedelmi egyezmény (Treaty: 'trade') -> 50% vámkedvezmény (6% helyett 3%)
        has_trade_treaty = frozenset((buyer.id, seller.id)) in egyezmeny
        tariff_rate = 0.03 if has_trade_treaty else 0.06
        total_buyer_cost = round(c.price_per_round * (1.0 + tariff_rate), 2)

        if (buyer.treasury or 0.0) < total_buyer_cost:
            # aki nem fizet, nem kap árut: a szerződés megszűnik
            c.is_active = False
            for fel in (buyer, seller):
                if fel.discord_user_id:
                    session.add(RoundLog(
                        round_number=current_round, country_id=fel.id, event_type="TRADE_DEFAULT",
                        description=(f"{buyer.name} nem tudta kifizetni, ezért megszűnt a {c.id}. számú "
                                     f"nyersanyag-szerződés ({seller.tag} → {buyer.tag}).")))
            continue

        buyer.treasury -= total_buyer_cost
        seller.treasury = (seller.treasury or 0.0) + c.price_per_round
        settled_count += 1

    return {
        "settled_contracts": settled_count,
        "expired_contracts": expired_count,
    }


# =====================================================================
# INTERAKTÍV KÉTOLDALÚ SZERZŐDÉS ELFOGADÓ VIEW
# =====================================================================

class TradeOfferView(discord.ui.View):
    def __init__(
        self,
        seller_id: int,
        buyer_id: int,
        target_discord_user_id: Optional[int],
        resource: str,
        qty: float,
        price: float,
        duration: int,
    ):
        super().__init__(timeout=600)
        self.seller_id = seller_id
        self.buyer_id = buyer_id
        self.target_discord_user_id = target_discord_user_id
        self.resource = resource
        self.qty = qty
        self.price = price
        self.duration = duration

    async def _check_responder(self, interaction: discord.Interaction) -> bool:
        if _is_gm(interaction):
            return True
        if self.target_discord_user_id and interaction.user.id == self.target_discord_user_id:
            return True
        await interaction.response.send_message(
            "❌ Ezt a kereskedelmi ajánlatot csak a célország vezetője (vagy GM) bírálhatja el!",
            ephemeral=True,
        )
        return False

    @discord.ui.button(label="✅ Szerződés elfogadása", style=discord.ButtonStyle.success)
    async def accept_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check_responder(interaction):
            return

        async with get_session() as session:
            seller = await session.get(Country, self.seller_id)
            buyer = await session.get(Country, self.buyer_id)
            if not seller or not buyer:
                return await interaction.response.send_message("❌ Az egyik ország már nem található.", ephemeral=True)
            from simulation.piac import tiltas
            if t := await tiltas(session, seller.id, buyer.id):
                return await interaction.response.send_message(t, ephemeral=True)

            breakdown = await get_full_resource_breakdown(session, seller.id)
            if breakdown[self.resource]["exportable"] < self.qty:
                for child in self.children:
                    child.disabled = True
                return await interaction.response.edit_message(
                    content="❌ Az ajánlat érvényét vesztette, mert az eladónak már nincs elég szabad exportkapacitása.",
                    view=self,
                )

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1

            contract = TradeContract(
                seller_id=seller.id,
                buyer_id=buyer.id,
                resource=self.resource,
                quantity_per_round=self.qty,
                price_per_round=self.price,
                created_round=rnd,
                expires_round=rnd + self.duration,
                is_active=True,
            )
            session.add(contract)
            session.add(
                RoundLog(
                    round_number=rnd,
                    country_id=buyer.id,
                    event_type="TRADE_CONTRACT",
                    description=f"Nyersanyag-szerződés: {seller.tag} → {buyer.tag} ({self.qty:.0f} {self.resource}/kör)",
                )
            )
            await session.commit()

        for child in self.children:
            child.disabled = True

        meta = RESOURCE_META[self.resource]
        await interaction.response.edit_message(
            content=(
                f"🤝 **Kereskedelmi szerződés megkötve**\n"
                f"• **Exportőr:** {seller.name} (`{seller.tag}`) → **Importőr:** {buyer.name} (`{buyer.tag}`)\n"
                f"• **Szállítmány:** **{self.qty:.0f} egység {meta['name']} / kör**\n"
                f"• **Ár:** `{format_currency(self.price, '$')} / kör` | **Futamidő:** `{self.duration} kör` (lejár: `{rnd + self.duration}. kör`)"
            ),
            view=self,
        )

    @discord.ui.button(label="❌ Elutasítás", style=discord.ButtonStyle.danger)
    async def decline_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check_responder(interaction):
            return
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(
            content="🚫 A kereskedelmi ajánlatot elutasították.",
            view=self,
        )


# =====================================================================
# NYERSANYAGPIAC (hirdetések)
# =====================================================================

async def _kor(session: AsyncSession) -> int:
    return int(await session.scalar(select(GameState.current_round).limit(1)) or 1)


class PiacUrlap(discord.ui.Modal, title="Hirdetés elfogadása"):
    def __init__(self, ajanlat_id: int, maximum: int, elad: bool):
        super().__init__(timeout=600)
        self.ajanlat_id = ajanlat_id
        self.db = discord.ui.TextInput(label=f"{'Mennyit veszel' if elad else 'Mennyit adsz el'} körönként? (1–{maximum})",
                                       default=str(maximum), max_length=6)
        self.add_item(self.db)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            db = int(str(self.db.value).strip())
        except ValueError:
            return await interaction.response.send_message("❌ Egész számot adj meg.", ephemeral=True)
        async with piac.zar, get_session() as session:
            en = await session.scalar(select(Country).where(Country.discord_user_id == interaction.user.id))
            if not en:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)
            ok, hiba, sz = await piac.elfogad(session, self.ajanlat_id, en, db, await _kor(session))
            if not ok:
                return await interaction.response.send_message(hiba, ephemeral=True)
            elado, vevo = await session.get(Country, sz.seller_id), await session.get(Country, sz.buyer_id)
            masik = vevo if elado is en else elado
            emlites = f"<@{masik.discord_user_id}> " if masik.discord_user_id else ""
            szoveg = (f"{emlites}🤝 szállítási szerződés: **{elado.name}** → **{vevo.name}**, "
                      f"körönként **{db} {RESOURCE_META[sz.resource]['short'].lower()}**, `{format_currency(sz.price_per_round, '$')}`/kör, "
                      f"{sz.expires_round - sz.created_round} körig. (#{sz.id}. szerződés)")
            await session.commit()
        await interaction.response.send_message(szoveg)
        await send_audit_log(interaction.client, "🏪 Nyersanyagpiac", szoveg, discord.Color.teal())


async def _elfogadas_urlap(interaction: discord.Interaction, ajanlat_id: int) -> None:
    async with get_session() as session:
        en = await session.scalar(select(Country.id).where(Country.discord_user_id == interaction.user.id))
        a = await session.get(PiacAjanlat, ajanlat_id)
        kor = await _kor(session)
    if not en:
        return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)
    if not a or a.statusz != "nyitott" or a.lejar_kor < kor:
        return await interaction.response.send_message("❌ Ez a hirdetés már nem él.", ephemeral=True)
    if a.country_id == en:
        return await interaction.response.send_message(
            "Ez a te hirdetésed. Visszavonni a `/trade visszavon` paranccsal tudod.", ephemeral=True)
    await interaction.response.send_modal(PiacUrlap(a.id, a.mennyiseg, a.irany == "elad"))


class PiacGomb(discord.ui.DynamicItem[discord.ui.Button], template=r"piac:(?P<id>\d+)"):
    """A hirdetés gombja; a bot újraindítása után is működik."""

    def __init__(self, ajanlat_id: int, felirat: str = "Elfogadom"):
        super().__init__(discord.ui.Button(label=felirat, style=discord.ButtonStyle.success, custom_id=f"piac:{ajanlat_id}"))
        self.ajanlat_id = ajanlat_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match["id"]), item.label or "Elfogadom")

    async def callback(self, interaction: discord.Interaction):
        await _elfogadas_urlap(interaction, self.ajanlat_id)


class PiacLista(discord.ui.View):
    def __init__(self, opciok: List[discord.SelectOption]):
        super().__init__(timeout=600)
        sel = discord.ui.Select(placeholder="Válassz egy hirdetést", options=opciok[:25])

        async def cb(interaction: discord.Interaction):
            await _elfogadas_urlap(interaction, int(sel.values[0]))
        sel.callback = cb
        self.add_item(sel)


async def sajat_hirdetes_autocomplete(interaction: discord.Interaction, current: str) -> List[app_commands.Choice[int]]:
    async with get_session() as session:
        en = await session.scalar(select(Country.id).where(Country.discord_user_id == interaction.user.id))
        sorok = [a for a in await piac.nyitottak(session, await _kor(session)) if a.country_id == en]
    ki = [app_commands.Choice(name=f"#{a.id} {'eladó' if a.irany == 'elad' else 'keresett'}: {a.mennyiseg} "
                                   f"{RESOURCE_META[a.resource]['short'].lower()}", value=a.id) for a in sorok]
    return [c for c in ki if current.lower() in c.name.lower()][:25]


# =====================================================================
# DISCORD COG ÉS SLASH PARANCSOK (/trade)
# =====================================================================

class TradeCog(
    commands.GroupCog,
    group_name="trade",
    description="Nyersanyag-szerződések más országokkal és hazai kitermelés-fejlesztés",
):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.bot.add_dynamic_items(PiacGomb)

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Ha ebben a körben még nem hirdettek a gépi országok, most felkerülnek. (A cog_load túl korai:
        a piac más cogokat is importál, azok pedig akkor még nincsenek betöltve.)"""
        try:
            async with piac.zar, get_session() as session:
                if await piac.gepi_ajanlatok(session, await _kor(session)):
                    await session.commit()
        except Exception:
            logging.getLogger(__name__).exception("A gépi országok hirdetései nem készültek el")

    async def _get_player_country(self, session: AsyncSession, user_id: int) -> Optional[Country]:
        return await session.scalar(select(Country).where(Country.discord_user_id == user_id))

    # -----------------------------------------------------------------
    # 1. /trade merleg — Saját nyersanyagmérleg (a világpiac kivezetve)
    # -----------------------------------------------------------------
    @app_commands.command(name="merleg", description="Az országod nyersanyagai: lelőhely, bányafejlesztés, szerződéses be- és kiszállítás")
    async def merleg(self, interaction: discord.Interaction):
        await interaction.response.defer()
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.followup.send("❌ Nincs hozzád rendelt ország.", ephemeral=True)
            breakdown = await get_full_resource_breakdown(session, country.id)
            arak, ciklus = await becsult_arak(session)
            sym = country.currency_symbol or "$"
            ar_sorok = [f"• **{m['short']}**: kb. `{format_currency(arak[r], sym)}` egységenként"
                        for r, m in RESOURCE_META.items()]
            from simulation.szukseglet import helyzet, osszegzes
            h = await helyzet(session, country, breakdown)
            own_lines = []
            for r, meta in RESOURCE_META.items():
                b, x = breakdown[r], h[r]
                resz = [f"lelőhely {b['raw']:.0f}"]
                if b["level"] > 0:
                    resz.append(f"bánya +{b['dev_bonus']:.0f}")
                if b["synthetic"] > 0:
                    resz.append(f"szintetikus +{b['synthetic']:.0f}")
                if b["megszallas"]:
                    resz.append(f"megszállás {b['megszallas']:+.0f}")
                if trade_net := b["import_qty"] - b["export_qty"]:
                    resz.append(f"szerződés {trade_net:+.0f}")
                allas = (f"⚠️ hiányzik {x['hiany']}" if x["hianyos"]
                         else f"eladható {x['felesleg']}" if x["felesleg"] else "éppen elég")
                own_lines.append(f"**{meta['short']}**: van `{b['total']:.0f}`, kell `{x['kell']}`, {allas} *({', '.join(resz)})*")
            embed = discord.Embed(
                title=f"🏭 {country.name} ({country.tag}) nyersanyagai",
                description=(osszegzes(h) + "\nVenni és eladni a piacon tudsz (`/trade piac`), vagy fejleszd a saját "
                             "kitermelésedet (`/trade develop`)."),
                color=discord.Color.gold(),
            )
            embed.add_field(name="Körönként", value="\n".join(own_lines)[:1024], inline=False)
            embed.add_field(name=f"Becsült árak ({ciklus})", inline=False, value=(
                "\n".join(ar_sorok) + "\n*Ennyiért hirdetnek a játékos nélküli országok. A játékosok a maguk árát szabják meg.*"))
        await interaction.followup.send(embed=embed)

    # -----------------------------------------------------------------
    # 2. /trade develop — Hazai nyersanyag-kitermelés fejlesztése
    # -----------------------------------------------------------------
    @app_commands.command(name="develop", description="Hazai bányászat / olajfinomítás fejlesztése (exponenciális költség + ÉK limit)")
    @app_commands.choices(nyersanyag=RESOURCE_CHOICES)
    async def develop(self, interaction: discord.Interaction, nyersanyag: app_commands.Choice[str]):
        res_key = nyersanyag.value
        meta = RESOURCE_META[res_key]
        await interaction.response.defer()

        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.followup.send("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1

            raw = await get_raw_province_resources(session, country.id)
            dev = await get_or_create_res_dev(session, country.id)
            cur_lvl = int(getattr(dev, f"{res_key}_level", 0) or 0)

            info = calculate_upgrade_cost(country, res_key, cur_lvl, raw[res_key])
            if cur_lvl >= info["max_level"]:
                reason = "természetes lelőhellyel max. 10. szint" if info["has_deposit"] else "lelőhely nélküli szintetikus/mélyfúrásos üzem max. 5. szint"
                return await interaction.followup.send(
                    f"🏆 {nevelo(meta['short'], True)} **{meta['name']}** kitermelése elérte a maximális szintet ({reason})!",
                    ephemeral=True,
                )

            if (country.infrastructure_level or 0.0) < info["req_infra"] or (country.technology_level or 0.0) < info["req_tech"]:
                return await interaction.followup.send(
                    f"❌ Nem teljesülnek a műszaki feltételek a **{info['next_level']}. szinthez**:\n"
                    f"• Szükséges infrastruktúra: `{info['req_infra']:.1f}` (jelenlegi: `{country.infrastructure_level:.1f}`)\n"
                    f"• Szükséges technológia: `{info['req_tech']:.1f}` (jelenlegi: `{country.technology_level:.1f}`)",
                    ephemeral=True,
                )

            rem_ek, max_ek = await _get_construction_remaining(session, country, rnd)
            cost = info["cost"]
            sym = country.currency_symbol or "$"

            if cost > rem_ek:
                return await interaction.followup.send(
                    f"🏗️ **Nincs elég Építési Kapacitás ebben a körben!**\n"
                    f"• Fejlesztés ÉK-igénye: `{format_currency(cost, sym)}`\n"
                    f"• Szabad ÉK ebben a körben: `{format_currency(rem_ek, sym)}` / `{format_currency(max_ek, sym)}`\n"
                    f"• *(A bányafejlesztés nem túlpörgethető — szemben az `/economy invest` 2.2× / 3.5× / 5.0× overdrive sávjaival.)*",
                    ephemeral=True,
                )

            if (country.treasury or 0.0) < cost:
                return await interaction.followup.send(
                    f"❌ Nincs elég fedezet a kincstárban! Költség: `{format_currency(cost, sym)}`, egyenleg: `{format_currency(country.treasury, sym)}`.",
                    ephemeral=True,
                )

            country.treasury -= cost
            setattr(dev, f"{res_key}_level", info["next_level"])
            await _record_construction_spend(session, country, rnd, cost)

            session.add(
                RoundLog(
                    round_number=rnd,
                    country_id=country.id,
                    event_type="RESOURCE_DEV",
                    description=f"{meta['short']} kitermelés fejlesztve: {info['next_level']}. szint (+{info['yield_gain']} kapacitás)",
                )
            )
            await session.commit()
            new_rem_ek = max(0.0, rem_ek - cost)

        await send_audit_log(
            self.bot,
            "⛏️ Nyersanyag-kitermelés fejlesztve",
            f"Ország: **{country.name} ({country.tag})**\nTerület: {meta['name']} → **{info['next_level']}/{info['max_level']}. szint**\nKöltség: {format_currency(cost, sym)}",
            discord.Color.teal(),
        )

        mode_note = "természetes lelőhely bővítése" if info["has_deposit"] else "mélyfúrásos / szintetikus kitermelés (+60% költség)"
        embed = discord.Embed(
            title=f"⛏️ Kitermelés-fejlesztés elkészült — {country.name} ({country.tag})",
            description=(
                f"• **Nyersanyag:** {meta['name']} (*{mode_note}*)\n"
                f"• **Új kitermelési szint:** **{info['next_level']} / {info['max_level']}**\n"
                f"• **Kapacitás-növekedés:** `+{info['yield_gain']:.1f} egység / kör`\n"
                f"• **Beruházási költség (és ÉK-felhasználás):** `{format_currency(cost, sym)}`\n"
                f"• **Maradék kincstár:** `{format_currency(country.treasury, sym)}` | "
                f"**Maradék ÉK (Kör #{rnd}):** `{format_currency(new_rem_ek, sym)}`"
            ),
            color=discord.Color.green(),
        )
        await interaction.followup.send(embed=embed)

    # -----------------------------------------------------------------
    # Nyersanyagpiac
    # -----------------------------------------------------------------
    @app_commands.command(name="piac", description="Nyersanyagpiac: ki mit ad el és mit keres, elfogadás egy kattintással")
    @app_commands.choices(nyersanyag=RESOURCE_CHOICES)
    @app_commands.describe(nyersanyag="Csak ennek a nyersanyagnak a hirdetései (üresen: mind)")
    async def piac_lista(self, interaction: discord.Interaction, nyersanyag: Optional[app_commands.Choice[str]] = None):
        await interaction.response.defer(ephemeral=True)
        from simulation.szukseglet import helyzet, osszegzes
        async with get_session() as session:
            kor = await _kor(session)
            async with piac.zar:
                if await piac.gepi_ajanlatok(session, kor):
                    await session.commit()
            en = await self._get_player_country(session, interaction.user.id)
            h = await helyzet(session, en) if en else {}
            sorok = [a for a in await piac.nyitottak(session, kor)
                     if nyersanyag is None or a.resource == nyersanyag.value]
            nevek = {c.id: c for c in await session.scalars(select(Country))}

        def hasznos(a: PiacAjanlat) -> int:
            """Ami a nézőnek kell, vagy amit ő tud szállítani, előre kerül."""
            if not en or a.country_id == en.id:
                return 0
            x = h[a.resource]
            return x["hiany"] if a.irany == "elad" else x["felesleg"]
        sorok.sort(key=lambda a: (-min(hasznos(a), a.mennyiseg), a.gepi, a.egysegar if a.irany == "elad" else -a.egysegar))
        osszes = {i: sum(a.irany == i for a in sorok) for i in ("elad", "keres")}
        if nyersanyag is None:   # áttekintés: nyersanyagonként csak a legjobb néhány, hogy mindegyik beférjen
            hany: Dict[tuple, int] = {}
            rovid = []
            for a in sorok:
                k = (a.irany, a.resource)
                hany[k] = hany.get(k, 0) + 1
                if hany[k] <= 3 or a.country_id == getattr(en, "id", None):
                    rovid.append(a)
            sorok = rovid

        embed = discord.Embed(title="🏪 Nyersanyagpiac", color=discord.Color.gold(), description=(
            (osszegzes(h) + "\n" if en else "")
            + "Az elfogadott hirdetésből szállítási szerződés lesz. A vevő körönként fizet, plusz 6% vámot "
              "(kereskedelmi egyezménnyel 3%). Saját hirdetés: `/trade hirdet`."))
        for irany, cim in (("elad", "Eladó"), ("keres", "Keresik")):
            lista = [a for a in sorok if a.irany == irany]
            ki = ""
            for n, a in enumerate(lista):
                sor = (f"{'⭐ ' if hasznos(a) else ''}**{a.mennyiseg} {RESOURCE_META[a.resource]['short'].lower()}** · "
                       f"{nevek[a.country_id].name} · `{format_currency(a.egysegar, '$')}`/egység · {a.futamido} kör\n")
                if len(ki) + len(sor) > 960 or n >= 12:
                    break
                ki += sor
            latszik = ki.count("\n")
            if latszik < osszes[irany]:
                ki += f"…és még {osszes[irany] - latszik} hirdetés" + ("" if nyersanyag else ", szűkíts nyersanyagra")
            embed.add_field(name=f"{cim} ({osszes[irany]})", value=ki or "Nincs hirdetés.", inline=False)
        embed.set_footer(text="⭐ neked való: ebből hiányod van, vagy ebből tudsz adni")
        masoke = [a for a in sorok if en and a.country_id != en.id]
        if not masoke:
            return await interaction.followup.send(embed=embed, ephemeral=True)
        await interaction.followup.send(embed=embed, ephemeral=True, view=PiacLista([
            discord.SelectOption(
                label=(f"{'Veszek' if a.irany == 'elad' else 'Eladok'}: {RESOURCE_META[a.resource]['short'].lower()}, "
                       f"{nevek[a.country_id].name}")[:100],
                description=f"legfeljebb {a.mennyiseg}/kör, {format_currency(a.egysegar, '$')} egységenként, {a.futamido} kör"[:100],
                value=str(a.id)) for a in masoke[:25]]))

    @app_commands.command(name="hirdet", description="Hirdetés feladása a nyersanyagpiacra: eladó vagy keresett nyersanyag")
    @app_commands.choices(nyersanyag=RESOURCE_CHOICES, irany=[
        app_commands.Choice(name="Eladok", value="elad"), app_commands.Choice(name="Keresek", value="keres")])
    @app_commands.describe(irany="Eladsz vagy keresel", nyersanyag="Melyik nyersanyag", mennyiseg="Egység körönként",
                           egysegar="Egy egység ára körönként (támpont: /trade merleg)", futamido="Hány körre szól (1–10)")
    async def hirdet(self, interaction: discord.Interaction, irany: app_commands.Choice[str],
                     nyersanyag: app_commands.Choice[str], mennyiseg: int, egysegar: float, futamido: int = 3):
        async def nem(szoveg: str):
            await interaction.response.send_message(szoveg, ephemeral=True)
        if mennyiseg < 1 or not math.isfinite(egysegar) or egysegar < 0 or not 1 <= futamido <= 10:
            return await nem("❌ A mennyiség legyen legalább 1, az ár ne legyen negatív, a futamidő 1–10 kör.")
        r, elad = nyersanyag.value, irany.value == "elad"
        async with get_session() as session:
            en = await self._get_player_country(session, interaction.user.id)
            if not en:
                return await nem("❌ Nincs hozzád rendelt ország.")
            kor = await _kor(session)
            sajat = [a for a in await piac.nyitottak(session, kor) if a.country_id == en.id]
            if len(sajat) >= piac.MAX_HIRDETES:
                return await nem(f"❌ Egyszerre legfeljebb {piac.MAX_HIRDETES} hirdetésed lehet.")
            if elad:
                szabad = int((await get_full_resource_breakdown(session, en.id))[r]["exportable"]) - sum(
                    a.mennyiseg for a in sajat if a.irany == "elad" and a.resource == r)
                if mennyiseg > szabad:
                    return await nem(f"❌ Ebből most legfeljebb {max(0, szabad)} egységet hirdethetsz meg.")
            elif float(en.treasury or 0.0) < mennyiseg * egysegar * piac.VAM:
                return await nem("❌ Nincs elég pénzed az első szállítmányra.")
            a = PiacAjanlat(country_id=en.id, irany=irany.value, resource=r, mennyiseg=mennyiseg,
                            egysegar=round(egysegar, 2), futamido=futamido, kor=kor,
                            lejar_kor=kor + piac.HIRDETES_KOROK - 1)
            session.add(a)
            await session.commit()
            aid = a.id
        view = discord.ui.View(timeout=None)
        view.add_item(PiacGomb(aid, "Veszek belőle" if elad else "Szállítok"))
        await interaction.response.send_message(embed=discord.Embed(
            title=f"🏪 {'Eladó' if elad else 'Keresett'} {RESOURCE_META[r]['short'].lower()} · {en.name}",
            description=(f"**{mennyiseg} egység** körönként, `{format_currency(egysegar, '$')}` egységenként, {futamido} körre.\n"
                         f"Részletekben is elfogadható. Utolsó köre: {kor + piac.HIRDETES_KOROK - 1}. (#{aid})"),
            color=discord.Color.gold()), view=view)

    @app_commands.command(name="visszavon", description="Saját hirdetés levétele a nyersanyagpiacról")
    @app_commands.autocomplete(hirdetes=sajat_hirdetes_autocomplete)
    async def visszavon(self, interaction: discord.Interaction, hirdetes: int):
        async with piac.zar, get_session() as session:
            en = await self._get_player_country(session, interaction.user.id)
            a = await session.get(PiacAjanlat, hirdetes)
            if not en or not a or a.country_id != en.id or a.statusz != "nyitott":
                return await interaction.response.send_message("❌ Nincs ilyen élő hirdetésed.", ephemeral=True)
            a.statusz = "visszavont"
            await session.commit()
        await interaction.response.send_message(f"Levettem a #{hirdetes}. hirdetést. A már megkötött szerződések élnek tovább.", ephemeral=True)

    # -----------------------------------------------------------------
    @app_commands.command(name="offer", description="Kétoldalú nyersanyag-szállítási szerződés ajánlása másik országnak")
    @app_commands.autocomplete(celorszag=country_autocomplete)
    @app_commands.choices(nyersanyag=RESOURCE_CHOICES)
    @app_commands.describe(
        celorszag="A vevő ország kódja (pl. HUN, GER)",
        nyersanyag="A szállítandó nyersanyag típusa",
        mennyiseg_per_kor="Körönként szállított mennyiség (egység)",
        ar_per_kor="Körönként fizetendő ellenérték (becsült árak: Nyersanyagok / /trade merleg)",
        futamido_kor="Szerződés hossza körökben (1 - 10 kör, alapértelmezett: 4)",
    )
    async def offer(
        self,
        interaction: discord.Interaction,
        celorszag: str,
        nyersanyag: app_commands.Choice[str],
        mennyiseg_per_kor: int,
        ar_per_kor: float,
        futamido_kor: int = 4,
    ):
        if mennyiseg_per_kor <= 0 or ar_per_kor < 0 or not (1 <= futamido_kor <= 10):
            return await interaction.response.send_message(
                "❌ Érvénytelen paraméterek (mennyiség > 0, ár >= 0, futamidő 1–10 kör).",
                ephemeral=True,
            )

        res_key = nyersanyag.value
        meta = RESOURCE_META[res_key]

        async with get_session() as session:
            seller = await self._get_player_country(session, interaction.user.id)
            if not seller:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            buyer = await session.scalar(select(Country).where(Country.tag == celorszag.upper()))
            if not buyer or buyer.id == seller.id:
                return await interaction.response.send_message("❌ Érvénytelen vevő országkód.", ephemeral=True)
            from simulation.piac import tiltas
            if t := await tiltas(session, seller.id, buyer.id):
                return await interaction.response.send_message(t, ephemeral=True)

            breakdown = await get_full_resource_breakdown(session, seller.id)
            exportable = breakdown[res_key]["exportable"]
            if mennyiseg_per_kor > exportable:
                return await interaction.response.send_message(
                    f"❌ Nincs ennyi szabad exportkapacitásod! Elérhető: `{exportable:.0f}` egység {meta['short']}.",
                    ephemeral=True,
                )
            arak, _ = await becsult_arak(session)
            becsult = arak[res_key] * mennyiseg_per_kor

        view = TradeOfferView(
            seller_id=seller.id,
            buyer_id=buyer.id,
            target_discord_user_id=buyer.discord_user_id,
            resource=res_key,
            qty=float(mennyiseg_per_kor),
            price=round(ar_per_kor, 2),
            duration=futamido_kor,
        )

        mention = f"<@{buyer.discord_user_id}>" if buyer.discord_user_id else f"**{buyer.name} ({buyer.tag})**"
        embed = discord.Embed(
            title="📜 Kétoldalú nyersanyag-szállítási ajánlat",
            description=(
                f"{mention}, **{seller.name} ({seller.tag})** hosszú távú kereskedelmi szerződést ajánlott:\n\n"
                f"• **Nyersanyag:** {meta['name']}\n"
                f"• **Mennyiség:** **{mennyiseg_per_kor} egység / kör**\n"
                f"• **Körönkénti vételár:** `{format_currency(ar_per_kor, '$')}` *(+6% vám, kereskedelmi egyezménnyel csak +3%)*\n"
                f"• **Becsült érték:** kb. `{format_currency(becsult, '$')}` / kör"
                + (f" *(a kért ár ennek {ar_per_kor / becsult * 100:.0f}%-a)*" if becsult > 0 else "") + "\n"
                f"• **Futamidő:** **{futamido_kor} kör**"
            ),
            color=discord.Color.blue(),
        )
        await interaction.response.send_message(embed=embed, view=view)

    # -----------------------------------------------------------------
    # 6. /trade contracts & /trade cancel — Aktív szerződések kezelése
    # -----------------------------------------------------------------
    @app_commands.command(name="contracts", description="Aktív kétoldalú nyersanyag-szállítási szerződések listázása")
    async def contracts(self, interaction: discord.Interaction):
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1

            active = (
                await session.scalars(
                    select(TradeContract).where(
                        TradeContract.is_active == True,
                        TradeContract.expires_round > rnd,
                        (TradeContract.seller_id == country.id) | (TradeContract.buyer_id == country.id),
                    )
                )
            ).all()

            embed = discord.Embed(
                title=f"📑 Aktív kereskedelmi szerződések — {country.name} ({country.tag})",
                color=discord.Color.teal(),
            )
            if not active:
                embed.description = "*Jelenleg nincs aktív kétoldalú nyersanyag-szerződésed.*"
                return await interaction.response.send_message(embed=embed, ephemeral=True)

            from simulation.nepszovetseg import elo_szerzodesek
            elo = {c.id for c in await elo_szerzodesek(session, list(active))}
            lines = []
            for c in active:
                seller = await session.get(Country, c.seller_id)
                buyer = await session.get(Country, c.buyer_id)
                meta = RESOURCE_META.get(c.resource, {"name": c.resource})
                role = "📤 Export" if c.seller_id == country.id else "📥 Import"
                s_tag = seller.tag if seller else "?"
                b_tag = buyer.tag if buyer else "?"
                lines.append(
                    f"• **`#{c.id}`** [{role}] `{s_tag}` → `{b_tag}`: **{c.quantity_per_round:.0f} {meta['name']}/kör** "
                    f"(`{format_currency(c.price_per_round, '$')}/kör`, lejár: `{c.expires_round}. kör`)"
                    + ("" if c.id in elo else " 🕊️ *szünetel: szankció vagy háború*")
                )

            embed.description = "\n".join(lines)[:4000]
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="cancel", description="Aktív kétoldalú nyersanyag-szerződés egyoldalú felmondása (-2% stabilitás)")
    async def cancel(self, interaction: discord.Interaction, szerzodes_id: int):
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.response.send_message("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            contract = await session.get(TradeContract, szerzodes_id)
            if not contract or not contract.is_active or country.id not in (contract.seller_id, contract.buyer_id):
                return await interaction.response.send_message("❌ Nem található ilyen aktív szerződésed.", ephemeral=True)

            contract.is_active = False
            country.stability = clamp((nz(country.stability, 0.5)) - 0.02, 0.0, 1.0)
            await session.commit()

        await interaction.response.send_message(
            f"📜 **{country.name} ({country.tag})** egyoldalúan felmondta a **`#{szerzodes_id}`** számú kereskedelmi szerződést (`-2%` stabilitás)."
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(TradeCog(bot))

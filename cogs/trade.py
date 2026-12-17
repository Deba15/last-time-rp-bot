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
from database.models import Base, Country, State, Province, Sector, GameState, RoundLog, Treaty
from simulation.utils import clamp
from utils.formatters import format_currency
from utils.audit import send_audit_log
from cogs.country import country_autocomplete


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
    + Az aktuális körben a világpiacon vásárolt - eladott mennyiség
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
    for exp in exports:
        if exp.resource in adj:
            adj[exp.resource] -= float(exp.quantity_per_round or 0.0)

    # Aktuális körös világpiaci adásvétel
    quotas = (
        await session.scalars(
            select(MarketQuotaUsage).where(
                MarketQuotaUsage.country_id == country_id,
                MarketQuotaUsage.round_number == rnd,
            )
        )
    ).all()
    for q in quotas:
        if q.resource in adj:
            adj[q.resource] += float(q.bought_qty or 0.0) - float(q.sold_qty or 0.0)

    return adj


async def get_full_resource_breakdown(session: AsyncSession, country_id: int) -> Dict[str, Dict[str, float]]:
    """Részletes bontást ad minden nyersanyagról (alap, fejlesztett, K+F szintetikus, nettó kereskedelem, összesen)."""
    raw = await get_raw_province_resources(session, country_id)
    dev = await get_or_create_res_dev(session, country_id)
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
    quotas = (
        await session.scalars(
            select(MarketQuotaUsage).where(
                MarketQuotaUsage.country_id == country_id,
                MarketQuotaUsage.round_number == rnd,
            )
        )
    ).all()

    breakdown: Dict[str, Dict[str, float]] = {}
    for r, meta in RESOURCE_META.items():
        lvl = int(getattr(dev, f"{r}_level", 0) or 0)
        per_lvl = meta["yield_per_level"] if raw[r] > 0 else meta["yield_per_level"] * 0.6
        dev_bonus = round(lvl * per_lvl, 1)
        synth_bonus = round(synth.get(r, 0.0), 1)

        imp_qty = sum(float(c.quantity_per_round) for c in imports if c.resource == r)
        exp_qty = sum(float(c.quantity_per_round) for c in exports if c.resource == r)
        mkt_net = sum(float(q.bought_qty - q.sold_qty) for q in quotas if q.resource == r)

        total_avail = max(0.0, raw[r] + dev_bonus + synth_bonus + imp_qty - exp_qty + mkt_net)
        # Exportálni csak valós fizikai kitermelésből lehet (virtuális szintetikus kapacitás nem dömpingelhető)
        exportable = max(
            0.0,
            raw[r] + dev_bonus - exp_qty - sum(float(q.sold_qty) for q in quotas if q.resource == r),
        )

        breakdown[r] = {
            "raw": raw[r],
            "level": float(lvl),
            "dev_bonus": dev_bonus,
            "synthetic": synth_bonus,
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
    Körzáráskor futó kereskedelmi és világpiaci ciklus:
    1. Lezárja és naplózza a lejárt kétoldalú szállítási szerződéseket
    2. Elszámolja az aktív szerződések pénzügyi kifizetéseit (vámkedvezménnyel)
    3. A világgazdasági ciklushoz (boom / depression / recovery) és forgalomhoz igazodva
       rendezi vissza a világpiaci készleteket, kerekítési beragadás nélkül.
    """
    contracts = (
        await session.scalars(select(TradeContract).where(TradeContract.is_active == True))
    ).all()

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
            meta = RESOURCE_META.get(c.resource, {"short": c.resource})
            session.add(
                RoundLog(
                    round_number=current_round,
                    country_id=buyer.id,
                    event_type="TRADE_EXPIRED",
                    description=(
                        f"Lejárt a(z) #{c.id} nyersanyag-szerződés ({seller.tag} → {buyer.tag}: "
                        f"{c.quantity_per_round:.0f} {meta['short']}/kör)."
                    ),
                )
            )
            continue

        # Aktív kereskedelmi egyezmény (Treaty: 'trade') -> 50% vámkedvezmény (6% helyett 3%)
        has_trade_treaty = await session.scalar(
            select(Treaty).where(
                Treaty.is_active == True,
                Treaty.treaty_type == "trade",
                (
                    ((Treaty.country_a_id == buyer.id) & (Treaty.country_b_id == seller.id))
                    | ((Treaty.country_a_id == seller.id) & (Treaty.country_b_id == buyer.id))
                ),
            )
        )
        tariff_rate = 0.03 if has_trade_treaty else 0.06
        total_buyer_cost = round(c.price_per_round * (1.0 + tariff_rate), 2)

        if (buyer.treasury or 0.0) < total_buyer_cost:
            session.add(
                RoundLog(
                    round_number=current_round,
                    country_id=buyer.id,
                    event_type="TRADE_DEFAULT",
                    description=f"Fizetésképtelenség miatt szünetelt a(z) #{c.id} nyersanyag-szerződés ({seller.tag}).",
                )
            )
            continue

        buyer.treasury -= total_buyer_cost
        seller.treasury = (seller.treasury or 0.0) + c.price_per_round
        settled_count += 1

    # Dinamikus világpiaci egyensúlyi cél a világgazdasági ciklus alapján
    target_stock = EQUILIBRIUM_STOCK
    base_revert_rate = 0.16
    try:
        from simulation.crisis import get_or_create_global_economy
        global_eco = await get_or_create_global_economy(session)
        phase = getattr(global_eco, "phase", "boom")
        severity = float(getattr(global_eco, "crisis_severity", 0.0) or 0.0)
        prot_heat = float(getattr(global_eco, "protectionism_heat", 0.0) or 0.0)

        if phase == "boom":
            target_stock = EQUILIBRIUM_STOCK - 30.0          # 470: élénk kereslet
        elif phase == "overheated":
            target_stock = EQUILIBRIUM_STOCK - 45.0          # 455: nyersanyag-éhség
        elif phase == "depression":
            target_stock = EQUILIBRIUM_STOCK + 60.0 + (severity * 25.0)  # 560..600: túltermelés / kereslethiány
        elif phase == "recovery":
            target_stock = EQUILIBRIUM_STOCK - 10.0          # 490: fokozatos élénkülés

        # Vámháborús feszültség lassítja a nemzetközi piaci kiegyenlítődést
        base_revert_rate = clamp(0.16 - (prot_heat * 0.001), 0.08, 0.20)
    except Exception:
        pass

    for r in RESOURCE_META:
        item = await get_or_create_market_stock(session, r)
        vol = float(item.last_round_volume or 0.0)
        # Nagy piaci forgalom esetén lassabb azonnali visszapattanás
        vol_damp = clamp(1.0 - (vol / 400.0), 0.65, 1.0)
        eff_rate = base_revert_rate * vol_damp

        diff = target_stock - float(item.stock)
        if abs(diff) < 0.5:
            item.stock = round(target_stock, 1)
        else:
            step = diff * eff_rate
            if abs(step) < 0.2:
                step = math.copysign(0.2, diff)
            item.stock = round(clamp(float(item.stock) + step, 50.0, 1500.0), 1)

        item.last_round_volume = 0.0

    return {
        "settled_contracts": settled_count,
        "expired_contracts": expired_count,
        "target_stock": round(target_stock, 1),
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
                    description=f"Nyersanyag-szerződés: {seller.tag} -> {buyer.tag} ({self.qty:.0f} {self.resource}/kör)",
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
# DISCORD COG ÉS SLASH PARANCSOK (/trade)
# =====================================================================

class TradeCog(
    commands.GroupCog,
    group_name="trade",
    description="Stratégiai nyersanyag-kereskedelem, világpiac és hazai kitermelés-fejlesztés",
):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def _get_player_country(self, session: AsyncSession, user_id: int) -> Optional[Country]:
        return await session.scalar(select(Country).where(Country.discord_user_id == user_id))

    # -----------------------------------------------------------------
    # 1. /trade market — Világpiaci árfolyamok és saját nyersanyagmérleg
    # -----------------------------------------------------------------
    @app_commands.command(name="market", description="Világpiaci nyersanyagárak, készletek és az országod nyersanyagmérlege")
    async def market(self, interaction: discord.Interaction):
        await interaction.response.defer()
        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1
            max_quota = get_max_market_quota(country)

            embed = discord.Embed(
                title="🌐 Nemzetközi stratégiai nyersanyagpiac",
                description=(
                    f"Aktuális kör: **#{rnd}** | Körönkénti világpiaci kvóta: **{max_quota:.0f} egység / nyersanyag**\n"
                    f"*(Vételi ár: spot +10% vám | Eladási ár: spot -10% fuvardíj)*"
                ),
                color=discord.Color.gold(),
            )

            market_lines = []
            for r, meta in RESOURCE_META.items():
                item = await get_or_create_market_stock(session, r)
                spot = calculate_spot_price(r, item.stock)
                buy_p = round(spot * BUY_TARIFF_MULT, 2)
                sell_p = round(spot * SELL_FREIGHT_MULT, 2)
                trend = "📈 Hiány (drága)" if item.stock < 380 else ("📉 Túlkínálat (olcsó)" if item.stock > 650 else "⚖️ Egyensúlyi")
                market_lines.append(
                    f"• **{meta['name']}** — Készlet: `{item.stock:.0f}` ({trend})\n"
                    f"  └ Vétel: `${buy_p:,.2f}/egys.` | Eladás: `${sell_p:,.2f}/egys.`"
                )
            embed.add_field(name="📊 Világpiaci árfolyamok", value="\n".join(market_lines), inline=False)

            if country:
                breakdown = await get_full_resource_breakdown(session, country.id)
                own_lines = []
                for r, meta in RESOURCE_META.items():
                    b = breakdown[r]
                    trade_net = b["import_qty"] - b["export_qty"] + b["market_net"]
                    trade_str = f" | Kereskedelem: `{trade_net:+.0f}`" if trade_net != 0 else ""
                    dev_str = f" (+`{b['dev_bonus']:.0f}` bánya sz.{int(b['level'])})" if b["level"] > 0 else ""
                    synth_str = f" | K+F szintetikus: `+{b['synthetic']:.0f}`" if b["synthetic"] > 0 else ""
                    own_lines.append(
                        f"• **{meta['short']}**: **{b['total']:.0f}** elérhető "
                        f"*(HOI4 alap: `{b['raw']:.0f}`{dev_str}{synth_str}{trade_str} | Exportálható: `{b['exportable']:.0f}`)*"
                    )
                embed.add_field(
                    name=f"🏭 {country.name} ({country.tag}) Nyersanyag-kapacitása",
                    value="\n".join(own_lines),
                    inline=False,
                )

            await session.commit()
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
                    f"🏆 A(z) **{meta['name']}** kitermelése elérte a maximális szintet ({reason})!",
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
    # 3. /trade buy — Azonnali vétel a világpiacról
    # -----------------------------------------------------------------
    @app_commands.command(name="buy", description="Nyersanyag vásárlása a világpiacról (dinamikus kvóta/kör/nyersanyag)")
    @app_commands.choices(nyersanyag=RESOURCE_CHOICES)
    async def buy(self, interaction: discord.Interaction, nyersanyag: app_commands.Choice[str], mennyiseg: int):
        if mennyiseg <= 0:
            return await interaction.response.send_message("❌ Pozitív mennyiséget adj meg!", ephemeral=True)

        res_key = nyersanyag.value
        meta = RESOURCE_META[res_key]
        await interaction.response.defer()

        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.followup.send("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1

            quota = await get_or_create_quota(session, country.id, rnd, res_key)
            max_quota = get_max_market_quota(country)
            rem_quota = max_quota - float(quota.bought_qty or 0.0)
            if mennyiseg > rem_quota:
                return await interaction.followup.send(
                    f"⚖️ **Világpiaci vételi kvóta túllépve!** Ebben a körben még legfeljebb `{rem_quota:.0f}` / `{max_quota:.0f}` egység {meta['short']} vásárolható.",
                    ephemeral=True,
                )

            item = await get_or_create_market_stock(session, res_key)
            if item.stock - mennyiseg < MIN_MARKET_BUFFER:
                avail = max(0, int(item.stock - MIN_MARKET_BUFFER))
                return await interaction.followup.send(
                    f"❌ A világpiacon jelenleg nincs ennyi szabad készlet (elérhető: `{avail}` egység).",
                    ephemeral=True,
                )

            # Középáras (slippage-védett) árszámítás, hogy nagyobb tétel felhajtsa az árat
            p_before = calculate_spot_price(res_key, item.stock)
            p_after = calculate_spot_price(res_key, item.stock - mennyiseg)
            avg_spot = (p_before + p_after) / 2.0
            total_cost = round(mennyiseg * avg_spot * BUY_TARIFF_MULT, 2)
            sym = country.currency_symbol or "$"

            if (country.treasury or 0.0) < total_cost:
                return await interaction.followup.send(
                    f"❌ Nincs elég fedezet! Vételár (+10% vám): `{format_currency(total_cost, sym)}`, egyenleg: `{format_currency(country.treasury, sym)}`.",
                    ephemeral=True,
                )

            country.treasury -= total_cost
            item.stock = round(item.stock - mennyiseg, 1)
            item.last_round_volume += mennyiseg
            quota.bought_qty = float(quota.bought_qty or 0.0) + mennyiseg

            new_spot = calculate_spot_price(res_key, item.stock)
            await session.commit()

        await interaction.followup.send(
            f"🚢 **{country.name} ({country.tag})** vásárolt **{mennyiseg} egység {meta['name']}** nyersanyagot a világpiacról "
            f"`{format_currency(total_cost, sym)}` értékben.\n"
            f"• Új világpiaci spot ár: `${new_spot:,.2f}/egys.` (maradék piaci készlet: `{item.stock:.0f}`)"
        )

    # -----------------------------------------------------------------
    # 4. /trade sell — Azonnali eladás a világpiacon (csak valós többletből)
    # -----------------------------------------------------------------
    @app_commands.command(name="sell", description="Szabad nyersanyagtöbblet eladása a világpiacon (dinamikus kvóta/kör/nyersanyag)")
    @app_commands.choices(nyersanyag=RESOURCE_CHOICES)
    async def sell(self, interaction: discord.Interaction, nyersanyag: app_commands.Choice[str], mennyiseg: int):
        if mennyiseg <= 0:
            return await interaction.response.send_message("❌ Pozitív mennyiséget adj meg!", ephemeral=True)

        res_key = nyersanyag.value
        meta = RESOURCE_META[res_key]
        await interaction.response.defer()

        async with get_session() as session:
            country = await self._get_player_country(session, interaction.user.id)
            if not country:
                return await interaction.followup.send("❌ Nincs hozzád rendelt ország.", ephemeral=True)

            gs = await session.scalar(select(GameState).limit(1))
            rnd = gs.current_round if gs else 1

            quota = await get_or_create_quota(session, country.id, rnd, res_key)
            max_quota = get_max_market_quota(country)
            rem_quota = max_quota - float(quota.sold_qty or 0.0)
            if mennyiseg > rem_quota:
                return await interaction.followup.send(
                    f"⚖️ **Világpiaci eladási kvóta túllépve!** Ebben a körben még legfeljebb `{rem_quota:.0f}` / `{max_quota:.0f}` egység {meta['short']} adható el.",
                    ephemeral=True,
                )

            breakdown = await get_full_resource_breakdown(session, country.id)
            exportable = breakdown[res_key]["exportable"]
            if mennyiseg > exportable:
                return await interaction.followup.send(
                    f"❌ Nincs ennyi szabad, exportálható többleted! Elérhető exportkapacitás: `{exportable:.0f}` egység.",
                    ephemeral=True,
                )

            item = await get_or_create_market_stock(session, res_key)
            p_before = calculate_spot_price(res_key, item.stock)
            p_after = calculate_spot_price(res_key, item.stock + mennyiseg)
            avg_spot = (p_before + p_after) / 2.0
            total_revenue = round(mennyiseg * avg_spot * SELL_FREIGHT_MULT, 2)
            sym = country.currency_symbol or "$"

            country.treasury = (country.treasury or 0.0) + total_revenue
            item.stock = round(item.stock + mennyiseg, 1)
            item.last_round_volume += mennyiseg
            quota.sold_qty = float(quota.sold_qty or 0.0) + mennyiseg

            new_spot = calculate_spot_price(res_key, item.stock)
            await session.commit()

        await interaction.followup.send(
            f"💰 **{country.name} ({country.tag})** értékesített **{mennyiseg} egység {meta['name']}** nyersanyagot a világpiacon "
            f"`{format_currency(total_revenue, sym)}` bevételért (-10% fuvardíj levonva).\n"
            f"• Új világpiaci spot ár: `${new_spot:,.2f}/egys.` (piaci készlet: `{item.stock:.0f}`)"
        )

    # -----------------------------------------------------------------
    # 5. /trade offer — Kétoldalú, többkörös szállítási szerződés
    # -----------------------------------------------------------------
    @app_commands.command(name="offer", description="Kétoldalú nyersanyag-szállítási szerződés ajánlása másik országnak")
    @app_commands.autocomplete(celorszag=country_autocomplete)
    @app_commands.choices(nyersanyag=RESOURCE_CHOICES)
    @app_commands.describe(
        celorszag="A vevő ország kódja (pl. HUN, GER)",
        nyersanyag="A szállítandó nyersanyag típusa",
        mennyiseg_per_kor="Körönként szállított mennyiség (egység)",
        ar_per_kor="Körönként fizetendő ellenérték",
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

            breakdown = await get_full_resource_breakdown(session, seller.id)
            exportable = breakdown[res_key]["exportable"]
            if mennyiseg_per_kor > exportable:
                return await interaction.response.send_message(
                    f"❌ Nincs ennyi szabad exportkapacitásod! Elérhető: `{exportable:.0f}` egység {meta['short']}.",
                    ephemeral=True,
                )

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
            country.stability = clamp((country.stability or 0.5) - 0.02, 0.0, 1.0)
            await session.commit()

        await interaction.response.send_message(
            f"📜 **{country.name} ({country.tag})** egyoldalúan felmondta a **`#{szerzodes_id}`** számú kereskedelmi szerződést (`-2%` stabilitás)."
        )

    # -----------------------------------------------------------------
    # 7. /trade gm_rebalance — GM piaci sokk / kiigazítás
    # -----------------------------------------------------------------
    @app_commands.command(name="gm_rebalance", description="[GM] Világpiaci készlet és árszint módosítása (pl. válság vagy konjunktúra)")
    @app_commands.choices(nyersanyag=RESOURCE_CHOICES)
    async def gm_rebalance(self, interaction: discord.Interaction, nyersanyag: app_commands.Choice[str], uj_keszlet: float):
        if not _is_gm(interaction):
            return await interaction.response.send_message("❌ Ehhez GM vagy admin jogosultság szükséges.", ephemeral=True)
        if uj_keszlet < 50.0:
            return await interaction.response.send_message("❌ A világpiaci készlet minimum 50.0 lehet.", ephemeral=True)

        async with get_session() as session:
            item = await get_or_create_market_stock(session, nyersanyag.value)
            item.stock = round(uj_keszlet, 1)
            new_spot = calculate_spot_price(nyersanyag.value, item.stock)
            await session.commit()

        await interaction.response.send_message(
            f"🛠️ **[GM]** A(z) **{RESOURCE_META[nyersanyag.value]['name']}** világpiaci készlete `{item.stock:.0f}` egységre módosult (új spot ár: `${new_spot:,.2f}`).",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(TradeCog(bot))
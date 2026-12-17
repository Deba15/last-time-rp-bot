"""
Modifier system for handling active buffs and debuffs.
"""
from enum import Enum
from typing import List, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from database.models import Modifier, Country
from simulation.constants import MODIFIER_LIMITS, MODIFIER_SUM_LIMITS
from simulation.utils import clamp

class ModifierType(str, Enum):
    GROWTH = "GROWTH"
    POPULATION_GROWTH = "POPULATION_GROWTH"
    STABILITY = "STABILITY"
    TAX_EFFICIENCY = "TAX_EFFICIENCY"
    CORRUPTION = "CORRUPTION"
    TECH_RESEARCH = "TECH_RESEARCH"
    SECTOR_BONUS = "SECTOR_BONUS"
    INFRASTRUCTURE = "INFRASTRUCTURE"
    MILITARY = "MILITARY"
    TRADE = "TRADE"

async def get_active_modifiers(country_id: int, modifier_type: ModifierType, session: AsyncSession) -> List[Modifier]:
    """Queries active modifiers of a specific type for a country."""
    stmt = select(Modifier).where(
        Modifier.country_id == country_id,
        Modifier.modifier_type == modifier_type.value,
        Modifier.is_active == True
    )
    result = await session.execute(stmt)
    return list(result.scalars().all())

async def calculate_modifier_sum(country_id: int, modifier_type: ModifierType, session: AsyncSession) -> float:
    """Sums active modifiers of a specific type and clamps the result."""
    modifiers = await get_active_modifiers(country_id, modifier_type, session)
    total = sum(mod.value for mod in modifiers)
    
    limits = MODIFIER_SUM_LIMITS.get(modifier_type.value, (-999.0, 999.0))
    return clamp(total, limits[0], limits[1])

async def add_modifier(
    country_id: int, 
    name: str, 
    modifier_type: ModifierType, 
    value: float, 
    description: str, 
    applied_round: int, 
    expires_round: Optional[int], 
    target_sector: Optional[str], 
    session: AsyncSession
) -> Modifier:
    """Adds a new modifier with validation."""
    limits = MODIFIER_LIMITS.get(modifier_type.value, (-999.0, 999.0))
    clamped_value = clamp(value, limits[0], limits[1])
    
    new_modifier = Modifier(
        country_id=country_id,
        name=name,
        modifier_type=modifier_type.value,
        value=clamped_value,
        description=description,
        applied_round=applied_round,
        expires_round=expires_round,
        target_sector=target_sector,
        is_active=True
    )
    session.add(new_modifier)
    await session.commit()
    await session.refresh(new_modifier)
    return new_modifier

async def remove_modifier(modifier_id: int, session: AsyncSession) -> bool:
    """Removes a modifier by ID."""
    stmt = select(Modifier).where(Modifier.id == modifier_id)
    result = await session.execute(stmt)
    mod = result.scalar_one_or_none()
    
    if mod:
        await session.delete(mod)
        await session.commit()
        return True
    return False

async def expire_modifiers(country_id: int, current_round: int, session: AsyncSession) -> List[Modifier]:
    """Expires modifiers that have reached their expiration round and returns them."""
    stmt = select(Modifier).where(
        Modifier.country_id == country_id,
        Modifier.is_active == True,
        Modifier.expires_round.isnot(None),
        Modifier.expires_round <= current_round
    )
    result = await session.execute(stmt)
    expired = list(result.scalars().all())
    
    for mod in expired:
        mod.is_active = False
        
    if expired:
        await session.flush()
        
    return expired

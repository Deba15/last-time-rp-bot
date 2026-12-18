"""
Utility functions for mathematical operations in the simulation.
"""
import math
from typing import List, Tuple, Dict, Any

def nz(value, default: float) -> float:
    """Alapérték CSAK hiányzó (None) adatnál. A `x or 0.5` a valódi 0-t is 0.5-re cserélné:
    a nullára zuhant stabilitás így egy kör alatt 50%-ra „gyógyult”."""
    return float(default if value is None else value)


def clamp(value: float, min_val: float, max_val: float) -> float:
    """Clamps a value between a minimum and maximum."""
    return max(min_val, min(value, max_val))

def logistic_growth(current: float, capacity: float, rate: float, time: float) -> float:
    """
    Standard logistic growth formula.
    P(t) = K / (1 + ((K - P0) / P0) * e^(-rt))
    """
    if current <= 0 or capacity <= 0:
        return 0.0
    if current >= capacity:
        return 0.0 
    
    exponent = -rate * time
    try:
        growth = capacity / (1 + ((capacity - current) / current) * math.exp(exponent))
        return growth - current
    except OverflowError:
        return 0.0

def diminishing_returns(value: float, soft_cap: float, hard_cap: float) -> float:
    """Applies diminishing returns to a value above a soft cap, asymptoting to a hard cap."""
    if value <= soft_cap:
        return value
    if hard_cap <= soft_cap:
        return soft_cap
    
    excess = value - soft_cap
    return soft_cap + (hard_cap - soft_cap) * (1 - math.exp(-excess / (hard_cap - soft_cap)))

def weighted_average(values_weights: List[Tuple[float, float]]) -> float:
    """Calculates the weighted average of a list of (value, weight) tuples."""
    total_weight = sum(w for v, w in values_weights)
    if total_weight == 0:
        return 0.0
    return sum(v * w for v, w in values_weights) / total_weight

def calculate_terrain_multiplier(provinces: List[Any], bonus_map: Dict[str, float]) -> float:
    """Calculates average terrain multiplier for a list of provinces based on a bonus map."""
    if not provinces:
        return 1.0
    
    total = 0.0
    for prov in provinces:
        terrain = getattr(prov, 'terrain', 'unknown')
        total += bonus_map.get(terrain, 1.0)
    
    return total / len(provinces)

def calculate_resource_total(provinces: List[Any], resource_name: str) -> float:
    """Sums up a specific resource amount from a list of provinces."""
    if not provinces:
        return 0.0
    
    total = 0.0
    for prov in provinces:
        resources = getattr(prov, 'resources', {})
        if isinstance(resources, dict):
            total += resources.get(resource_name, 0.0)
    
    return total

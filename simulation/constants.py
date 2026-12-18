"""
Game constants and configuration values for the simulation engine.
"""

MAX_GROWTH_RATE = 0.06            # felzárkózó, jól kormányzott ország + konjunktúra
MIN_GROWTH_RATE = -0.20
# 1921-es szintre kalibrálva: az USA a potenciálja közelében, a szegény országok 20-50%-on állnak,
# így van hova felzárkózni, és a kormányzás minősége (stabilitás, korrupció, adó) számít.
BASE_PRODUCTIVITY = 300
MAX_PRODUCTIVITY = 6800
OPTIMAL_TAX_RATES = {'free_market': 0.22, 'planned': 0.55, 'hybrid': 0.35}
WORKING_AGE_RATIO = 0.65
DEBT_INTEREST_RATE = 0.03

# Növekedés: évi trend + a potenciáltól való lemaradás arányában plafonos felzárkózás
GROWTH_TREND = 0.010
GROWTH_CATCHUP_MAX = 0.02
GROWTH_MULT_DAMPING = 0.75         # stabilitás/tech/infra szorzó hatásának tompítása
STATE_ENTERPRISE_INCOME_RATIO = 0.015  # állami vállalati bevétel a szektortermelés arányában

SECTOR_DEFINITIONS = {
    'agriculture': {
        'display_name': '🌾 Agriculture',
        'base_output_per_worker': 1000,
        'max_output_per_worker': 25000,
        'terrain_bonus': {'plains': 1.5, 'river': 1.2, 'desert': 0.1},
        'resource_bonus': {'water': 1.2, 'fertilizer': 1.1},
        'tech_sensitivity': 0.3,
        'labor_intensity': 0.8,
        'gdp_weight_developing': 0.35,
        'gdp_weight_developed': 0.02,
        'stability_requirement': 0.2
    },
    'industry': {
        'display_name': '🏭 Industry',
        'base_output_per_worker': 3000,
        'max_output_per_worker': 50000,
        'terrain_bonus': {'plains': 1.2},
        'resource_bonus': {'iron': 1.2, 'coal': 1.1, 'oil': 1.1},
        'tech_sensitivity': 0.6,
        'labor_intensity': 0.6,
        'gdp_weight_developing': 0.20,
        'gdp_weight_developed': 0.20,
        'education_requirement': 0.4
    },
    'energy': {
        'display_name': '⚡ Energy',
        'base_output_per_worker': 5000,
        'max_output_per_worker': 70000,
        'terrain_bonus': {'river': 1.2, 'desert': 1.1},
        'resource_bonus': {'oil': 1.5, 'coal': 1.3, 'uranium': 1.5},
        'tech_sensitivity': 0.7,
        'labor_intensity': 0.3,
        'gdp_weight_developing': 0.10,
        'gdp_weight_developed': 0.08
    },
    'technology': {
        'display_name': '💻 Technology',
        'base_output_per_worker': 8000,
        'max_output_per_worker': 150000,
        'terrain_bonus': {},
        'resource_bonus': {'rare_earth': 1.3},
        'tech_sensitivity': 1.0,
        'labor_intensity': 0.2,
        'gdp_weight_developing': 0.02,
        'gdp_weight_developed': 0.15,
        'education_requirement': 0.8,
        'stability_requirement': 0.5
    },
    'finance': {
        'display_name': '🏦 Finance',
        'base_output_per_worker': 10000,
        'max_output_per_worker': 200000,
        'terrain_bonus': {'urban': 1.5},
        'resource_bonus': {'gold': 1.1},
        'tech_sensitivity': 0.5,
        'labor_intensity': 0.2,
        'gdp_weight_developing': 0.03,
        'gdp_weight_developed': 0.15,
        'education_requirement': 0.7,
        'stability_requirement': 0.7
    },
    'military_industry': {
        'display_name': '⚔️ Military Industry',
        'base_output_per_worker': 4000,
        'max_output_per_worker': 60000,
        'terrain_bonus': {},
        'resource_bonus': {'iron': 1.1, 'oil': 1.1, 'tungsten': 1.2},
        'tech_sensitivity': 0.8,
        'labor_intensity': 0.5,
        'gdp_weight_developing': 0.05,
        'gdp_weight_developed': 0.05
    },
    'services': {
        'display_name': '🛒 Services',
        'base_output_per_worker': 2000,
        'max_output_per_worker': 60000,
        'terrain_bonus': {'urban': 1.3},
        'resource_bonus': {},
        'tech_sensitivity': 0.4,
        'labor_intensity': 0.7,
        'gdp_weight_developing': 0.20,
        'gdp_weight_developed': 0.33,
        'education_requirement': 0.5
    },
    'mining': {
        'display_name': '⛏️ Mining',
        'base_output_per_worker': 2000,
        'max_output_per_worker': 40000,
        'terrain_bonus': {'mountain': 1.5, 'hills': 1.2},
        'resource_bonus': {'iron': 1.3, 'coal': 1.3, 'gold': 1.5, 'diamonds': 1.5},
        'tech_sensitivity': 0.4,
        'labor_intensity': 0.8,
        'gdp_weight_developing': 0.05,
        'gdp_weight_developed': 0.02
    }
}

STATE_CATEGORY_BASE_POPULATION = {
    'megalopolis': 15_000_000,
    'metropolis': 8_000_000,
    'large_city': 5_000_000,
    'city': 1_500_000,
    'large_town': 500_000,
    'town': 200_000,
    'large_island': 150_000,
    'small_island': 30_000,
    'tiny_island': 5_000,
    'pastoral': 100_000,
    'rural': 50_000,
    'enclave': 25_000,
    'wasteland': 2_000,
    '': 250_000,
}

STATE_CATEGORY_DEVELOPMENT = {
    'megalopolis': 9.0,
    'metropolis': 8.0,
    'large_city': 7.0,
    'city': 5.5,
    'large_town': 4.0,
    'town': 3.0,
    'large_island': 3.5,
    'small_island': 2.0,
    'tiny_island': 1.0,
    'pastoral': 2.0,
    'rural': 1.5,
    'enclave': 3.0,
    'wasteland': 0.5,
    '': 2.5,
}

TERRAIN_CAPACITY_MULTIPLIER = {
    'plains': 1.2,
    'forest': 0.9,
    'hills': 0.7,
    'mountain': 0.3,
    'desert': 0.2,
    'jungle': 0.5,
    'marsh': 0.4,
    'urban': 2.0,
    'lakes': 0.0,
    'unknown': 0.5
}

MODIFIER_LIMITS = {
    'GROWTH': (-0.05, 0.05),
    'POPULATION_GROWTH': (-0.02, 0.02),
    'STABILITY': (-0.2, 0.2),
    'TAX_EFFICIENCY': (-0.3, 0.3),
    'CORRUPTION': (-0.3, 0.3),
    'TECH_RESEARCH': (-0.5, 0.5),
    'SECTOR_BONUS': (-0.3, 0.3),
    'INFRASTRUCTURE': (-2.0, 2.0),
    'MILITARY': (-0.5, 0.5),
    'TRADE': (-0.4, 0.4)
}

MODIFIER_SUM_LIMITS = {
    'GROWTH': (-0.15, 0.15),
    'POPULATION_GROWTH': (-0.05, 0.05),
    'STABILITY': (-0.5, 0.5),
    'TAX_EFFICIENCY': (-0.5, 0.5),
    'CORRUPTION': (-0.5, 0.5),
    'TECH_RESEARCH': (-1.0, 1.0),
    'SECTOR_BONUS': (-0.6, 0.6),
    'INFRASTRUCTURE': (-5.0, 5.0),
    'MILITARY': (-1.0, 1.0),
    'TRADE': (-1.0, 1.0)
}

ECONOMIC_SYSTEM_MULTIPLIERS = {
    'free_market': 1.2,
    'planned': 0.8,
    'hybrid': 1.0
}

AUTOMATIC_EVENT_THRESHOLDS = {
    'revolution': {'stability_less_than': 0.15},
    'capital_flight': {'stability_less_than': 0.25, 'system': 'free_market'},
    'economic_crisis': {'growth_less_than': -0.10},
    'famine': {'agriculture_ratio_less_than': 0.05}
}
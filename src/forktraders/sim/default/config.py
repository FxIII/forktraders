"""Configuration for the default ForkTraders simulation profile.

Read exclusively by factories inside ``forktraders.sim.default``.
Environment variables use the ``ST_SIM_DEFAULT__`` prefix.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class DefaultSimSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="ST_SIM_DEFAULT__",
        env_file=".env",
        extra="ignore",
    )

    # Universe generation
    sector_symbol: str = "X1"
    starter_system_count: int = Field(default=6, ge=2)
    uncharted_system_count: int = Field(default=1, ge=1)
    default_modifications_fee: int = Field(default=100, ge=0)

    # Onboarding
    starting_credits: int = Field(default=175_000, ge=0)
    grant_initial_contract: bool = True
    initial_faction_reputation: int = 0
    initial_contract_units: int = Field(default=60, ge=1)
    initial_contract_on_accepted: int = Field(default=10_000, ge=0)
    initial_contract_on_fulfilled: int = Field(default=40_000, ge=0)
    initial_contract_accept_hours: int = Field(default=24, ge=1)
    initial_contract_deadline_days: int = Field(default=7, ge=1)

    # Navigation, warp, jump, and component wear
    nav_min_transit_seconds: int = Field(default=1, ge=1)
    nav_base_speed_factor: float = Field(default=1.0, gt=0.0)
    nav_duration_scale: float = Field(default=15.0, gt=0.0)
    nav_base_fuel_per_distance: float = Field(default=1.0, ge=0.0)
    nav_min_condition_speed_factor: float = Field(default=0.25, gt=0.0, le=1.0)

    nav_drift_speed_multiplier: float = Field(default=0.25, gt=0.0)
    nav_stealth_speed_multiplier: float = Field(default=0.5, gt=0.0)
    nav_cruise_speed_multiplier: float = Field(default=1.0, gt=0.0)
    nav_burn_speed_multiplier: float = Field(default=2.0, gt=0.0)

    nav_drift_fuel_multiplier: float = Field(default=0.1, ge=0.0)
    nav_stealth_fuel_multiplier: float = Field(default=1.0, ge=0.0)
    nav_cruise_fuel_multiplier: float = Field(default=1.0, ge=0.0)
    nav_burn_fuel_multiplier: float = Field(default=2.0, ge=0.0)

    nav_base_wear_per_distance: float = Field(default=0.0001, ge=0.0)
    nav_drift_wear_multiplier: float = Field(default=0.5, ge=0.0)
    nav_stealth_wear_multiplier: float = Field(default=1.0, ge=0.0)
    nav_cruise_wear_multiplier: float = Field(default=1.0, ge=0.0)
    nav_burn_wear_multiplier: float = Field(default=2.0, ge=0.0)
    nav_condition_event_threshold: float = Field(default=0.35, ge=0.0, le=1.0)

    warp_duration_scale: float = Field(default=20.0, gt=0.0)
    warp_fuel_multiplier: float = Field(default=1.0, ge=0.0)

    jump_min_cooldown_seconds: int = Field(default=10, ge=0)
    jump_base_cooldown_seconds: int = Field(default=60, ge=0)
    jump_cooldown_per_distance: float = Field(default=0.5, ge=0.0)
    jump_wear_base: float = Field(default=0.005, ge=0.0)

    # Market simulation
    market_supply_scarce_multiplier: float = Field(default=1.45, gt=0.0)
    market_supply_limited_multiplier: float = Field(default=1.20, gt=0.0)
    market_supply_moderate_multiplier: float = Field(default=1.00, gt=0.0)
    market_supply_high_multiplier: float = Field(default=0.85, gt=0.0)
    market_supply_abundant_multiplier: float = Field(default=0.70, gt=0.0)

    market_export_price_bias: float = Field(default=0.90, gt=0.0)
    market_import_price_bias: float = Field(default=1.10, gt=0.0)
    market_exchange_price_bias: float = Field(default=1.00, gt=0.0)

    market_spread_ratio: float = Field(default=0.10, ge=0.0, lt=1.0)
    market_trade_price_impact: float = Field(default=0.08, ge=0.0, le=1.0)
    market_max_trade_impact: float = Field(default=0.35, ge=0.0, le=2.0)
    market_supply_shift_volume_ratio: float = Field(default=0.75, gt=0.0)

    market_evolution_interval_seconds: float = Field(default=300.0, gt=0.0)
    market_price_reversion_rate: float = Field(default=0.35, gt=0.0, le=1.0)
    market_construction_demand_multiplier: float = Field(default=1.25, ge=1.0)
    market_supply_chain_bonus: float = Field(default=0.08, ge=0.0, le=0.5)
    market_min_price: int = Field(default=1, ge=1)
    market_max_price_multiplier: float = Field(default=4.0, gt=1.0)
    market_min_price_multiplier: float = Field(default=0.25, gt=0.0, le=1.0)

    # Shipyard simulation
    shipyard_supply_scarce_multiplier: float = Field(default=1.25, gt=0.0)
    shipyard_supply_limited_multiplier: float = Field(default=1.12, gt=0.0)
    shipyard_supply_moderate_multiplier: float = Field(default=1.00, gt=0.0)
    shipyard_supply_high_multiplier: float = Field(default=0.92, gt=0.0)
    shipyard_supply_abundant_multiplier: float = Field(default=0.85, gt=0.0)

    shipyard_repair_base_cost: float = Field(default=2_000.0, ge=0.0)
    shipyard_repair_integrity_loss_ratio: float = Field(default=0.10, ge=0.0, le=1.0)
    shipyard_min_integrity: float = Field(default=0.10, ge=0.0, le=1.0)
    shipyard_repair_abundant_parts_multiplier: float = Field(default=0.80, gt=0.0)
    shipyard_repair_high_parts_multiplier: float = Field(default=0.90, gt=0.0)
    shipyard_repair_limited_parts_multiplier: float = Field(default=1.15, gt=0.0)
    shipyard_repair_scarce_parts_multiplier: float = Field(default=1.35, gt=0.0)
    shipyard_repair_no_parts_multiplier: float = Field(default=1.10, gt=0.0)

    shipyard_scrap_value_ratio: float = Field(default=0.40, gt=0.0, le=1.0)
    shipyard_scrap_min_price: int = Field(default=500, ge=1)
    shipyard_scrap_high_demand_multiplier: float = Field(default=1.20, gt=0.0)
    shipyard_scrap_low_demand_multiplier: float = Field(default=0.85, gt=0.0)

    shipyard_evolution_interval_seconds: float = Field(default=600.0, gt=0.0)
    shipyard_price_reversion_rate: float = Field(default=0.30, gt=0.0, le=1.0)

    # Extraction, survey, siphon, and refinement
    cooldown_power_scale: float = Field(default=30.0, gt=0.0)
    cooldown_min_seconds: int = Field(default=5, ge=1)

    survey_base_cooldown_seconds: int = Field(default=60, ge=1)
    survey_expiration_seconds: int = Field(default=1800, ge=60)
    survey_small_max_extractions: int = Field(default=4, ge=1)
    survey_moderate_max_extractions: int = Field(default=8, ge=1)
    survey_large_max_extractions: int = Field(default=12, ge=1)
    survey_max_count: int = Field(default=3, ge=1)
    survey_wear_base: float = Field(default=0.002, ge=0.0)

    extract_base_cooldown_seconds: int = Field(default=80, ge=1)
    extract_base_min_yield: int = Field(default=2, ge=1)
    extract_base_max_yield: int = Field(default=5, ge=1)
    extract_survey_yield_bonus: int = Field(default=3, ge=0)
    extract_mineral_processor_multiplier: float = Field(default=1.25, gt=0.0)
    extract_stripped_yield_multiplier: float = Field(default=0.25, gt=0.0, le=1.0)
    extract_stripped_probability: float = Field(default=0.02, ge=0.0, le=1.0)
    extract_unstable_probability: float = Field(default=0.01, ge=0.0, le=1.0)
    extract_wear_base: float = Field(default=0.005, ge=0.0)

    siphon_base_cooldown_seconds: int = Field(default=70, ge=1)
    siphon_base_min_yield: int = Field(default=3, ge=1)
    siphon_base_max_yield: int = Field(default=6, ge=1)
    siphon_gas_processor_multiplier: float = Field(default=1.25, gt=0.0)
    siphon_wear_base: float = Field(default=0.004, ge=0.0)

    refine_base_cooldown_seconds: int = Field(default=60, ge=1)
    refine_ore_input_per_batch: int = Field(default=3, ge=1)
    refine_ore_output_per_batch: int = Field(default=1, ge=1)
    refine_fuel_input_per_batch: int = Field(default=3, ge=1)
    refine_fuel_output_per_batch: int = Field(default=2, ge=1)
    refine_max_batches_per_action: int = Field(default=10, ge=1)
    refine_wear_base: float = Field(default=0.003, ge=0.0)

    # Exploration, scan, and chart
    scan_system_base_distance: int = Field(default=500, ge=1)
    scan_system_distance_per_strength: int = Field(default=500, ge=0)
    scan_system_base_cooldown_seconds: int = Field(default=40, ge=1)
    scan_waypoint_base_distance: int = Field(default=100, ge=1)
    scan_waypoint_distance_per_strength: int = Field(default=100, ge=0)
    scan_waypoint_base_cooldown_seconds: int = Field(default=30, ge=1)
    scan_ship_base_distance: int = Field(default=50, ge=1)
    scan_ship_distance_per_strength: int = Field(default=50, ge=0)
    scan_ship_base_cooldown_seconds: int = Field(default=20, ge=1)
    scan_stealth_range_multiplier: float = Field(default=0.25, gt=0.0, le=1.0)

    chart_base_reward: int = Field(default=1_000, ge=0)
    chart_reward_per_trait: int = Field(default=150, ge=0)
    chart_rare_trait_bonus: int = Field(default=500, ge=0)
    chart_min_reward: int = Field(default=500, ge=0)

    # Contracts and faction reputation
    contract_base_units: int = Field(default=60, ge=1)
    contract_min_units: int = Field(default=20, ge=1)
    contract_max_units: int = Field(default=500, ge=1)
    contract_units_per_reputation: float = Field(default=0.5, ge=0.0)
    contract_reward_multiplier: float = Field(default=2.0, gt=0.0)
    contract_on_accepted_ratio: float = Field(default=0.20, ge=0.0, le=1.0)
    contract_reputation_reward_bonus_per_point: float = Field(default=0.005, ge=0.0)
    contract_max_reputation_bonus: float = Field(default=0.75, ge=0.0)
    contract_min_total_payment: int = Field(default=25_000, ge=1)
    contract_accept_hours: int = Field(default=24, ge=1)
    contract_base_deadline_days: int = Field(default=7, ge=1)
    contract_deadline_days_per_100_units: float = Field(default=1.0, ge=0.0)
    contract_fulfill_reputation_gain: int = Field(default=10, ge=0)
    contract_early_fulfill_reputation_bonus: int = Field(default=5, ge=0)
    contract_late_fulfill_reputation_penalty: int = Field(default=2, ge=0)
    contract_min_reputation: int = -100
    contract_max_reputation: int = 1000

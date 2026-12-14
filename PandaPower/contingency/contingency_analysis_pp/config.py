from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any

DEFAULT_GEN_SCALE = {
    "wind": {"summer": 1.0, "winter": 1.0},
    "solar": {"summer": 0.5, "winter": 0.20},
    "HMKE": {"summer": 0.1, "winter": 0.20},
    "MEKH_0_5_TO_5": {"summer": 0.2, "winter": 0.30},
    "MEKH_ABOVE_5": {"summer": 0.3, "winter": 0.30},
    "BTM_MV": {"summer": 0.4, "winter": 0.3},
    "DISTRIBUTED_22KV": {"summer": 0.5, "winter": 0.3},
    "battery": {"summer": 0.0, "winter": 0.0},
}
DEFAULT_LOAD_SCALE = {"summer": {"P": 1.0, "Q": 1.0}, "winter": {"P": 1.0, "Q": 1.0}}

@dataclass(slots=True)
class StudyConfig:
    """Numerical limits, dispatch and separate outage/monitoring policies."""
    max_loading_percent: float = 100.0
    voltage_change_limit_pu: float = 0.02
    min_voltage_pu: float | None = None
    max_voltage_pu: float | None = None
    voltage_limits_min_kv: float | None = 36.0
    capacity_tolerance_mw: float = 1.0
    violation_change_threshold_percent: float = 0.5
    # Incremental policy: same outage, with vs without project.
    project_impact_filter_enabled: bool = True
    project_loading_tolerance_pp: float = 0.5
    project_voltage_tolerance_pu: float = 0.001
    # Optional monitoring whitelist, independent of outage selection.
    # None monitors every supported element, subject to existing exclusions.
    monitored_elements: set | None = None
    scale_existing_generators: bool = True
    default_generator_scale: float | None = None
    generator_scaling_basis: str = "installed"
    generator_rating_columns: tuple[str, ...] = (
        "installed_capacity_mw", "installed_p_mw", "p_installed_mw", "rated_power_mw", "rated_p_mw",
        "p_rated_mw", "p_nom_mw", "pn_mw", "max_p_mw",
    )
    zero_battery_disconnect_gen: bool = True
    load_scales: dict = field(default_factory=lambda: {k: dict(v) for k,v in DEFAULT_LOAD_SCALE.items()})
    generator_scales: dict = field(default_factory=lambda: {k: dict(v) for k,v in DEFAULT_GEN_SCALE.items()})
    power_flow_options: dict[str, Any] = field(default_factory=lambda: {
        "algorithm": "nr", "calculate_voltage_angles": True, "enforce_q_lims": True,
        "max_iteration": 50, "tolerance_mva": 1e-8,
    })
    outage_scope: str = "extended"
    scope_dso_min_kv: float = 100.0
    scope_tso_min_kv: float = 200.0
    scope_max_other_lines: int = 3
    scope_max_depth: int | None = None
    scope_include_target_equipment: bool = False

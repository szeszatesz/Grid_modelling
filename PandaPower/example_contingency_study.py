"""Adapt paths and element names, then run from the PandaPower directory."""
from pp_builder.network_builder import NetworkBuilder
from contingency.contingency_analysis_pp import (
    ContingencyStudy, StudyConfig, ElementRef,
    add_busbar_to_line, modify_elements, switch_off, switch_on, delete_busbars
)
from pandapower import to_excel_with_names
import datetime

timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

builder = NetworkBuilder()
net = builder.load("PandaPower/models/model_20261123_143227.json")

# Generic edits before the study (examples; uncomment and adapt):
# modify_elements(net, "line", "LINE_A", max_i_ka=1.50)
# modify_elements(net, "load", {"name": ["LOAD_A", "LOAD_B"]}, scaling=0.95)
# switch_off(net, "trafo", "TRAFO_1")
# switch_on(net, "trafo", "TRAFO_1")
# new_bus, line_1, line_2 = add_busbar_to_line(net, "LINE_A", 0.35, name="NEW 132 kV BUS")

"""modify_elements(net, "line", "LINE_A", max_i_ka=1.5)

modify_elements(
    net,
    "bus",
    "vn_kv >= 220 and in_service",
    max_vm_pu=1.08,
    allow_new_columns=True,
)

switch_off(net, "line", [10, 11])
switch_on(net, "line", [10, 11])

delete_busbars(net, {"name": "BUS_TO_REMOVE"})

new_bus, line_1, line_2 = add_busbar_to_line(
    net,
    "LINE_A",
    0.35,
    name="NEW 132 kV BUS",
)

new_bus, line_1, line_2 = add_busbar_to_line(
    net,
    "LINE_B",
    12.5,
    position_unit="km",
)"""

delete_busbars(net, {"name": "MESZGM11    11.000"})





study = ContingencyStudy(
    net=net,
    target_bus="CSEG GY1    120.00",  # exact name, bus index, mapping or query examples: CSEG GY1    120.00, CEGL GY1    120.00, SZHO B      400.00
    technologies=[
        {"name": "WIND_NEW", "technology": "wind", "P_MW": 500.0},
        {"name": "BATTERY_NEW", "technology": "battery", "P_MW": 20.0},
    ],
    ignored_elements=set(),        # ElementRef("line", 123)},
    config=StudyConfig(
        max_loading_percent=100.0,
        voltage_change_limit_pu=0.02,
        min_voltage_pu=0.90,
        max_voltage_pu=1.10,
        voltage_limits_min_kv=36.0,
        capacity_tolerance_mw=1.0,            
        scale_existing_generators=True,
        generator_scaling_basis = "installed",  # or "setpoint" MW basis
        load_scales = {
            "summer": {"P": 0.8, "Q": 0.8},   
            "winter": {"P": 1.0, "Q": 1.0},
        },
        generator_scales = {
            "wind": {"summer": 1.0, "winter": 1.0},
            "solar": {"summer": 0.5, "winter": 0.20},      # only for solar rows without a portfolio
            "HMKE": {"summer": 0.8, "winter": 0.20},
            "MEKH_0_5_TO_5": {"summer": 0.8, "winter": 0.30},
            "MEKH_ABOVE_5": {"summer": 0.9, "winter": 0.30},
            "BTM_MV": {"summer": 0.7, "winter": 0.3},
            "DISTRIBUTED_22KV": {"summer": 0.8, "winter": 0.3},
            "battery": {"summer": 0, "winter": 0.0},   
        },
        power_flow_options={
            "algorithm": "nr",
            "calculate_voltage_angles": False,
            "enforce_q_lims": True,
            "distributed_slack": True,
            "max_iteration": 50,
            "tolerance_mva": 1e-8,
        },
        violation_change_threshold_percent=2.0,  # Existing relative outage-change rule
        project_impact_filter_enabled=True,
        project_loading_tolerance_pp=0.5,        # Loading percentage points
        project_voltage_tolerance_pu=0.001,      # Voltage worsening
    ),
)

results = study.run(seasons=("summer", "winter"),
                    output_dir="PandaPower/contingency/results")
for season, data in results.items():
    print(season, data["max_capacity_mw"], data["report"])

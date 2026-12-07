from pathlib import Path
from pp_builder import NetworkBuilder, LoadFlowRunner
from pp_builder.config import DEFAULT_LOAD_SCALING, RATING_SEASON_SUMMER, RATING_SEASON_WINTER
from pp_builder.network_topology import report_islands
from pp_builder.network_visualiser import draw_network
from pandapower import to_excel, to_excel_with_names
from pandapower.diagnostic.diagnostic_helpers import diagnostic
from pandapower.diagnostic.diagnostic_functions import MultipleVoltageControllingElementsPerBus
from pandapower.plotting.plotly import simple_plotly, vlevel_plotly, pf_res_plotly
from plotly_vlevel_fix import vlevel_plotly_fixed
import datetime


# ── 1. Build the network ──────────────────────────────────────────────────────
builder = NetworkBuilder()
building = False
if building:
    net = builder.build(
        excel_path="PandaPower/input_data/2034sn_fp1_tv1_3_none-torf_de_all_v22_celallapot_zarlat_summer_small_load_increase.xlsx",
        MEKH_excel_path="PandaPower/input_data/2026-10-30_RES_above_500kW_production_projects.xlsx",
        HMKE_excel_path="PandaPower/input_data/HMKE_2025_Statisztika.xlsx",
        bus_geo_xlsx="PandaPower/input_data/Geo_Coordinates.xlsx",
        line_geo_csvs=["PandaPower/input_data/GRIDMODELL/400kV_pont.csv"],
        season=RATING_SEASON_SUMMER,
        output_dir="/home/attilas/Grid_modelling/PandaPower/models",
        f_hz=50.0,
        sn_mva=100.0,
        target_load_mw=6400.0,  # Scale all loads to this total MW value
        battery_mode=-1,  # Battery mode: -1 = charging (load), 0 = idle, +1 = discharging (production)
    )
else:
    net = builder.load("PandaPower/models/model_20261123_170231.json")

    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

diagnose = False
if diagnose:
    checker = MultipleVoltageControllingElementsPerBus()
    print(f"Following buses have multiple controlling elements {checker.diagnostic(net)}")

    # ── 2. Topology health-check ──────────────────────────────────────────────────
    report_islands(net)

    diagnostic(net)



# ── 4. Summer load flow ───────────────────────────────────────────────────────
exe_lf = False
if exe_lf:
    runner = LoadFlowRunner(net)
    ok = runner.run(
        season=RATING_SEASON_SUMMER,
        
        # per-technology generator overrides (optional):
        tech_gen_overrides={"WINDONSHORE": 1, "SOLARPHOTOVO": 1, "BATTERYSTRG": 1.00},
        enforce_q_lims=True,
        calculate_voltage_angles=False,
        distributed_slack=True,        
    )
    if ok:
        runner.print_summary()
        overloads = runner.overloaded_lines(threshold_pu=1.1)
        print(f"Overloaded lines:\n{overloads.to_string(index=False)}")
        to_excel_with_names(net, filename=f"PandaPower/models/modelwithLF_{timestamp}.xlsx", include_empty_tables=False)

    """ok = runner.run(
        season=RATING_SEASON_WINTER,
        load_scale=0.90,
    )
    if ok:
        runner.print_summary()
        to_excel(net, filename=f"PandaPower/models/modelwithLF_{timestamp}.xlsx", include_results=True, include_empty_tables=False)"""

# ── 3. Draw the network ───────────────────────────────────────────────────────

#draw_network(net, output_path="network_bus_cord.png", show_labels=True)
#simple_plotly(net,filename=f"PandaPower/models/network_simple_plotly_{timestamp}.html")
#vlevel_plotly_fixed(net, filename=f"PandaPower/models/network_vlevel_plotly_{timestamp}.html", auto_open=False, bus_size=10, line_width=1, respect_switches=False, zoomlevel=8, use_line_geo=False, on_map=False, map_style='basic', projection='23700')
output_file = Path(
    f"PandaPower/models/network_vlevel_plotly_{timestamp}.html"
)
output_file.parent.mkdir(parents=True, exist_ok=True)

fig = vlevel_plotly_fixed(
    net,
    min_vn_kv=132.0,
    filename=str(output_file),
    auto_open=False,
    bus_size=10,
    line_width=1,
    respect_switches=False,
    zoomlevel=8,
    use_line_geo=False,
    on_map=False,
    map_style="basic",
    projection="23700",
)

#pf_res_plotly(net, filename=f"PandaPower/models/network_vlevel_plotly_{timestamp}.html", auto_open=False, bus_size=10, line_width=1, zoomlevel=8, use_line_geo=False, on_map=True, map_style='basic')

# --- 4. Print summary of the network ---
print_summary = False
if print_summary:
    from model_power_summary import print_model_powers

    summary = print_model_powers(
        "/home/attilas/Grid_modelling/PandaPower/models/model_20261111_162703.json",
        output_dir="PandaPower/models/results",
    )

    print(summary["totals"])
    print(summary["battery_by_state"])
    print(summary["battery_by_source"])
    print(summary["sgen_by_technology_source"])
    print(summary["gen_by_technology_source"])
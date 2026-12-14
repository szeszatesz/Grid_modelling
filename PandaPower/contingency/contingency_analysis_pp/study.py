from __future__ import annotations
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
import pandapower as pp
from .config import StudyConfig
from .selectors import resolve_one
from .models import Outage, ElementRef
from .engine import run_contingencies
from .violations import check_violations
from .capacity import find_max_capacity_detailed, _inject, _drop_sgens
from .reporting import write_report
from .topology import get_contingency_scope
from .scaling import apply_generator_scaling, battery_mask, seasonal_factor, validate_factor, attach_actual_results
from model_power_summary import collect_model_power_tables


class ContingencyStudy:
    """Seasonal N-1 study with a per-season no-project reference cache.

    Outage discovery does not restrict monitoring. The default monitors all
    supported branches and eligible buses, subject to explicit exclusions.
    """
    def __init__(self,net,target_bus,technologies,*,outage_elements=None,ignored_elements=None,config=None):
        self.net=net
        self.target_bus_selector=deepcopy(target_bus)
        self.target_bus=resolve_one(net,"bus",target_bus)
        self.technologies=deepcopy(technologies)
        self.ignored_elements=set(ignored_elements or ())
        self.config=config or StudyConfig()
        self.outage_elements_were_explicit=outage_elements is not None
        self.scope=None
        if outage_elements is None:
            c=self.config
            self.scope=get_contingency_scope(net,self.target_bus,ignored=self.ignored_elements,mode=c.outage_scope,
                dso_min_kv=c.scope_dso_min_kv,tso_min_kv=c.scope_tso_min_kv,
                max_other_lines=c.scope_max_other_lines,max_depth=c.scope_max_depth,
                include_target_equipment=c.scope_include_target_equipment)
            self.outages=self.scope.outages()
        else:
            self.outages=list(outage_elements)
        self.reference_results_by_season={}

    def parameters(self):
        return dict(class_name=type(self).__name__,target_bus_selector=self.target_bus_selector,
            target_bus_index=self.target_bus,target_bus_name=self.net.bus.at[self.target_bus,"name"],
            technologies=deepcopy(self.technologies),outage_elements_were_explicit=self.outage_elements_were_explicit,
            outages=[asdict(o) for o in self.outages],
            ignored_elements=[asdict(r) for r in sorted(self.ignored_elements,key=lambda r:(r.element_type,str(r.index)))],
            config=asdict(self.config),scope_notes=list(self.scope.notes) if self.scope else [])

    def _scaling_rules(self):
        rules=deepcopy(self.config.generator_scales)
        if self.config.default_generator_scale is not None:
            factor=validate_factor(self.config.default_generator_scale)
            rules["default"]={season:factor for season in self.config.load_scales}
        return rules

    def _generator_scale(self,value,season):
        return seasonal_factor(value,season,self._scaling_rules())

    def _set_existing_generator_scales(self,season):
        self.scaling_audit=None
        if self.config.scale_existing_generators:
            self.scaling_audit=apply_generator_scaling(self.net,season,self._scaling_rules(),
                basis=self.config.generator_scaling_basis,rating_columns=self.config.generator_rating_columns,
                zero_battery_disconnect_gen=self.config.zero_battery_disconnect_gen)

    def _set_season(self,season):
        if season not in self.config.load_scales: raise KeyError(f"Unknown season {season!r}")
        if not hasattr(self,"_season_baseline"):
            self._season_baseline={name:self.net[name].copy(deep=True)
                for name in ("load","line","gen","sgen","storage") if name in self.net}
        for name,frame in self._season_baseline.items(): self.net[name]=frame.copy(deep=True)
        load=self.config.load_scales[season]
        p,q=validate_factor(load["P"]),validate_factor(load["Q"])
        ordinary=~battery_mask(self.net.load,"load")
        self.net.load.loc[ordinary,"p_mw"]*=p
        self.net.load.loc[ordinary,"q_mvar"]*=q
        self._set_existing_generator_scales(season)
        self.net["converged"]=False
        column=f"max_i_ka_{season}"
        if column in self.net.line: self.net.line.loc[:,"max_i_ka"]=self.net.line[column]

    def _check(self,results,reference_results=None):
        c=self.config
        return check_violations(results,max_loading_percent=c.max_loading_percent,
            voltage_change_limit_pu=c.voltage_change_limit_pu,min_voltage_pu=c.min_voltage_pu,max_voltage_pu=c.max_voltage_pu,
            ignored_elements=self.ignored_elements,bus_nominal_kv=self.net.bus.vn_kv.to_dict(),
            voltage_limits_min_kv=c.voltage_limits_min_kv,significance_threshold_percent=c.violation_change_threshold_percent,
            monitored_elements=c.monitored_elements,
            reference_results=reference_results if c.project_impact_filter_enabled else None,
            project_loading_tolerance_pp=c.project_loading_tolerance_pp,project_voltage_tolerance_pu=c.project_voltage_tolerance_pu)

    def run(self,seasons=("summer","winter"),output_dir="results"):
        output=Path(output_dir);output.mkdir(parents=True,exist_ok=True)
        originals={name:self.net[name].copy(deep=True) for name in ("load","line","gen","sgen","storage") if name in self.net}
        self._season_baseline=originals
        # Never reuse references from an earlier run: model/options may have changed.
        self.reference_results_by_season={}
        study_results={}
        primary_error=None
        try:
            for season in seasons:
                self._set_season(season)
                c=self.config
                search=find_max_capacity_detailed(self.net,self.target_bus,self.technologies,self.outages,
                    season=season,generator_scales=self._scaling_rules(),power_flow_options=c.power_flow_options,
                    tolerance_mw=c.capacity_tolerance_mw,max_loading_percent=c.max_loading_percent,
                    voltage_change_limit_pu=c.voltage_change_limit_pu,min_voltage_pu=c.min_voltage_pu,max_voltage_pu=c.max_voltage_pu,
                    ignored_elements=self.ignored_elements,bus_nominal_kv=self.net.bus.vn_kv.to_dict(),
                    voltage_limits_min_kv=c.voltage_limits_min_kv,significance_threshold_percent=c.violation_change_threshold_percent,
                    monitored_elements=c.monitored_elements,project_impact_filter_enabled=c.project_impact_filter_enabled,
                    project_loading_tolerance_pp=c.project_loading_tolerance_pp,project_voltage_tolerance_pu=c.project_voltage_tolerance_pu)
                self.reference_results_by_season[season]=search.reference_results
                results,violations=search.results,search.violations
                background_error=None
                try:
                    pp.runpp(self.net,**c.power_flow_options)
                    background_converged=bool(self.net.get("converged",False))
                except Exception as exc:
                    background_converged=False;self.net["converged"]=False
                    background_error=f"{type(exc).__name__}: {exc}"
                self.scaling_audit=attach_actual_results(self.net,self.scaling_audit,converged=background_converged)
                stamp=datetime.now().strftime("%Y%m%d_%H%M%S")
                target_name=str(self.net.bus.at[self.target_bus,"name"]).strip().replace(" ","_")
                report=output/f"{stamp}_contingency_{target_name}_{season}.xlsx"
                write_report(report,self.net,results,violations,
                    metadata=dict(season=season,target_bus=self.target_bus,target_name=self.net.bus.at[self.target_bus,"name"],
                        max_capacity_mw=search.best_mw,requested_capacity_mw=search.original_mw,contingency_count=len(self.outages),
                        violations_total=len(violations),violations_blocking_capacity=sum(v.significant for v in violations),
                        project_loading_tolerance_pp=c.project_loading_tolerance_pp,project_voltage_tolerance_pu=c.project_voltage_tolerance_pu,
                        grid_snapshot="scaled background N-0; candidate excluded",
                        grid_operational_mode="results" if background_converged else "setpoints",
                        grid_power_flow_converged=background_converged,grid_power_flow_error=background_error),
                    study_parameters=self.parameters(),scaling_audit=self.scaling_audit,
                    grid_power_tables=collect_model_power_tables(self.net,operational="results" if background_converged else "setpoints"),
                    capacity_search=search,scope_table=None if self.scope is None else self.scope.table,
                    violation_change_threshold_percent=c.violation_change_threshold_percent)
                study_results[season]=dict(max_capacity_mw=search.best_mw,results=results,violations=violations,report=report,
                    scaling_audit=self.scaling_audit,capacity_search=search,reference_results=search.reference_results,
                    background_violations=search.background_violations,capacity_status=search.status)
        except BaseException as exc:
            primary_error=exc
            raise
        finally:
            for name,frame in originals.items():self.net[name]=frame
            del self._season_baseline
            self.net["converged"]=False
            if primary_error is not None:
                for name in list(self.net):
                    if name.startswith("res_") and hasattr(self.net[name],"iloc"):
                        self.net[name]=self.net[name].iloc[0:0].copy()
            else:
                try:
                    pp.runpp(self.net,**self.config.power_flow_options)
                except Exception as exc:
                    import warnings
                    self.net["converged"]=False
                    for name in list(self.net):
                        if name.startswith("res_") and hasattr(self.net[name],"iloc"):
                            self.net[name]=self.net[name].iloc[0:0].copy()
                    self.restoration_error=f"{type(exc).__name__}: {exc}"
                    warnings.warn("Study completed and original input tables were restored, but their power flow failed: "+
                        self.restoration_error,RuntimeWarning,stacklevel=2)
        return study_results

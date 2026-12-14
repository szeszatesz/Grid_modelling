from __future__ import annotations
from dataclasses import dataclass, field
import math
import pandapower as pp
from .models import ContingencyResult, Outage, ElementRef
from .engine import run_contingencies
from .scaling import seasonal_factor
from .violations import check_violations, significant_only, reference_map, case_key


def _drop_sgens(net, indices):
    net.sgen.drop(index=indices, errors="ignore", inplace=True)
    if "res_sgen" in net:
        net.res_sgen.drop(index=indices, errors="ignore", inplace=True)


def _inject(net, bus, technologies, scale, season, generator_scales):
    created = []
    try:
        for tech in technologies:
            technology = str(tech.get("technology", "wind"))
            seasonal = seasonal_factor(technology, season, generator_scales)
            p = float(tech["P_MW"]) * scale * seasonal
            q = float(tech.get("Q_MVAr", 0.0)) * scale * abs(seasonal)
            idx = pp.create_sgen(net, bus=bus, p_mw=p, q_mvar=q, name=tech["name"],
                min_q_mvar=float(tech.get("Q_min", -0.5*abs(p))),
                max_q_mvar=float(tech.get("Q_max", 0.5*abs(p))),
                controllable=bool(tech.get("controllable", False)), in_service=True, type=technology)
            created.append(idx)
            net.sgen.at[idx, "technology"] = technology
            net.sgen.at[idx, "installed_p_mw"] = abs(float(tech["P_MW"])*scale)
    except BaseException:
        _drop_sgens(net, created)
        raise
    return created


def _violations(results, **options):
    return check_violations(results, **options)


@dataclass
class CapacitySearch:
    best_mw: float
    results: list
    original_mw: float
    tolerance_mw: float
    limiting_mw: float | None = None
    limiting_results: list | None = None
    blocking_at_limit: list = field(default_factory=list)
    trials: list = field(default_factory=list)
    reference_results: list = field(default_factory=list)
    background_violations: list = field(default_factory=list)
    violations: list = field(default_factory=list)
    status: str = "not_started"
    assessment_mode: str = "incremental_project_impact"


def find_max_capacity_detailed(net, target_bus, technologies, outages, *, season,
        generator_scales, power_flow_options, tolerance_mw=1.0, max_loading_percent=100.0,
        voltage_change_limit_pu=0.02, min_voltage_pu=None, max_voltage_pu=None,
        ignored_elements=None, bus_nominal_kv=None, voltage_limits_min_kv=None,
        significance_threshold_percent=None, progress=None, monitored_elements=None,
        project_impact_filter_enabled=True, project_loading_tolerance_pp=0.5,
        project_voltage_tolerance_pu=0.001, reference_results=None):
    """One background N-1 run, one full-size run, then bisection if required.

    Assumes monotonic feasibility. A failed N-0 solve propagates as an error,
    never as an apparently successful zero-capacity answer. Non-convergent
    no-project contingencies abort incremental assessment explicitly.
    Caller must supply a candidate-free seasonally dispatched net. An optional
    reference_results cache MUST refer to exactly that season/net/options/scope.
    """
    original = sum(float(t["P_MW"]) for t in technologies)
    if not math.isfinite(original) or any(not math.isfinite(float(t["P_MW"])) or float(t["P_MW"]) < 0 for t in technologies):
        raise ValueError("Project installed capacities must be finite and nonnegative")
    if not math.isfinite(tolerance_mw) or tolerance_mw <= 0:
        raise ValueError("tolerance_mw must be finite and positive")
    outages = list(outages)
    keys = [(o.element_type, o.index) for o in outages]
    if len(set(keys)) != len(keys):
        raise ValueError("Duplicate outage identities")
    options = dict(max_loading_percent=max_loading_percent, voltage_change_limit_pu=voltage_change_limit_pu,
        min_voltage_pu=min_voltage_pu, max_voltage_pu=max_voltage_pu, ignored_elements=ignored_elements,
        bus_nominal_kv=bus_nominal_kv, voltage_limits_min_kv=voltage_limits_min_kv,
        significance_threshold_percent=significance_threshold_percent, monitored_elements=monitored_elements,
        project_loading_tolerance_pp=project_loading_tolerance_pp, project_voltage_tolerance_pu=project_voltage_tolerance_pu)
    zero = list(reference_results) if reference_results is not None else run_contingencies(
        net, outages, target_bus=target_bus, power_flow_options=power_flow_options)
    if {case_key(r) for r in zero} != set(keys) or len(zero) != len(keys):
        raise ValueError("Reference case coverage differs from outage list; check inactive/duplicate outages")
    refs = reference_map(zero) if project_impact_filter_enabled else None
    background = check_violations(zero, **options)
    options["reference_results"] = refs
    zero_v = check_violations(zero, **options)
    search = CapacitySearch(0.0, zero, original, tolerance_mw, reference_results=zero,
        background_violations=background, violations=zero_v,
        assessment_mode="incremental_project_impact" if project_impact_filter_enabled else "legacy_outage_change")
    def record(size, vs):
        blocking = significant_only(vs)
        search.trials.append(dict(trial_mw=size, feasible=not blocking,
            blocking_violations=len(blocking), all_violations=len(vs)))
        if progress:
            progress(size, len(blocking))
        return blocking
    blocking = record(0.0, zero_v)
    if blocking:
        # Missing baseline measurements, or legacy policy. Do not ignore these.
        search.limiting_mw, search.limiting_results, search.blocking_at_limit = 0.0, zero, blocking
        search.status = "background_unassessable" if project_impact_filter_enabled else "background_infeasible"
        return search
    if original == 0:
        search.status = "zero_requested_capacity"
        return search
    def evaluate(size):
        created = _inject(net, target_bus, technologies, size/original, season, generator_scales)
        try:
            results = run_contingencies(net, outages, target_bus=target_bus, power_flow_options=power_flow_options)
            if {case_key(r) for r in results} != set(keys) or len(results) != len(keys):
                raise ValueError("Candidate case coverage differs from reference")
            vs = check_violations(results, **options)
            return results, vs, record(size, vs)
        finally:
            _drop_sgens(net, created)
    full, full_v, blocking = evaluate(original)
    if not blocking:
        search.best_mw, search.results, search.violations = original, full, full_v
        search.status = "full_requested_capacity_feasible"
        return search
    lo, hi = 0.0, original
    search.limiting_mw, search.limiting_results, search.blocking_at_limit = hi, full, blocking
    while hi-lo > tolerance_mw:
        trial = (lo+hi)/2
        results, vs, blocking = evaluate(trial)
        if blocking:
            hi = trial
            search.limiting_mw, search.limiting_results, search.blocking_at_limit = trial, results, blocking
        else:
            lo = trial
            search.best_mw, search.results, search.violations = trial, results, vs
    search.status = "capacity_bracketed"
    return search


def find_max_capacity(net, target_bus, technologies, outages, **kwargs):
    search = find_max_capacity_detailed(net, target_bus, technologies, outages, **kwargs)
    return search.best_mw, search.results

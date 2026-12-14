from __future__ import annotations
from dataclasses import dataclass, replace
from typing import Hashable, Iterable, Mapping
import math
from .models import ContingencyResult, ElementRef

@dataclass(frozen=True, slots=True)
class Violation:
    case_id: str
    kind: str
    element_type: str | None
    element_index: Hashable | None
    value: float | None
    limit: float | None
    message: str
    base_value: float | None = None
    post_value: float | None = None
    delta_value: float | None = None
    pre_existing: bool | None = None
    delta_percent: float | None = None
    significant: bool = True
    contingency_significant: bool = True
    reference_post_value: float | None = None
    project_value_delta: float | None = None
    project_worsening: float | None = None
    project_impact_tolerance: float | None = None
    project_impact_units: str | None = None
    background_contingency_violation: bool | None = None
    project_worsens_violation: bool | None = None
    blocking_reason: str = "not_evaluated"


def relative_change_percent(base, post):
    if not finite(base) or not finite(post) or float(base) == 0:
        return None
    return abs(float(post)-float(base))/abs(float(base))*100.0


def finite(value):
    try:
        return math.isfinite(float(value))
    except (ValueError, TypeError):
        return False


def validate_significance_threshold(value):
    if value is None:
        return None
    if not finite(value) or float(value) < 0:
        raise ValueError("Threshold must be finite and nonnegative")
    return float(value)


def relieves_violation(kind, base, post):
    if not finite(base) or not finite(post):
        return False
    if kind in {"overload", "overvoltage"}:
        return float(post) < float(base)
    if kind == "undervoltage":
        return float(post) > float(base)
    return False


def _branch_base_value(result, ref):
    return {"line": result.base.line_loading_percent, "trafo": result.base.trafo_loading_percent,
            "trafo3w": result.base.trafo3w_loading_percent}.get(ref.element_type, {}).get(ref.index)


def case_key(result):
    # Names are display labels, not unique identifiers.
    return result.outage.element_type, result.outage.index


def reference_map(results):
    refs = {}
    for r in results:
        key = case_key(r)
        if key in refs:
            raise ValueError(f"Duplicate outage identity {key!r}")
        if not r.converged:
            raise ValueError(f"No converged no-project reference for {key!r}; incremental assessment aborted")
        refs[key] = r
    return refs


def value_in_result(result, kind, element_type, index):
    if kind == "overload":
        return {"line": result.post.line_loading_percent, "trafo": result.post.trafo_loading_percent,
                "trafo3w": result.post.trafo3w_loading_percent}.get(element_type, {}).get(index)
    if kind in {"undervoltage", "overvoltage"}:
        return result.post.bus_vm_pu.get(index)
    if kind == "target_voltage_change":
        return result.voltage_change_pu
    return None


def apply_project_impact(v, reference, loading_tolerance_pp, voltage_tolerance_pu):
    """Same outage comparison; retain the old outage-significance gate as well."""
    if v.kind == "non_convergence":
        return replace(v, significant=True, blocking_reason="candidate_non_convergence")
    ref = value_in_result(reference, v.kind, v.element_type, v.element_index)
    tol = loading_tolerance_pp if v.kind == "overload" else voltage_tolerance_pu
    units = "loading_percentage_points" if v.kind == "overload" else "pu"
    if not finite(ref) or not finite(v.value):
        return replace(v, significant=True, reference_post_value=None,
                       project_impact_tolerance=tol, project_impact_units=units,
                       blocking_reason="missing_reference_value")
    ref = float(ref)
    delta = float(v.value) - ref
    worsening = -delta if v.kind == "undervoltage" else delta
    background = ref < v.limit if v.kind == "undervoltage" else ref > v.limit
    worsens = worsening > tol and not math.isclose(worsening, tol, abs_tol=1e-10, rel_tol=1e-12)
    blocking = v.contingency_significant and worsens
    reason = ("project_worsens_background" if background else "project_creates_violation") if blocking else (
        "outage_change_insignificant" if not v.contingency_significant else
        "project_relieves_background" if worsening < 0 else "project_impact_within_tolerance")
    return replace(v, significant=blocking, reference_post_value=ref, project_value_delta=delta,
        project_worsening=worsening, project_impact_tolerance=tol, project_impact_units=units,
        background_contingency_violation=background, project_worsens_violation=worsens,
        blocking_reason=reason)


def check_violations(results: Iterable[ContingencyResult], *, max_loading_percent=100.0,
                     voltage_change_limit_pu=0.02, min_voltage_pu=None, max_voltage_pu=None,
                     ignored_elements=None, bus_nominal_kv=None, voltage_limits_min_kv=None,
                     significance_threshold_percent=None, monitored_elements=None,
                     reference_results=None, project_loading_tolerance_pp=0.5,
                     project_voltage_tolerance_pu=0.001):
    """Return ALL violations. significant is the final capacity-blocking decision.

    Outage and monitoring scopes are independent. If reference_results is given,
    final significance requires both the existing outage-change gate and material
    project worsening relative to the same no-project contingency. Missing data
    blocks conservatively. Reference non-convergence aborts assessment.
    No N-0 adequacy check or supply-loss detection is added by this function.
    """
    threshold = validate_significance_threshold(significance_threshold_percent)
    for t in (project_loading_tolerance_pp, project_voltage_tolerance_pu):
        if validate_significance_threshold(t) is None:
            raise ValueError("Project impact tolerances cannot be None")
    ignored = ignored_elements or set()
    nominal = bus_nominal_kv or {}
    refs = None if reference_results is None else (reference_results if isinstance(reference_results, dict)
                                                  else reference_map(reference_results))
    answer = []
    for r in results:
        ref_result = None
        if refs is not None:
            if case_key(r) not in refs or not refs[case_key(r)].converged:
                raise ValueError(f"Missing converged reference for outage {case_key(r)!r}")
            ref_result = refs[case_key(r)]
        def add(kind, table, idx, value, limit, base, post, pre_existing, message):
            pct = relative_change_percent(base, post)
            if threshold is None:
                sig = True
            elif pct is None:
                sig = True
            elif relieves_violation(kind, base, post):
                sig = False
            else:
                sig = pct > threshold and not math.isclose(pct, threshold, abs_tol=1e-10, rel_tol=1e-12)
            v = Violation(r.outage.case_id, kind, table, idx, value, limit, message,
                base, post, None if not finite(base) or not finite(post) else post-base,
                pre_existing, pct, sig, sig,
                blocking_reason="outage_significant" if sig else "outage_change_insignificant")
            if ref_result is not None:
                v = apply_project_impact(v, ref_result, project_loading_tolerance_pp, project_voltage_tolerance_pu)
            answer.append(v)
        def monitored(table, idx):
            elem = ElementRef(table, idx)
            return elem not in ignored and (monitored_elements is None or elem in monitored_elements)
        if not r.converged:
            add("non_convergence", None, None, None, None, None, None, None,
                r.error or "Power flow did not converge")
            continue
        for elem, post in r.overloaded(max_loading_percent).items():
            if not monitored(elem.element_type, elem.index):
                continue
            base = _branch_base_value(r, elem)
            add("overload", elem.element_type, elem.index, post, max_loading_percent, base, post,
                None if not finite(base) else base > max_loading_percent,
                f"{elem.element_type}[{elem.index}] loaded to {post:.2f}%")
        delta = r.voltage_change_pu
        if finite(delta) and delta > voltage_change_limit_pu and monitored("bus", r.target_bus):
            add("target_voltage_change", "bus", r.target_bus, delta, voltage_change_limit_pu,
                r.base_v_target_pu, r.post_v_target_pu, False, f"Target voltage changed by {delta:.5f} pu")
        for bus, post in r.post.bus_vm_pu.items():
            if not monitored("bus", bus):
                continue
            kv = nominal.get(bus)
            if voltage_limits_min_kv is not None and kv is not None and kv < voltage_limits_min_kv:
                continue
            base = r.base.bus_vm_pu.get(bus)
            if min_voltage_pu is not None and post < min_voltage_pu:
                add("undervoltage", "bus", bus, post, min_voltage_pu, base, post,
                    None if not finite(base) else base < min_voltage_pu, f"bus[{bus}] voltage is {post:.5f} pu")
            if max_voltage_pu is not None and post > max_voltage_pu:
                add("overvoltage", "bus", bus, post, max_voltage_pu, base, post,
                    None if not finite(base) else base > max_voltage_pu, f"bus[{bus}] voltage is {post:.5f} pu")
    return answer


def significant_only(violations):
    return [v for v in violations if v.significant]

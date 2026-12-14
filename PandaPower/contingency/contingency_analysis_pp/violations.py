from __future__ import annotations
from dataclasses import dataclass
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
    # |post - base| / |base| * 100; None when no usable base value exists.
    delta_percent: float | None = None
    # False: the outage does not make this violation meaningfully worse, i.e.
    # it relieves it (loading/voltage moves back towards the limit) or changes
    # it by <= the threshold. Still reported, but ignored by the capacity search.
    significant: bool = True


def relative_change_percent(base, post) -> float | None:
    """|post - base| / |base| * 100, or None without a usable (non-zero) base."""
    try:
        base, post = float(base), float(post)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(base) and math.isfinite(post)) or base == 0.0:
        return None
    return abs(post - base) / abs(base) * 100.0


def validate_significance_threshold(value) -> float | None:
    if value is None:
        return None
    try:
        threshold = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("significance_threshold_percent must be a number or None") from exc
    if not math.isfinite(threshold) or threshold < 0:
        raise ValueError("significance_threshold_percent must be finite and >= 0")
    return threshold


def relieves_violation(kind: str, base, post) -> bool:
    """True if the outage moves the monitored value back towards its limit.

    overload / overvoltage: post < base.  undervoltage: post > base.
    Other kinds (target_voltage_change, non_convergence) have no direction.
    """
    try:
        base, post = float(base), float(post)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(base) and math.isfinite(post)):
        return False
    if kind in ("overload", "overvoltage"):
        return post < base
    if kind == "undervoltage":
        return post > base
    return False


def _classify(kind, base, post, threshold) -> tuple[float | None, bool]:
    """(delta_percent, significant).

    threshold None            -> everything significant (no filtering).
    outage relieves violation -> insignificant, however large the change.
    no base value             -> significant.
    otherwise                 -> significant if delta_percent > threshold.
    """
    pct = relative_change_percent(base, post)
    if threshold is None:
        return pct, True
    if relieves_violation(kind, base, post):
        return pct, False
    if pct is None:
        return pct, True
    return pct, pct > threshold


def _branch_base_value(result: ContingencyResult, ref: ElementRef) -> float | None:
    values = {
        "line": result.base.line_loading_percent,
        "trafo": result.base.trafo_loading_percent,
        "trafo3w": result.base.trafo3w_loading_percent,
    }.get(ref.element_type, {})
    return values.get(ref.index)


def check_violations(results: Iterable[ContingencyResult], *,
                     max_loading_percent: float = 100.0,
                     voltage_change_limit_pu: float = 0.02,
                     min_voltage_pu: float | None = None,
                     max_voltage_pu: float | None = None,
                     ignored_elements: set[ElementRef] | None = None,
                     bus_nominal_kv: Mapping[Hashable, float] | None = None,
                     voltage_limits_min_kv: float | None = None,
                     significance_threshold_percent: float | None = None) -> list[Violation]:
    """Return post-contingency violations with base/post/delta audit values.

    Every violation is returned. With ``significance_threshold_percent`` set,
    a violation carries ``significant=False`` when the outage relieves it
    (e.g. an already overloaded line gets LESS loaded - whatever the size of
    the decrease) or changes it by <= the threshold; capacity searches only
    consider ``significant`` ones. Violations without a base value (including
    non-convergence) always count.
    """
    threshold = validate_significance_threshold(significance_threshold_percent)
    ignored = ignored_elements or set()
    nominal_kv = bus_nominal_kv or {}
    violations: list[Violation] = []
    for result in results:
        case = result.outage.case_id
        if not result.converged:
            violations.append(Violation(
                case, "non_convergence", None, None, None, None,
                result.error or "Power flow did not converge"
            ))
            continue
        for ref, post in result.overloaded(max_loading_percent).items():
            if ref in ignored:
                continue
            base = _branch_base_value(result, ref)
            delta = None if base is None else post - base
            pct, significant = _classify("overload", base, post, threshold)
            violations.append(Violation(
                case, "overload", ref.element_type, ref.index, post,
                max_loading_percent,
                f"{ref.element_type}[{ref.index}] loaded to {post:.2f}%",
                base, post, delta,
                None if base is None else base > max_loading_percent,
                pct, significant,
            ))
        delta = result.voltage_change_pu
        if not math.isnan(delta) and delta > voltage_change_limit_pu:
            base = result.base_v_target_pu
            post = result.post_v_target_pu
            pct, significant = _classify("target_voltage_change", base, post, threshold)
            violations.append(Violation(
                case, "target_voltage_change", "bus", result.target_bus,
                delta, voltage_change_limit_pu,
                f"Target voltage changed by {delta:.5f} pu",
                base, post, post - base, False, pct, significant,
            ))
        for bus, post in result.post.bus_vm_pu.items():
            ref = ElementRef("bus", bus)
            if ref in ignored:
                continue
            vn_kv = nominal_kv.get(bus)
            if (voltage_limits_min_kv is not None and vn_kv is not None
                    and float(vn_kv) < float(voltage_limits_min_kv)):
                continue
            base = result.base.bus_vm_pu.get(bus)
            delta = None if base is None else post - base
            if min_voltage_pu is not None and post < min_voltage_pu:
                pct, significant = _classify("undervoltage", base, post, threshold)
                violations.append(Violation(
                    case, "undervoltage", "bus", bus, post, min_voltage_pu,
                    f"bus[{bus}] voltage is {post:.5f} pu",
                    base, post, delta,
                    None if base is None else base < min_voltage_pu,
                    pct, significant,
                ))
            if max_voltage_pu is not None and post > max_voltage_pu:
                pct, significant = _classify("overvoltage", base, post, threshold)
                violations.append(Violation(
                    case, "overvoltage", "bus", bus, post, max_voltage_pu,
                    f"bus[{bus}] voltage is {post:.5f} pu",
                    base, post, delta,
                    None if base is None else base > max_voltage_pu,
                    pct, significant,
                ))
    return violations


def significant_only(violations: Iterable[Violation]) -> list[Violation]:
    """Violations that should limit the installable capacity."""
    return [v for v in violations if v.significant]

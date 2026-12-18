"""Deterministic evaluation of design-intent engineering rules."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from design_state import PROCESS_MIN_WALL_MM, ValidationResult
from recipe_library.fixtures.hardware import (
    UnsupportedClearanceFitError,
    UnsupportedFastenerSizeError,
    get_fastener_dimensions,
)

from .store import load_rules


_UNRESOLVED_PROCESS_RULE = {
    "id": "design-intent-manufacturing-process",
    "severity": "hard",
    "citation": "user brief manufacturing process",
    "requires_geometry_evidence": False,
    "suggested_fix": (
        "state one process explicitly: FDM, SLA, CNC machining, sheet metal, "
        "injection molding, or no process-specific constraints"
    ),
}


def _result(
    sequence: int,
    rule: Mapping[str, Any],
    status: str,
    measured: dict[str, Any],
    message: str,
    *,
    expected: dict[str, Any] | None = None,
    target: dict[str, str] | None = None,
) -> ValidationResult:
    severity = str(rule["severity"])
    if severity == "soft" and status == "fail":
        status = "warn"
    expected_with_citation = {"citation": rule["citation"], **(expected or {})}
    return ValidationResult(
        id=f"vr-design-intent-{sequence:04d}",
        check=str(rule["id"]),
        severity=severity,
        status=status,
        target=target or {},
        measured=measured,
        expected=expected_with_citation,
        message=message,
        suggested_fix=None if status == "pass" else rule.get("suggested_fix"),
        producer="design-intent",
        requires_geometry_evidence=(
            status != "skip" and rule.get("requires_geometry_evidence", True) is True
        ),
    )


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _scalar_result(
    sequence: int,
    rule: Mapping[str, Any],
    facts: Mapping[str, Any],
) -> ValidationResult:
    fact = str(rule["fact"])
    if fact not in facts:
        return _result(sequence, rule, "skip", {}, f"{fact} was not measured")
    actual = _finite_number(facts[fact])
    limit = float(rule["threshold"])
    operator = rule["operator"]
    # Same tolerance as `_process_wall_result`, for the same reason and to keep the
    # two paths saying the same thing. This one serves the YAML-driven rules
    # (fdm-min-wall, min-ligament, min-hole, overhang, the ergonomics and fastener
    # rules); the other serves the process wall baselines. Two rules that mean the
    # same thing must not compare differently.
    #
    # Applied while it is still FREE: measured across 464 retained run records, every
    # failure on this path is >0.1 mm past its threshold, so no existing verdict
    # changes. Waiting for a part to land near an FDM threshold would mean making
    # this change under pressure, with a real failure to explain.
    passed = actual is not None and (
        (actual >= limit or math.isclose(actual, limit, rel_tol=1e-9))
        if operator == "minimum"
        else (actual <= limit or math.isclose(actual, limit, rel_tol=1e-9))
    )
    relation = "at least" if operator == "minimum" else "at most"
    unit = rule.get("unit", "")
    measured = {fact: facts[fact], "unit": unit}
    expected = {"operator": operator, "threshold": limit, "unit": unit}
    message = (
        f"{rule['principle']}: measured {facts[fact]} {unit}; expected {relation} {limit} {unit}"
    )
    return _result(sequence, rule, "pass" if passed else "fail", measured, message, expected=expected)


def _process_wall_result(
    sequence: int,
    process: str,
    facts: Mapping[str, Any],
) -> ValidationResult | None:
    if process in {"FDM", "none"}:
        return None
    threshold = PROCESS_MIN_WALL_MM.get(process)
    rule = {
        "id": f"design-intent-{process.casefold()}-min-wall",
        "severity": "hard",
        "citation": "Lattice canonical manufacturing-process wall baseline",
        "suggested_fix": (
            f"state and satisfy a validated {process} wall-thickness baseline"
        ),
        "requires_geometry_evidence": True,
    }
    if threshold is None:
        return _result(
            sequence,
            rule,
            "not_evaluated",
            {"process": process, "minimum_wall_mm": facts.get("minimum_wall_mm")},
            f"no validated minimum-wall baseline is registered for {process}",
        )
    if "minimum_wall_mm" not in facts:
        return _result(
            sequence,
            rule,
            "skip",
            {"process": process},
            "minimum_wall_mm was not measured",
        )
    actual = _finite_number(facts.get("minimum_wall_mm"))
    # A WALL SHORT BY 7 FEMTOMETRES IS NOT A THIN WALL.
    #
    # This was an exact `>=`, and measured across 464 retained run records the min-wall
    # rule is the single largest source of repairable failures -- several of them at
    # 0.9999999999999927 mm and 0.9999999999999688 mm against a 1 mm threshold. Those
    # are floating-point residue from kernel and tessellation arithmetic, roughly 7e-15
    # mm, and no repair prompt of any kind can converge on them: the author is asked to
    # thicken a wall that is already thick enough, so the attempt budget burns and the
    # measured value comes back byte-identical.
    #
    # `rel_tol` here is about one picometre on a 1 mm threshold, some nine orders of
    # magnitude below any manufacturable wall, so this forgives arithmetic noise
    # without weakening the rule: a wall genuinely under a process minimum misses by
    # micrometres at least, and still fails.
    passed = actual is not None and (
        actual >= threshold or math.isclose(actual, threshold, rel_tol=1e-9)
    )
    return _result(
        sequence,
        rule,
        "pass" if passed else "fail",
        {
            "process": process,
            "minimum_wall_mm": facts.get("minimum_wall_mm"),
            "unit": "mm",
        },
        (
            f"{process} wall measured {facts.get('minimum_wall_mm')} mm; "
            f"expected at least {threshold:g} mm"
        ),
        expected={"minimum_mm": threshold, "process": process},
    )


def _list_items(rule: Mapping[str, Any], facts: Mapping[str, Any]) -> list[Mapping[str, Any]] | None:
    value = facts.get(str(rule["fact"]))
    if value is None:
        return None
    if not isinstance(value, list) or any(not isinstance(item, Mapping) for item in value):
        return []
    kinds = rule.get("item_kinds")
    if kinds is None and rule.get("item_kind") is not None:
        kinds = [rule["item_kind"]]
    return [item for item in value if kinds is None or item.get("kind") in kinds]


def _item_target(item: Mapping[str, Any]) -> dict[str, str]:
    item_id = item.get("id")
    return {"feature": str(item_id)} if item_id is not None else {}


def _canonical_clearance(
    sequence: int,
    rule: Mapping[str, Any],
    item: Mapping[str, Any],
) -> ValidationResult:
    size = item.get("size")
    fit = item.get("fit", "normal")
    actual = _finite_number(item.get("diameter_mm"))
    try:
        dimensions = get_fastener_dimensions(size)
        required = dimensions.clearance_diameter(fit)
        error = None
    except (UnsupportedFastenerSizeError, UnsupportedClearanceFitError, TypeError) as exc:
        required = None
        error = str(exc)
    passed = error is None and actual is not None and actual >= required
    measured = dict(item)
    if error:
        measured["input_error"] = error
    expected = {
        "minimum_diameter_mm": required,
        "source": "recipe_library.fixtures.hardware.get_fastener_dimensions",
    }
    message = (
        f"{size} {fit} clearance hole is {actual} mm; canonical ISO 273-backed minimum is "
        f"{required} mm"
        if error is None
        else f"clearance-hole input is invalid: {error}"
    )
    return _result(
        sequence,
        rule,
        "pass" if passed else "fail",
        measured,
        message,
        expected=expected,
        target=_item_target(item),
    )


def _pitch_multiple(
    sequence: int,
    rule: Mapping[str, Any],
    item: Mapping[str, Any],
) -> ValidationResult:
    size = item.get("size")
    actual = _finite_number(item.get("protrusion_mm"))
    try:
        pitch = get_fastener_dimensions(size).thread_pitch
        required = pitch * float(rule["multiplier"])
        error = None
    except (UnsupportedFastenerSizeError, TypeError) as exc:
        pitch = None
        required = None
        error = str(exc)
    passed = error is None and actual is not None and actual >= required
    measured = dict(item)
    if error:
        measured["input_error"] = error
    expected = {"minimum_protrusion_mm": required, "thread_pitch_mm": pitch}
    message = (
        f"{size} protrusion is {actual} mm; expected at least {required} mm (2x thread pitch)"
        if error is None
        else f"fastener-engagement input is invalid: {error}"
    )
    return _result(
        sequence,
        rule,
        "pass" if passed else "fail",
        measured,
        message,
        expected=expected,
        target=_item_target(item),
    )


def _boolean_item(
    sequence: int,
    rule: Mapping[str, Any],
    item: Mapping[str, Any],
) -> ValidationResult:
    field = str(rule["item_field"])
    expected_value = bool(rule["expected"])
    actual = item.get(field)
    passed = isinstance(actual, bool) and actual is expected_value
    return _result(
        sequence,
        rule,
        "pass" if passed else "fail",
        dict(item),
        f"{field} is {actual!r}; expected {expected_value!r}",
        expected={field: expected_value},
        target=_item_target(item),
    )


def _variant_minimum(
    sequence: int,
    rule: Mapping[str, Any],
    item: Mapping[str, Any],
) -> ValidationResult:
    variant_field = str(rule["variant_field"])
    value_field = str(rule["value_field"])
    variant = item.get(variant_field, rule.get("default_variant"))
    thresholds = rule["thresholds"]
    required = _finite_number(thresholds.get(variant)) if isinstance(thresholds, dict) else None
    actual = _finite_number(item.get(value_field))
    passed = required is not None and actual is not None and actual >= required
    return _result(
        sequence,
        rule,
        "pass" if passed else "fail",
        dict(item),
        f"{value_field} is {actual} mm for {variant}; expected at least {required} mm",
        expected={"minimum_mm": required, variant_field: variant},
        target=_item_target(item),
    )


def evaluate_rules(measured_facts: Mapping[str, Any]) -> list[ValidationResult]:
    """Evaluate measured geometry facts into validator-compatible findings.

    Rules without supplied facts return ``skip`` results. Process-scoped rules
    run only when the process is known and matches. An absent, ambiguous, or
    otherwise unknown process emits an explicit ``not_evaluated`` finding rather
    than silently applying FDM. All dimensions are millimetres; overhang is
    measured from vertical.
    """

    if not isinstance(measured_facts, Mapping):
        raise TypeError("measured_facts must be a mapping")

    findings: list[ValidationResult] = []
    sequence = 1
    process = measured_facts.get("process")
    process_unknown = process in {None, "", "unknown"}
    if process_unknown:
        findings.append(
            _result(
                sequence,
                _UNRESOLVED_PROCESS_RULE,
                "not_evaluated",
                {
                    "process": process or "unknown",
                    "process_source": measured_facts.get(
                        "process_source", "unspecified"
                    ),
                    "process_evidence": measured_facts.get(
                        "process_evidence", []
                    ),
                },
                "manufacturing process is unresolved; process-specific rules were not evaluated",
            )
        )
        sequence += 1
    elif isinstance(process, str):
        process_wall = _process_wall_result(sequence, process, measured_facts)
        if process_wall is not None:
            findings.append(process_wall)
            sequence += 1
    scalar_operators = {"minimum", "maximum"}
    item_operators = {
        "canonical_clearance": _canonical_clearance,
        "pitch_multiple": _pitch_multiple,
        "boolean_item": _boolean_item,
        "variant_minimum": _variant_minimum,
    }
    for rule in load_rules():
        applies_to = rule.get("process")
        if applies_to is not None and (process_unknown or process != applies_to):
            continue
        operator = rule["operator"]
        if operator in scalar_operators:
            findings.append(_scalar_result(sequence, rule, measured_facts))
            sequence += 1
            continue
        evaluator = item_operators.get(operator)
        if evaluator is None:
            raise ValueError(f"{rule['id']}: unsupported operator {operator!r}")
        items = _list_items(rule, measured_facts)
        if items is None:
            findings.append(
                _result(sequence, rule, "skip", {}, f"{rule['fact']} was not measured")
            )
            sequence += 1
            continue
        if not items:
            findings.append(
                _result(sequence, rule, "skip", {}, f"no applicable {rule['fact']} items")
            )
            sequence += 1
            continue
        for item in items:
            findings.append(evaluator(sequence, rule, item))
            sequence += 1
    return findings

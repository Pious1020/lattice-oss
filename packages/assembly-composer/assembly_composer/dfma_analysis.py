"""Deterministic, evidence-honest DFM/DFA analysis for planned assemblies."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from importlib import import_module
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


AssessmentStatus = Literal["pass", "warning", "fail", "not_applicable", "not_evaluated"]
AssessmentBasis = Literal["deterministic", "heuristic", "physical_evidence", "not_evaluated"]


class AssemblyFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    criterion: str
    status: AssessmentStatus
    basis: AssessmentBasis
    message: str
    evidence: dict[str, Any] = Field(default_factory=dict)


class AssemblySuitability(BaseModel):
    model_config = ConfigDict(extra="forbid")

    manual: AssemblyFinding
    robotic: AssemblyFinding
    high_speed: AssemblyFinding


class AssemblyAnalysisResult(BaseModel):
    """Facts only: no inferred time, cost, efficiency, or supplier capability."""

    model_config = ConfigDict(extra="forbid")

    theoretical_minimum_part_count: int | None
    actual_part_count: int
    combination_opportunities: list[list[str]]
    findings: list[AssemblyFinding]
    suitability: AssemblySuitability
    upstream_dfma: dict[str, Any] | None = None

    def by_criterion(self, criterion: str) -> AssemblyFinding | None:
        return next((item for item in self.findings if item.criterion == criterion), None)


class AssemblyAnalyzer:
    """Analyze mappings or ``dfma.DesignInput``-like objects without hard dependency."""

    def analyze(self, design: Any) -> AssemblyAnalysisResult:
        parts = list(_sequence(design, "parts"))
        operations = list(_sequence(design, "operations"))
        actual_part_count = sum(_quantity(part) for part in parts)
        minimum, combineable = _minimum_part_count(parts)
        findings = [
            _part_count_finding(actual_part_count, minimum),
            _variety_finding(parts),
            _fastener_finding(parts),
            _adjustment_finding(parts),
            _all_parts(parts, "self_locating", "self_location", "Self-location/alignment"),
            _all_parts(parts, "lead_in_chamfer", "lead_ins", "Lead-ins/chamfers"),
            _all_parts(parts, "access_visibility", "access_visibility", "Tool/hand access and visibility"),
            _all_parts(parts, "gravity_assisted", "gravity_assisted", "Gravity-assisted assembly"),
            _all_parts(parts, "single_axis_assembly", "one_axis", "One-axis assembly"),
            _all_parts(parts, "mistake_proofed", "mistake_proofing", "Mistake-proof orientation"),
            _handling_finding(parts),
            _symmetry_finding(parts),
            _connector_finding(parts),
            _lifecycle_finding(parts),
        ]
        findings.append(_operation_axis_finding(operations))
        suitability = AssemblySuitability(
            manual=_manual_suitability(parts),
            robotic=_robotic_suitability(parts),
            high_speed=_high_speed_suitability(design, parts),
        )
        opportunities = [combineable] if len(combineable) > 1 else []
        return AssemblyAnalysisResult(
            theoretical_minimum_part_count=minimum,
            actual_part_count=actual_part_count,
            combination_opportunities=opportunities,
            findings=findings,
            suitability=suitability,
            upstream_dfma=_optional_dfma_evaluation(design),
        )


def analyze_assembly(design: Any) -> AssemblyAnalysisResult:
    return AssemblyAnalyzer().analyze(design)


def _value(item: Any, name: str) -> Any:
    if isinstance(item, Mapping):
        value = item.get(name)
        attributes = item.get("attributes", {})
    else:
        value = getattr(item, name, None)
        attributes = getattr(item, "attributes", {})
    if value is None and isinstance(attributes, Mapping):
        value = attributes.get(name)
    return value


def _sequence(item: Any, name: str) -> Sequence[Any]:
    value = item.get(name, ()) if isinstance(item, Mapping) else getattr(item, name, ())
    return value if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) else ()


def _part_id(part: Any, index: int) -> str:
    return str(_value(part, "id") or f"part-{index + 1}")


def _quantity(part: Any) -> int:
    value = _value(part, "quantity")
    if value is None:
        return 1
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("part quantity must be a positive integer")
    return value


def _minimum_part_count(parts: list[Any]) -> tuple[int | None, list[str]]:
    """Apply only the three separation tests; unknown evidence makes the result unknown."""

    if not parts:
        return None, []
    rows: list[tuple[tuple[bool, bool, bool], int]] = []
    combineable: list[str] = []
    for index, part in enumerate(parts):
        values = (
            _value(part, "relative_motion_required"),
            _value(part, "fundamentally_different_material_required"),
            _value(part, "separate_for_assembly_or_service"),
        )
        if not all(isinstance(value, bool) for value in values):
            return None, []
        row = values  # type: ignore[assignment]
        rows.append((row, _quantity(part)))
        if not any(row):
            combineable.append(_part_id(part, index))
    required = sum(quantity for row, quantity in rows if any(row))
    return required + (1 if combineable else 0), combineable


def _finding(
    criterion: str,
    status: AssessmentStatus,
    message: str,
    *,
    basis: AssessmentBasis = "deterministic",
    evidence: dict[str, Any] | None = None,
) -> AssemblyFinding:
    return AssemblyFinding(
        criterion=criterion,
        status=status,
        basis=basis,
        message=message,
        evidence=evidence or {},
    )


def _part_count_finding(actual: int, minimum: int | None) -> AssemblyFinding:
    if minimum is None:
        return _finding(
            "theoretical_minimum_part_count",
            "not_evaluated",
            "Every part needs explicit motion, material, and service-separation evidence.",
            basis="not_evaluated",
        )
    status: AssessmentStatus = "pass" if actual == minimum else "warning"
    return _finding(
        "theoretical_minimum_part_count",
        status,
        f"{actual} part instances; strict theoretical minimum is {minimum}.",
        evidence={"actual": actual, "minimum": minimum},
    )


def _variety_finding(parts: list[Any]) -> AssemblyFinding:
    if not parts:
        return _finding("part_hardware_variety", "not_evaluated", "No parts supplied.", basis="not_evaluated")
    names = [_value(part, "name") for part in parts]
    if not all(isinstance(name, str) and name.strip() for name in names):
        return _finding(
            "part_hardware_variety",
            "not_evaluated",
            "Part-type names are incomplete; stable IDs are not treated as type evidence.",
            basis="not_evaluated",
        )
    missing_hardware_types = [
        _part_id(part, index)
        for index, part in enumerate(parts)
        if _value(part, "standard_hardware") is True
        and _value(part, "fastener_type") is None
    ]
    if missing_hardware_types:
        return _finding(
            "part_hardware_variety",
            "not_evaluated",
            "Standard-hardware type evidence is incomplete.",
            basis="not_evaluated",
            evidence={"parts": missing_hardware_types},
        )
    part_types = sorted({str(name) for name in names})
    fasteners = sorted({str(value) for part in parts if (value := _value(part, "fastener_type"))})
    return _finding(
        "part_hardware_variety",
        "pass" if len(fasteners) <= 1 else "warning",
        f"Observed {len(part_types)} part types and {len(fasteners)} fastener types.",
        evidence={"part_types": part_types, "fastener_types": fasteners},
    )


def _fastener_finding(parts: list[Any]) -> AssemblyFinding:
    evidence = [_value(part, "unnecessary_fastener") for part in parts]
    if not parts or not all(isinstance(value, bool) for value in evidence):
        return _finding("fastener_elimination_capture", "not_evaluated", "Fastener elimination/capture evidence is required for every part.", basis="not_evaluated")
    bad = [_part_id(part, i) for i, (part, value) in enumerate(zip(parts, evidence, strict=True)) if value is True]
    captured = [_part_id(part, i) for i, part in enumerate(parts) if _value(part, "captured_fastener") is True]
    return _finding(
        "fastener_elimination_capture",
        "warning" if bad else "pass",
        f"{len(bad)} unnecessary fastener items; {len(captured)} captured-fastener items.",
        basis="heuristic",
        evidence={"unnecessary": bad, "captured": captured},
    )


def _adjustment_finding(parts: list[Any]) -> AssemblyFinding:
    values = [_value(part, "unnecessary_adjustment") for part in parts]
    if not parts or not all(isinstance(value, bool) for value in values):
        return _finding("adjustment_elimination", "not_evaluated", "Adjustment evidence is required for every part.", basis="not_evaluated")
    bad = [_part_id(part, i) for i, (part, value) in enumerate(zip(parts, values, strict=True)) if value is True]
    return _finding("adjustment_elimination", "warning" if bad else "pass", f"{len(bad)} unnecessary adjustments identified.", basis="heuristic", evidence={"parts": bad})


def _all_parts(parts: list[Any], attr: str, criterion: str, title: str) -> AssemblyFinding:
    values = [_value(part, attr) for part in parts]
    if not values or not all(isinstance(value, bool) for value in values):
        return _finding(criterion, "not_evaluated", f"{title} needs explicit evidence for every part.", basis="not_evaluated")
    passed = all(values)
    return _finding(criterion, "pass" if passed else "warning", f"{title} is {'satisfied' if passed else 'not satisfied by every part'}.", basis="physical_evidence")


def _handling_finding(parts: list[Any]) -> AssemblyFinding:
    attrs = ("nests_or_tangles", "sharp_edges", "worker_safe")
    rows = [[_value(part, attr) for attr in attrs] for part in parts]
    if not rows or any(not isinstance(value, bool) for row in rows for value in row):
        return _finding("handling", "not_evaluated", "Nesting, tangling, sharp-edge, and worker-safety evidence is required.", basis="not_evaluated")
    bad = [_part_id(part, i) for i, (part, row) in enumerate(zip(parts, rows, strict=True)) if row[0] or row[1] or not row[2]]
    return _finding("handling", "warning" if bad else "pass", f"{len(bad)} parts need handling review.", basis="physical_evidence", evidence={"parts": bad})


def _symmetry_finding(parts: list[Any]) -> AssemblyFinding:
    values = [(_value(part, "symmetric"), _value(part, "emphasized_asymmetry")) for part in parts]
    if not values or any(not all(isinstance(value, bool) for value in row) for row in values):
        return _finding("symmetry_orientation", "not_evaluated", "Symmetry and obvious-asymmetry evidence is required.", basis="not_evaluated")
    bad = [_part_id(part, i) for i, (part, row) in enumerate(zip(parts, values, strict=True)) if not any(row)]
    return _finding("symmetry_orientation", "warning" if bad else "pass", f"{len(bad)} parts have ambiguous orientation.", basis="physical_evidence", evidence={"parts": bad})


def _connector_finding(parts: list[Any]) -> AssemblyFinding:
    connector_parts = [part for part in parts if _value(part, "connector_type") is not None]
    if not connector_parts:
        return _finding("connectors", "not_applicable", "No connectors identified.")
    values = [_value(part, "flex_interconnect") for part in connector_parts]
    if not all(isinstance(value, bool) for value in values):
        return _finding("connectors", "not_evaluated", "Flexible-interconnection evidence is incomplete.", basis="not_evaluated")
    flexible = sum(bool(value) for value in values)
    return _finding("connectors", "warning" if flexible else "pass", f"{flexible} flexible interconnections identified.", basis="physical_evidence")


def _lifecycle_finding(parts: list[Any]) -> AssemblyFinding:
    attrs = ("modular", "serviceable", "disassemblable")
    rows = [[_value(part, attr) for attr in attrs] for part in parts]
    if not rows or any(not isinstance(value, bool) for row in rows for value in row):
        return _finding("modularity_service_disassembly", "not_evaluated", "Modularity, service, and disassembly evidence is required.", basis="not_evaluated")
    passed = all(all(row) for row in rows)
    return _finding("modularity_service_disassembly", "pass" if passed else "warning", "Lifecycle criteria are satisfied." if passed else "One or more lifecycle criteria need review.", basis="physical_evidence")


def _operation_axis_finding(operations: list[Any]) -> AssemblyFinding:
    if not operations:
        return _finding("operation_axis", "not_evaluated", "No assembly operations supplied.", basis="not_evaluated")
    axes = [_value(operation, "axis") for operation in operations]
    if any(not isinstance(axis, str) or not axis for axis in axes):
        return _finding("operation_axis", "not_evaluated", "Every operation needs an evidenced insertion axis.", basis="not_evaluated")
    unique = sorted(set(axes))
    return _finding("operation_axis", "pass" if len(unique) == 1 else "warning", f"Assembly uses {len(unique)} insertion axes.", evidence={"axes": unique})


def _manual_suitability(parts: list[Any]) -> AssemblyFinding:
    required = ("access_visibility", "worker_safe")
    values = [[_value(part, attr) for attr in required] for part in parts]
    if not values or any(not all(isinstance(value, bool) for value in row) for row in values):
        return _finding("manual_suitability", "not_evaluated", "Manual suitability needs access and worker-safety evidence.", basis="not_evaluated")
    passed = all(all(row) for row in values)
    return _finding("manual_suitability", "pass" if passed else "warning", "Manual assembly evidence is positive." if passed else "Manual assembly needs review.", basis="physical_evidence")


def _robotic_suitability(parts: list[Any]) -> AssemblyFinding:
    required = ("gripper_suitable", "fixture_suitable", "single_axis_assembly", "mistake_proofed")
    values = [[_value(part, attr) for attr in required] for part in parts]
    if not values or any(not all(isinstance(value, bool) for value in row) for row in values):
        return _finding("robotic_suitability", "not_evaluated", "Robotic suitability needs gripper, fixture, axis, and mistake-proofing evidence.", basis="not_evaluated")
    passed = all(all(row) for row in values)
    return _finding("robotic_suitability", "pass" if passed else "warning", "Robotic assembly evidence is positive." if passed else "Robotic assembly needs review.", basis="physical_evidence")


def _high_speed_suitability(design: Any, parts: list[Any]) -> AssemblyFinding:
    volume = _value(design, "production_volume") or _value(design, "target_volume")
    robotic = _robotic_suitability(parts)
    if volume is None or robotic.status == "not_evaluated":
        return _finding("high_speed_suitability", "not_evaluated", "High-speed suitability needs production volume plus robotic evidence; no cutoff is inferred.", basis="not_evaluated")
    if not isinstance(volume, (int, float)) or volume <= 0:
        return _finding("high_speed_suitability", "not_evaluated", "Production volume must be positive measured/planned evidence.", basis="not_evaluated")
    status: AssessmentStatus = "pass" if robotic.status == "pass" else "warning"
    return _finding("high_speed_suitability", status, "Suitability is heuristic; production volume alone is not a universal automation cutoff.", basis="heuristic", evidence={"production_volume": volume, "robotic_status": robotic.status})


def _optional_dfma_evaluation(design: Any) -> dict[str, Any] | None:
    """Use the public DFMA evaluator when importable; never weaken local findings."""

    try:
        module = import_module("dfma")
        evaluate = getattr(module, "evaluate", None)
        if not callable(evaluate):
            return None
        result = evaluate(design)
        if hasattr(result, "to_dict"):
            value = result.to_dict()
            return value if isinstance(value, dict) else None
    except Exception:  # optional package/adapters must never suppress local findings
        return None
    return None

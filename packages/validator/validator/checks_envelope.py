"""Height-envelope validation.

The legacy helper in this module intentionally remains available for callers that
only have declared dimensions.  ``chk_component_height_envelope`` is the canonical,
fail-closed check: it combines explicit component-height evidence with the lid plane
measured by the CAD runner.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import math
from typing import Any, Literal

from design_state import ValidationResult


_MISSING = object()
_ALLOWED_HEIGHT_PROVENANCE = frozenset({"user", "derived", "assumed"})
_CHECK = "chk-component-height-envelope"
_KIND = "component_height_clearance"
_PRODUCER = "validator.chk_component_height_envelope"
_BASIS = "executed_lid_bbox_and_component_height_evidence"


def chk_height_envelope(
    internal_stack_mm: float,
    component_height_mm: float,
    clearance_mm: float,
) -> dict:
    """Check declared stack height (legacy compatibility helper)."""

    required = component_height_mm + clearance_mm
    passed = internal_stack_mm >= required

    return {
        "check": "chk-height-envelope",
        "severity": "hard",
        "status": "pass" if passed else "fail",
        "measured": {
            "internal_stack_mm": internal_stack_mm,
            "component_height_mm": component_height_mm,
            "clearance_mm": clearance_mm,
        },
        "message": (
            f"Height envelope check passed: stack ({internal_stack_mm}mm) >= "
            f"component ({component_height_mm}mm) + clearance ({clearance_mm}mm)"
            if passed
            else f"Height envelope check failed: stack ({internal_stack_mm}mm) < "
            f"component ({component_height_mm}mm) + clearance ({clearance_mm}mm)"
        ),
    }


def chk_component_height_envelope(
    components: Iterable[Any] | Mapping[str, Any],
    interfaces: Iterable[Any] | Mapping[str, Any],
    facts_by_part: Mapping[str, Any],
    *,
    run_id: str | None = None,
) -> list[ValidationResult]:
    """Validate every canonical component-height clearance interface.

    A result can pass only when all declared links are explicit, the target carries
    usable height evidence, and the lid reference has a finite, executed geometry
    bounding box.  No nominal enclosure height or other declared fallback is used.
    """

    components_by_id = _index_by_id(components)
    results: list[ValidationResult] = []

    for index, interface in enumerate(_iter_entities(interfaces)):
        if _field(interface, "kind", None) != "clearance_envelope":
            continue

        raw_interface_id = _field(interface, "id", _MISSING)
        interface_id = (
            raw_interface_id.strip()
            if isinstance(raw_interface_id, str) and raw_interface_id.strip()
            else f"missing-clearance-interface-{index}"
        )
        component_id = _nonempty_string(_field(interface, "component", _MISSING))
        spec = _field(interface, "spec", _MISSING)
        target_ids = {"interface": interface_id}
        if component_id is not None:
            target_ids["component"] = component_id

        if raw_interface_id is _MISSING or interface_id.startswith("missing-clearance-interface-"):
            results.append(
                _failure(
                    interface_id,
                    target_ids,
                    run_id,
                    "Clearance-envelope interface is missing a stable non-empty id; "
                    "add the interface id before validating component height.",
                )
            )
            continue

        if component_id is None:
            results.append(
                _failure(
                    interface_id,
                    target_ids,
                    run_id,
                    f"Component height clearance '{interface_id}' is missing its component link; "
                    "set interface.component to the measured component id.",
                )
            )
            continue

        if not _is_record(spec):
            results.append(
                _failure(
                    interface_id,
                    target_ids,
                    run_id,
                    f"Component height clearance '{interface_id}' is missing its structured spec; "
                    "provide minimum clearance, mounting datum, lid reference, and height-evidence links.",
                )
            )
            continue

        requirement_id = _nonempty_string(_field(spec, "requirement", _MISSING))
        if requirement_id is not None:
            target_ids["requirement"] = requirement_id

        missing_spec_fields = [
            name
            for name in (
                "minimum_clearance_mm",
                "height_datum",
                "mounting_datum_z_mm",
                "lid_reference",
                "evidence_component",
            )
            if _field(spec, name, _MISSING) is _MISSING
        ]
        if missing_spec_fields:
            results.append(
                _failure(
                    interface_id,
                    target_ids,
                    run_id,
                    f"Component height clearance '{interface_id}' is missing required spec field(s): "
                    f"{', '.join(missing_spec_fields)}; add them before running geometry validation.",
                )
            )
            continue

        minimum_clearance_mm = _finite_number(_field(spec, "minimum_clearance_mm"))
        height_datum = _nonempty_string(_field(spec, "height_datum"))
        mounting_datum_z_mm = _finite_number(_field(spec, "mounting_datum_z_mm"))
        lid_reference = _field(spec, "lid_reference", _MISSING)
        lid_reference_component = (
            _nonempty_string(_field(lid_reference, "component", _MISSING))
            if _is_record(lid_reference)
            else None
        )
        height_evidence_component = _nonempty_string(_field(spec, "evidence_component"))

        if minimum_clearance_mm is None or minimum_clearance_mm <= 0:
            results.append(
                _failure(
                    interface_id,
                    target_ids,
                    run_id,
                    f"Component height clearance '{interface_id}' has invalid minimum_clearance_mm; "
                    "provide a finite value greater than zero.",
                )
            )
            continue
        if mounting_datum_z_mm is None:
            results.append(
                _failure(
                    interface_id,
                    target_ids,
                    run_id,
                    f"Component height clearance '{interface_id}' has invalid mounting_datum_z_mm; "
                    "provide a finite mounting datum in the executed geometry coordinate system.",
                )
            )
            continue
        if lid_reference_component is None:
            results.append(
                _failure(
                    interface_id,
                    target_ids,
                    run_id,
                    f"Component height clearance '{interface_id}' has no lid_reference.component; "
                    "link the executed enclosure base/lid-plane reference.",
                )
            )
            continue
        target_ids["lid_reference_component"] = lid_reference_component
        if height_evidence_component is None:
            results.append(
                _failure(
                    interface_id,
                    target_ids,
                    run_id,
                    f"Component height clearance '{interface_id}' has no evidence_component; "
                    "link the component that owns the height evidence.",
                )
            )
            continue
        target_ids["height_evidence_component"] = height_evidence_component

        if height_evidence_component != component_id:
            results.append(
                _failure(
                    interface_id,
                    target_ids,
                    run_id,
                    f"Component height clearance '{interface_id}' links component '{component_id}' "
                    f"but height evidence from '{height_evidence_component}'; make both links target "
                    "the same measured component.",
                )
            )
            continue

        component = components_by_id.get(component_id)
        if component is None:
            results.append(
                _failure(
                    interface_id,
                    target_ids,
                    run_id,
                    f"Component height clearance '{interface_id}' references missing component "
                    f"'{component_id}'; restore the component or correct the interface link.",
                )
            )
            continue

        if lid_reference_component not in components_by_id:
            results.append(
                _failure(
                    interface_id,
                    target_ids,
                    run_id,
                    f"Component height clearance '{interface_id}' references missing lid component "
                    f"'{lid_reference_component}'; restore the canonical geometry reference.",
                )
            )
            continue

        evidence = _field(component, "height_evidence", _MISSING)
        if not _is_record(evidence):
            results.append(
                _failure(
                    interface_id,
                    target_ids,
                    run_id,
                    f"Component '{component_id}' has no structured height evidence for clearance "
                    f"'{interface_id}'; provide height_mm, provenance, source, and datum.",
                )
            )
            continue

        component_height_mm = _finite_number(_field(evidence, "height_mm", _MISSING))
        provenance = _nonempty_string(_field(evidence, "provenance", _MISSING))
        source = _field(evidence, "source", _MISSING)
        datum = _nonempty_string(_field(evidence, "datum", _MISSING))
        if component_height_mm is None or component_height_mm <= 0:
            results.append(
                _failure(
                    interface_id,
                    target_ids,
                    run_id,
                    f"Component '{component_id}' has invalid height_mm evidence for clearance "
                    f"'{interface_id}'; provide a finite height greater than zero.",
                )
            )
            continue
        if provenance not in _ALLOWED_HEIGHT_PROVENANCE:
            allowed = ", ".join(sorted(_ALLOWED_HEIGHT_PROVENANCE))
            results.append(
                _failure(
                    interface_id,
                    target_ids,
                    run_id,
                    f"Component '{component_id}' has missing or invalid height provenance "
                    f"'{provenance or 'missing'}' for clearance '{interface_id}'; use one of: "
                    f"{allowed}. A 'missing' provenance cannot satisfy the check.",
                )
            )
            continue
        if not _is_record(source) or not source or datum is None:
            missing_evidence_fields = [
                name
                for name, value in (("source", source), ("datum", datum))
                if value is None or value is _MISSING or value == {}
            ]
            results.append(
                _failure(
                    interface_id,
                    target_ids,
                    run_id,
                    f"Component '{component_id}' height evidence is missing "
                    f"{', '.join(missing_evidence_fields)} for clearance '{interface_id}'; "
                    "record where the value came from and the datum it uses.",
                )
            )
            continue
        if datum != height_datum:
            results.append(
                _failure(
                    interface_id,
                    target_ids,
                    run_id,
                    f"Component '{component_id}' height datum '{datum}' does not match "
                    f"clearance contract datum '{height_datum}' for '{interface_id}'; align "
                    "the evidence and mounting reference before measuring clearance.",
                )
            )
            continue

        lid_facts = facts_by_part.get(lid_reference_component)
        lid_plane_z_mm = _bbox_max_z(lid_facts)
        if lid_plane_z_mm is None:
            results.append(
                _failure(
                    interface_id,
                    target_ids,
                    run_id,
                    f"Component height clearance '{interface_id}' has no finite executed "
                    f"bbox.max[2] facts for lid reference '{lid_reference_component}'; rerun CAD "
                    "and geometry extraction. Declared enclosure height is not accepted as proof.",
                )
            )
            continue

        component_top_z_mm = mounting_datum_z_mm + component_height_mm
        actual_clearance_mm = lid_plane_z_mm - component_top_z_mm
        tolerance_mm = 0.0
        passed = actual_clearance_mm >= minimum_clearance_mm
        measured = {
            "kind": _KIND,
            "producer": _PRODUCER,
            "basis": _BASIS,
            "component_height_mm": component_height_mm,
            "height_provenance": provenance,
            "height_source": source,
            "height_datum": datum,
            "mounting_datum_z_mm": mounting_datum_z_mm,
            "component_top_z_mm": component_top_z_mm,
            "measured_lid_plane_z_mm": lid_plane_z_mm,
            "actual_clearance_mm": actual_clearance_mm,
            "required_clearance_mm": minimum_clearance_mm,
            "tolerance_mm": tolerance_mm,
        }

        if passed:
            message = (
                f"Component height clearance '{interface_id}' passed: executed lid plane "
                f"{lid_plane_z_mm:g} mm leaves {actual_clearance_mm:g} mm above component "
                f"'{component_id}', meeting the required {minimum_clearance_mm:g} mm."
            )
            status: Literal["pass", "fail"] = "pass"
            suggested_fix = None
        else:
            shortfall_mm = minimum_clearance_mm - actual_clearance_mm
            message = (
                f"Component height clearance '{interface_id}' failed: executed lid plane "
                f"{lid_plane_z_mm:g} mm leaves {actual_clearance_mm:g} mm above component "
                f"'{component_id}', below the required {minimum_clearance_mm:g} mm by "
                f"{shortfall_mm:g} mm. Increase the enclosure height, lower the mounting "
                "datum, or use a shorter component."
            )
            status = "fail"
            suggested_fix = (
                "Increase the enclosure height, lower the mounting datum, "
                "or use a shorter component."
            )

        results.append(
            ValidationResult(
                id="vr-pending",
                check=_CHECK,
                severity="hard",
                status=status,
                target=dict(target_ids),
                measured=measured,
                message=message,
                suggested_fix=suggested_fix,
                run=run_id,
                producer=_PRODUCER,
                expected={"minimum_clearance_mm": minimum_clearance_mm},
                tolerance={"absolute_mm": tolerance_mm},
                requires_geometry_evidence=True,
            )
        )

    return results


def _failure(
    interface_id: str,
    target_ids: dict[str, str],
    run_id: str | None,
    message: str,
) -> ValidationResult:
    suggested_fix = (
        message.split("; ", maxsplit=1)[1]
        if "; " in message
        else "Correct the referenced component evidence or executed geometry, then rerun validation."
    )
    return ValidationResult(
        id="vr-pending",
        check=_CHECK,
        severity="hard",
        status="fail",
        target=dict(target_ids),
        measured={
            "kind": _KIND,
            "producer": _PRODUCER,
            "basis": _BASIS,
            "tolerance_mm": 0.0,
        },
        message=message,
        suggested_fix=suggested_fix,
        run=run_id,
        requires_geometry_evidence=True,
    )


def _iter_entities(entities: Iterable[Any] | Mapping[str, Any]) -> Iterable[Any]:
    if isinstance(entities, Mapping):
        return entities.values()
    return entities


def _index_by_id(entities: Iterable[Any] | Mapping[str, Any]) -> dict[str, Any]:
    indexed: dict[str, Any] = {}
    if isinstance(entities, Mapping):
        for key, entity in entities.items():
            entity_id = _nonempty_string(_field(entity, "id", key))
            if entity_id is not None:
                indexed[entity_id] = entity
        return indexed

    for entity in entities:
        entity_id = _nonempty_string(_field(entity, "id", _MISSING))
        if entity_id is not None:
            indexed[entity_id] = entity
    return indexed


def _is_record(value: Any) -> bool:
    return isinstance(value, Mapping) or hasattr(value, "__dict__")


def _field(value: Any, name: str, default: Any = _MISSING) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _nonempty_string(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    normalized = float(value)
    return normalized if math.isfinite(normalized) else None


def _bbox_max_z(facts: Any) -> float | None:
    if facts is None:
        return None
    bbox = _field(facts, "bbox_mm", _MISSING)
    if bbox is _MISSING:
        bbox = _field(facts, "bbox", _MISSING)
    if bbox is _MISSING:
        return None
    maximum = _field(bbox, "max", _MISSING)
    if not isinstance(maximum, (list, tuple)) or len(maximum) < 3:
        return None
    return _finite_number(maximum[2])

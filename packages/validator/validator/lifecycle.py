"""Converged engineering lifecycle derived without semantic promotion."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from design_state import ValidationResult

LIFECYCLE_SCHEMA_VERSION = "validator-lifecycle/v1"
LIFECYCLE_STAGES = (
    "executable",
    "measured",
    "mechanically_passing",
    "assembly_passing",
    "packaged",
    "physically_validated",
    "released",
)

_MECHANICAL_CHECKS = {
    "chk-solid",
    "chk-interfaces-realized",
    "chk-bbox",
    "chk-wall-thickness",
    "chk-edge-distance",
    "chk-pattern-collisions",
    "chk-hole-dia",
}
_ASSEMBLY_CHECKS = {
    "chk-screw-length",
    "chk-interference",
    "chk-screw-clearance",
    "chk-thread-engagement",
}
_ERROR_STATES = {"execution_error", "unavailable"}
_FAIL_STATES = {"fail", "unsupported"}
_UNEVALUATED_STATES = {"skip", "not_evaluated", "not_applicable"}


def _validation_stage(
    results: Sequence[ValidationResult],
    *,
    checks: set[str],
) -> dict[str, Any]:
    selected = [
        result
        for result in results
        if result.check in checks and result.severity == "hard"
    ]
    evidence_ids = [result.id for result in selected]
    statuses = {result.status for result in selected}
    if statuses & _ERROR_STATES:
        status = "error"
    elif statuses & _FAIL_STATES:
        status = "fail"
    elif not selected or statuses & _UNEVALUATED_STATES:
        status = "not_evaluated"
    elif all(result.status == "pass" for result in selected):
        status = "pass"
    else:
        status = "not_evaluated"
    return {"status": status, "evidence": evidence_ids}


def _external_stage(value: Mapping[str, Any] | None) -> dict[str, Any]:
    if value is None:
        return {"status": "not_evaluated", "evidence": []}
    raw_status = value.get("status")
    status = {
        "verified": "pass",
        "pass": "pass",
        "fail": "fail",
        "error": "error",
        "execution_error": "error",
        "not_evaluated": "not_evaluated",
    }.get(raw_status, "error")
    raw_evidence = value.get("evidence", [])
    evidence = list(raw_evidence) if isinstance(raw_evidence, list) else []
    return {"status": status, "evidence": evidence}


def derive_lifecycle(
    results: Sequence[ValidationResult],
    *,
    package_manifest: Mapping[str, Any] | None = None,
    physical_evidence: Mapping[str, Any] | None = None,
    release_evidence: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return every lifecycle stage without inferring a later stage from an earlier one."""

    executable = _validation_stage(results, checks={"chk-cad-exec"})
    measured_checks = {
        result.check
        for result in results
        if result.requires_geometry_evidence and result.check != "chk-cad-exec"
    }
    measured = _validation_stage(results, checks=measured_checks)
    mechanical = _validation_stage(results, checks=_MECHANICAL_CHECKS)
    assembly = _validation_stage(results, checks=_ASSEMBLY_CHECKS)
    packaged_claim = None
    if package_manifest is not None:
        lifecycle = package_manifest.get("lifecycle")
        if isinstance(lifecycle, Mapping):
            raw = lifecycle.get("packaged")
            if isinstance(raw, Mapping):
                packaged_claim = raw
    packaged = _external_stage(packaged_claim)
    physical = _external_stage(physical_evidence)
    released = _external_stage(release_evidence)
    if released["status"] == "pass" and any(
        stage["status"] != "pass"
        for stage in (executable, measured, mechanical, assembly, packaged, physical)
    ):
        released = {
            "status": "error",
            "evidence": released["evidence"],
            "error": "release evidence conflicts with an incomplete prerequisite stage",
        }
    stages = {
        "executable": executable,
        "measured": measured,
        "mechanically_passing": mechanical,
        "assembly_passing": assembly,
        "packaged": packaged,
        "physically_validated": physical,
        "released": released,
    }
    return {"schema_version": LIFECYCLE_SCHEMA_VERSION, "stages": stages}


__all__ = ["LIFECYCLE_SCHEMA_VERSION", "LIFECYCLE_STAGES", "derive_lifecycle"]

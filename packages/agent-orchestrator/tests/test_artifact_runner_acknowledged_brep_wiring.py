from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import cadquery as cq
from cad_runner.generated_artifact import (
    _TESSELLATION_ANGULAR_TOLERANCE,
    _TESSELLATION_TOLERANCE_MM,
)
import pytest

from agent_orchestrator import cad_verification as verification
from agent_orchestrator import verification_adapters as adapters
from agent_orchestrator.verification_adapters import (
    ARTIFACT_VERIFICATION_CONTRACT_VERSION,
    ArtifactMeasurementRunner,
)


PISTON_BRIEF = (
    "a piston for an internal combustion engine: 86 mm bore diameter, 3 ring grooves, "
    "a 22 mm wrist pin bore through the skirt, domed crown, machined from forged "
    "aluminium, overall 86 x 86 x 70 mm"
)


def _piston() -> cq.Workplane:
    outer_radius = 43.0
    interior = [
        (0.0, 60.0),
        (3.0, 60.0),
        (12.0, 59.0),
        (22.0, 57.0),
        (30.0, 54.0),
        (34.0, 52.0),
        (34.0, 0.0),
        (outer_radius, 0.0),
    ]
    crown = [
        (outer_radius, 62.0),
        (42.47, 63.24),
        (40.89, 64.47),
        (38.31, 65.63),
        (34.78, 66.70),
        (30.41, 67.66),
        (25.27, 68.47),
        (19.52, 69.13),
        (13.29, 69.61),
        (6.73, 69.90),
        (1.0, 70.0),
        (0.0, 70.0),
    ]
    piston = (
        cq.Workplane("XZ")
        .polyline([*interior, *crown])
        .close()
        .revolve(360.0, (0.0, 0.0), (0.0, 1.0))
    )
    for groove_bottom in (48.0, 53.0, 58.0):
        groove = (
            cq.Workplane("XY")
            .workplane(offset=groove_bottom)
            .circle(44.0)
            .circle(39.0)
            .extrude(2.0)
        )
        piston = piston.cut(groove)
    wrist_pin = (
        cq.Workplane("YZ")
        .center(0.0, 24.0)
        .circle(11.0)
        .extrude(90.0, both=True)
    )
    return piston.cut(wrist_pin)


def _identity(path: Path) -> tuple[str, int]:
    payload = path.read_bytes()
    return hashlib.sha256(payload).hexdigest(), len(payload)


def _artifact_model(tmp_path: Path) -> dict[str, object]:
    step_path = tmp_path / "runner-piston.step"
    stl_path = tmp_path / "runner-piston.stl"
    cq.exporters.export(_piston(), str(step_path))
    cq.exporters.export(
        cq.importers.importStep(str(step_path)),
        str(stl_path),
        # The CANONICAL tessellation, imported rather than restated. This fixture
        # hardcoded angularTolerance=0.1 while the canonical derivation uses 0.05, so
        # the STL it wrote genuinely did not match its own STEP and the binding check
        # was right to reject it -- "canonical STL does not match its contained STEP
        # derivation". Two copies of a constant that must agree, drifted. Importing
        # them means a change to the canonical value cannot silently invalidate every
        # fixture in this file.
        tolerance=_TESSELLATION_TOLERANCE_MM,
        angularTolerance=_TESSELLATION_ANGULAR_TOLERANCE,
    )
    record_path = tmp_path / "construction-record.json"
    record_path.write_bytes(b"{}\n")
    step_sha256, step_size = _identity(step_path)
    stl_sha256, stl_size = _identity(stl_path)
    record_sha256, _record_size = _identity(record_path)
    required, structural = verification.derive_generated_verification_requirements(PISTON_BRIEF)
    return {
        "construction_record_path": str(record_path),
        "construction_record_sha256": record_sha256,
        "construction_witness_path": None,
        "construction_witness_sha256": None,
        "contract_version": ARTIFACT_VERIFICATION_CONTRACT_VERSION,
        "original_brief": PISTON_BRIEF,
        "step_path": str(step_path),
        "step_sha256": step_sha256,
        "step_size_bytes": step_size,
        "stl_path": str(stl_path),
        "stl_sha256": stl_sha256,
        "stl_size_bytes": stl_size,
        "verification_checks": [
            {
                "check_id": requirement.check_id,
                "expected": dict(requirement.expected),
                "kind": requirement.kind,
                "parameters": {},
            }
            for requirement in (*required, *structural)
        ],
    }


def test_product_artifact_runner_measures_piston_assertions_directly(tmp_path: Path) -> None:
    runner = ArtifactMeasurementRunner(workspace_root=tmp_path)

    result = runner.run(
        _artifact_model(tmp_path),
        verification.ACKNOWLEDGED_GAP_CHECK_ID,
    )

    actual = result["actual"]
    assert runner.generated_cad_cache_identity()["contract_version"] == 3
    assert result["implementation_status"] == "implemented"
    assert result["method"] == "opencascade_acknowledged_feature_metrology"
    assert actual["piston_bore_diameter_mm"] == pytest.approx(86.0)
    assert actual["piston_ring_groove_count"] == 3
    assert actual["piston_wrist_pin_bore_diameter_mm"] == pytest.approx(22.0)
    assert actual["piston_domed_crown"] is True
    assert actual["one_piece_construction"] is True


def test_containment_failure_is_preserved_as_not_attempted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = "Darwin untrusted hardlink preflight failed: " + "x" * 10_000
    # The adapter imports `verify_generated_step_artifact_with_declared_structure`;
    # the bare name was renamed and this patch was left pointing at it, so
    # monkeypatch raised AttributeError before the test could exercise anything.
    # `raising=True` is the default and is what caught it -- patching a name that does
    # not exist must fail loudly, or the test silently stops testing.
    monkeypatch.setattr(
        adapters,
        "verify_generated_step_artifact_with_declared_structure",
        lambda *_args, **_kwargs: SimpleNamespace(
            ok=False,
            status="containment_error",
            error_type="ContainmentUnavailable",
            error=error,
            facts={},
        ),
    )

    result = ArtifactMeasurementRunner(workspace_root=tmp_path).run(
        _artifact_model(tmp_path),
        verification.ACKNOWLEDGED_GAP_CHECK_ID,
    )
    requirement = verification.derive_acknowledged_gap_requirements(PISTON_BRIEF)[0]
    measured = verification._evaluate_check(requirement, result)

    assert result["implementation_status"] == "not_attempted"
    assert result["method"] == "artifact_verification_unavailable_transport"
    assert result["actual"]["artifact_verification_status"] == "containment_error"
    assert result["actual"]["error_type"] == "ContainmentUnavailable"
    assert result["actual"]["error"].startswith("Darwin untrusted hardlink preflight failed")
    assert len(result["actual"]["error"]) < len(error)
    assert measured.status == "not_attempted"
    assert measured.status != "verified_wrong"


def test_a_part_matching_no_family_gets_no_observer(tmp_path) -> None:
    """An observer that does not apply must not report a failure to measure.

    The piston observer used to run as the FALLBACK whenever no family matched, so
    every unrelated part collected a piston metrology error. Measured 2026-08-01: a
    40 x 40 x 200 box briefed as "a desk leg" returned
    `_piston_brep_observation: ValueError: BREP has no outer cylindrical face`,
    because `_largest_outer_cylinder` cannot find a cylinder on a rectangular leg.

    That reads as a defect in the part rather than in the selection, and it appeared
    on real bench artifacts. No family matching is the correct answer, not a gap.
    """

    import cadquery as cq

    from agent_orchestrator.cad_verification import _acknowledged_brep_observation

    step = tmp_path / "leg.step"
    cq.exporters.export(cq.Workplane("XY").box(40, 40, 200), str(step))

    observation = _acknowledged_brep_observation(
        {"original_brief": "a desk leg", "step_path": str(step)}
    )

    assert "acknowledged_brep_metrology_errors" not in observation


def test_a_piston_brief_still_selects_the_piston_observer(tmp_path) -> None:
    """Removing the fallback must not remove the observer for briefs that do name it."""

    import cadquery as cq

    from agent_orchestrator.cad_verification import _acknowledged_brep_observation

    step = tmp_path / "notapiston.step"
    cq.exporters.export(cq.Workplane("XY").box(40, 40, 200), str(step))

    observation = _acknowledged_brep_observation(
        {"original_brief": "a piston with a domed crown", "step_path": str(step)}
    )

    # The observer ran and could not measure a cylinder on a box, which is the
    # observer doing its job on a part that genuinely is not a piston.
    assert "_piston_brep_observation" in observation["acknowledged_brep_metrology_errors"]

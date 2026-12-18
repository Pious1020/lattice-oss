from __future__ import annotations

import pytest

from agent_orchestrator import cad_verification as verification
from agent_orchestrator.generated_cad import (
    GeneratedCadExecutionError,
    _diagnostic_class_for_failure,
    _generated_verification_requirements,
    _has_required_not_verifiable,
    _reconcile_continuity_narrative,
    _repair_feedback,
    _requested_visual_feature_ids,
)

PISTON_BRIEF = (
    "a piston for an internal combustion engine: 86 mm bore, 3 ring grooves, "
    "a 22 mm wrist pin bore through the skirt, domed crown"
)
FULL_PISTON_BRIEF = PISTON_BRIEF + ", machined from forged aluminium, overall 86 x 86 x 70 mm"


def _vision_usage() -> verification.ModelUsage:
    return verification.ModelUsage(
        provider="z.ai",
        model_id="glm-5.2",
        purpose="vision_inspection",
        input_tokens=1,
        output_tokens=1,
        input_usd_per_mtok=1.2,
        output_usd_per_mtok=4.1,
    )


def test_nonvisual_piston_properties_do_not_become_visual_requirements() -> None:
    feature_ids = _requested_visual_feature_ids(FULL_PISTON_BRIEF)

    # Each visible term is its OWN feature id now, so a refusal names the feature
    # that is missing rather than failing a joined slug anonymously. The contract this
    # test exists for is unchanged: a domed crown IS a visual requirement, and the
    # non-visual properties below still must not become one.
    assert any(item.endswith("-domed") for item in feature_ids)
    assert any(item.endswith("-crown") for item in feature_ids)
    assert all("ring-grooves" not in item for item in feature_ids)
    assert all("wrist-pin-bore" not in item for item in feature_ids)
    assert all("forged" not in item and "aluminium" not in item for item in feature_ids)
    assert all("overall" not in item and "envelope" not in item for item in feature_ids)

    required, _structural = _generated_verification_requirements(FULL_PISTON_BRIEF)
    acknowledged = next(
        item for item in required if item.check_id == verification.ACKNOWLEDGED_GAP_CHECK_ID
    )
    assert acknowledged.expected["piston_ring_groove_count"] == 3
    assert acknowledged.expected["piston_wrist_pin_bore_diameter_mm"] == 22.0
    assert acknowledged.expected["material:aluminium"] is True
    assert acknowledged.expected["treatment:forged"] is True
    assert acknowledged.expected["treatment:machined"] is True


def test_piston_brief_requirements_are_explicit_and_not_silently_dropped() -> None:
    required, structural = _generated_verification_requirements(PISTON_BRIEF)

    assert [item.check_id for item in required] == [verification.ACKNOWLEDGED_GAP_CHECK_ID]
    assert dict(required[0].expected) == {
        "piston_bore_diameter_mm": 86.0,
        "piston_ring_groove_count": 3,
        "piston_wrist_pin_bore_diameter_mm": 22.0,
        "piston_domed_crown": True,
    }
    assert [item.check_id for item in structural] == [verification.ARTIFACT_INTEGRITY_CHECK_ID]
    assert structural[0].expected["minimum_solid_count"] == 1
    assert structural[0].expected["maximum_solid_count"] == 1

    measured = verification._evaluate_check(
        required[0],
        {
            "implementation_status": "implemented",
            "tool_id": verification.ACKNOWLEDGED_GAP_CHECK_ID,
            "actual": {"one_piece_construction": True},
            "method": "verifier_owned_acknowledged_requirement_ledger",
        },
    )
    assert measured.status == "not_verifiable"
    assertions = measured.actual["assertions"]
    assert set(assertions) == set(required[0].expected)
    assert all(item["status"] == "not_verifiable" for item in assertions.values())
    assert all(item["reason"] for item in assertions.values())

    report = verification.VerificationReport(
        iteration=1,
        max_iterations=5,
        required_feature_ids=("whole_artifact",),
        required_check_ids=(verification.ACKNOWLEDGED_GAP_CHECK_ID,),
        rendered_views=(),
        feature_inspections=(),
        measured_checks=(measured,),
        model_usage=(),
    )
    assert _has_required_not_verifiable(report) is True
    terminal = GeneratedCadExecutionError(
        "piston requirement is not verifiable",
        verification_report=report.to_dict(),
        repairable=False,
    )
    assert terminal.repairable is False


def test_not_verifiable_requirement_stops_before_reauthoring() -> None:
    required, _structural = _generated_verification_requirements(PISTON_BRIEF)

    class Capture:
        def capture(self, _model, _view_id):
            return b"\x89PNG\r\n\x1a\nfixture"

    class Inspector:
        def inspect(self, _brief, required_feature_ids, _views):
            return verification.VisionInspection(
                features=tuple(
                    verification.FeatureInspection(
                        feature_id=feature_id,
                        status="pass",
                        note="fixture visual pass",
                    )
                    for feature_id in required_feature_ids
                ),
                usage=verification.ModelUsage(
                    provider="z.ai",
                    model_id="glm-5.2",
                    purpose="vision_inspection",
                    input_tokens=1,
                    output_tokens=1,
                    input_usd_per_mtok=1.2,
                    output_usd_per_mtok=4.1,
                ),
            )

    class Measurements:
        def run(self, _model, check_id):
            return {
                "implementation_status": "implemented",
                "tool_id": check_id,
                "actual": {"one_piece_construction": True},
                "method": "verifier_owned_acknowledged_requirement_ledger",
            }

    class Reauthor:
        calls = 0

        def rewrite(self, *_args):
            self.calls += 1
            raise AssertionError("not_verifiable must not trigger reauthoring")

    reauthor = Reauthor()
    report = verification.CADVerificationLoop(
        capture=Capture(),
        inspector=Inspector(),
        measurements=Measurements(),
        reauthor=reauthor,
        max_iterations=5,
    ).run(
        brief=PISTON_BRIEF,
        model={},
        required_feature_ids=("whole_artifact",),
        required_checks=required,
    )

    assert report.iteration == 1
    assert report.success is False
    assert report.measured_checks[0].status == "not_verifiable"
    assert reauthor.calls == 0


def test_visual_not_verifiable_stops_without_repairing_the_part() -> None:
    class Capture:
        def capture(self, _model, _view_id):
            return b"\x89PNG\r\n\x1a\nfixture"

    class Inspector:
        def inspect(self, _brief, required_feature_ids, _views):
            return verification.VisionInspection(
                features=tuple(
                    verification.FeatureInspection(
                        feature_id=feature_id,
                        status="not_verifiable",
                        note="material and process cannot be determined from renders",
                    )
                    for feature_id in required_feature_ids
                ),
                usage=_vision_usage(),
            )

    class Measurements:
        def run(self, _model, check_id):
            return {
                "implementation_status": "implemented",
                "tool_id": check_id,
                "actual": {
                    "is_valid": True,
                    "solid_count": 1,
                    "volume_mm3": 1_000.0,
                    "watertight": True,
                },
                "method": "opencascade_independent_step_and_canonical_stl",
            }

    class Reauthor:
        calls = 0

        def rewrite(self, *_args):
            self.calls += 1
            raise AssertionError("visual uncertainty is not an authoring defect")

    reauthor = Reauthor()
    requirement = verification.CheckRequirement(
        verification.ARTIFACT_INTEGRITY_CHECK_ID,
        {"minimum_solid_count": 1, "maximum_solid_count": 1},
        verification.ARTIFACT_INTEGRITY_CHECK_ID,
    )
    report = verification.CADVerificationLoop(
        capture=Capture(),
        inspector=Inspector(),
        measurements=Measurements(),
        reauthor=reauthor,
        max_iterations=5,
    ).run(
        brief=FULL_PISTON_BRIEF,
        model={},
        required_feature_ids=("requested-05-machined-from-forged-aluminium",),
        required_checks=(requirement,),
    )

    assert report.feature_inspections[0].status == "not_verifiable"
    assert report.success is False
    assert report.iteration == 1
    assert reauthor.calls == 0
    transported = verification.truthful_completion_report(report.to_dict())
    assert transported.feature_inspections[0].status == "not_verifiable"


def test_measured_envelope_overrides_visual_absence_of_scale() -> None:
    class Capture:
        def capture(self, _model, _view_id):
            return b"\x89PNG\r\n\x1a\nfixture"

    class Inspector:
        def inspect(self, _brief, required_feature_ids, _views):
            return verification.VisionInspection(
                features=tuple(
                    verification.FeatureInspection(
                        feature_id=feature_id,
                        status="fail",
                        note="renders contain no ruler or dimensional annotations",
                    )
                    for feature_id in required_feature_ids
                ),
                usage=_vision_usage(),
            )

    class Measurements:
        def run(self, _model, check_id):
            return {
                "implementation_status": "implemented",
                "tool_id": check_id,
                "actual": {"size_mm": [86.0, 86.0, 70.0]},
                "method": "opencascade_solid_bounding_box",
            }

    class Reauthor:
        calls = 0

        def rewrite(self, *_args):
            self.calls += 1
            raise AssertionError("passing metrology must outrank visual scale absence")

    reauthor = Reauthor()
    requirement = verification.CheckRequirement(
        "overall_envelope",
        {"size_mm": [86.0, 86.0, 70.0], "tolerance_mm": 0.1},
        "overall_envelope",
    )
    report = verification.CADVerificationLoop(
        capture=Capture(),
        inspector=Inspector(),
        measurements=Measurements(),
        reauthor=reauthor,
        max_iterations=5,
    ).run(
        brief=FULL_PISTON_BRIEF,
        model={},
        required_feature_ids=("requested-06-overall-86-x-86-x-70-mm",),
        required_checks=(requirement,),
    )

    assert report.success is True
    assert report.feature_inspections[0].status == "pass"
    assert "measured overall-envelope evidence" in report.feature_inspections[0].note
    assert report.measured_checks[0].status == "pass"
    assert reauthor.calls == 0


def test_repair_feedback_contains_only_established_defects() -> None:
    report = verification.VerificationReport(
        iteration=1,
        max_iterations=1,
        required_feature_ids=("material", "ring-grooves"),
        required_check_ids=("unmeasured-process",),
        rendered_views=(),
        feature_inspections=(
            verification.FeatureInspection(
                "material",
                "not_verifiable",
                "material cannot be determined from renders",
            ),
            verification.FeatureInspection(
                "ring-grooves",
                "fail",
                "only one of three grooves is visible",
            ),
        ),
        measured_checks=(
            verification.MeasuredCheck(
                check_id="unmeasured-process",
                tool_id="unmeasured-process",
                status="not_verifiable",
                expected={},
                actual={},
                method="no_available_metrology",
                message="process cannot be measured",
            ),
        ),
        model_usage=(),
    )

    feedback = _repair_feedback(report)

    assert "only one of three grooves is visible" in feedback
    assert "material cannot be determined" not in feedback
    assert "process cannot be measured" not in feedback


def test_repair_feedback_uses_unambiguous_authored_source_location() -> None:
    report = verification.VerificationReport(
        iteration=1,
        max_iterations=2,
        required_feature_ids=("whole_artifact",),
        required_check_ids=("hole_pattern_metrology",),
        rendered_views=(),
        feature_inspections=(
            verification.FeatureInspection("whole_artifact", "pass", "visible"),
        ),
        measured_checks=(
            verification.MeasuredCheck(
                check_id="hole_pattern_metrology",
                tool_id="hole_pattern_metrology",
                status="verified_wrong",
                expected={"bolt_circle_diameter_mm": 100.0},
                actual={"bolt_circle_diameter_mm": 98.0},
                method="opencascade_hole_pattern_metrology",
                message="bolt circle measured 98 mm instead of 100 mm",
            ),
        ),
        model_usage=(),
    )

    feedback = _repair_feedback(
        report,
        source="bolt_circle_diameter_mm = 100.0\n",
    )

    assert "check hole_pattern_metrology at source 1:0" in feedback


def test_repair_feedback_rejects_a_reauthor_request_without_a_defect() -> None:
    report = verification.VerificationReport(
        iteration=1,
        max_iterations=2,
        required_feature_ids=("whole_artifact",),
        required_check_ids=(verification.ARTIFACT_INTEGRITY_CHECK_ID,),
        rendered_views=(),
        feature_inspections=(
            verification.FeatureInspection("whole_artifact", "pass", "visible"),
        ),
        measured_checks=(
            verification.MeasuredCheck(
                check_id=verification.ARTIFACT_INTEGRITY_CHECK_ID,
                tool_id=verification.ARTIFACT_INTEGRITY_CHECK_ID,
                status="not_run",
                expected={},
                actual={},
                method="",
                message="measurement adapter did not return evidence",
            ),
        ),
        model_usage=(),
    )

    assert report.authoring_defect_established is False
    with pytest.raises(
        verification.VerificationContractError,
        match="requires an established authoring defect",
    ):
        _repair_feedback(report)


def test_verification_gap_without_a_defect_stops_before_reauthoring() -> None:
    class Capture:
        def capture(self, _model, _view_id):
            return b"\x89PNG\r\n\x1a\nfixture"

    class Inspector:
        def inspect(self, _brief, required_feature_ids, _views):
            return verification.VisionInspection(
                features=tuple(
                    verification.FeatureInspection(feature_id, "pass", "visible")
                    for feature_id in required_feature_ids
                ),
                usage=_vision_usage(),
            )

    class Measurements:
        def run(self, _model, check_id):
            if check_id == "overall_envelope":
                return {
                    "implementation_status": "implemented",
                    "tool_id": check_id,
                    "actual": {"size_mm": [140.0, 140.0, 6.0]},
                    "method": "opencascade_solid_bounding_box",
                }
            return {
                "implementation_status": "error",
                "message": "artifact verifier unavailable",
            }

    class Reauthor:
        calls = 0

        def rewrite(self, *_args):
            self.calls += 1
            raise AssertionError("a verifier outage is not an authoring defect")

    reauthor = Reauthor()
    report = verification.CADVerificationLoop(
        capture=Capture(),
        inspector=Inspector(),
        measurements=Measurements(),
        reauthor=reauthor,
        max_iterations=2,
    ).run(
        brief="a 140 x 140 x 6 mm mounting plate",
        model={},
        required_feature_ids=("whole_artifact",),
        required_checks=(
            verification.CheckRequirement(
                "overall_envelope",
                {"size_mm": [140.0, 140.0, 6.0], "tolerance_mm": 0.1},
                "bounding_box",
            ),
        ),
        structural_checks=(
            verification.CheckRequirement(
                verification.ARTIFACT_INTEGRITY_CHECK_ID,
                {
                    "minimum_solid_count": 1,
                    "maximum_solid_count": 1,
                    "minimum_volume_mm3": 0.0,
                    "require_valid": True,
                    "require_watertight": True,
                },
                verification.ARTIFACT_INTEGRITY_CHECK_ID,
            ),
        ),
    )

    assert report.success is False
    assert report.authoring_defect_established is False
    assert report.missing_or_failed == ("check:artifact_integrity:not_run",)
    assert report.iteration == 1
    assert reauthor.calls == 0


def test_malformed_construction_witness_routes_as_a_source_schema_defect() -> None:
    classification = _diagnostic_class_for_failure(
        "generated construction witness declaration is malformed: construction witness "
        "`witnesses` array is empty; omit the marked docstring when no supported locator exists"
    )

    assert classification.value == "output_schema_violation"


def test_generic_structural_path_still_requires_exactly_one_solid() -> None:
    required, structural = _generated_verification_requirements("a rectangular mounting plate")

    assert structural == ()
    assert len(required) == 1
    assert required[0].check_id == verification.ARTIFACT_INTEGRITY_CHECK_ID
    assert required[0].expected["maximum_solid_count"] == 1


def test_four_disconnected_solids_fail_single_part_integrity() -> None:
    _required, structural = _generated_verification_requirements(PISTON_BRIEF)
    integrity = verification._evaluate_check(
        structural[0],
        {
            "implementation_status": "implemented",
            "tool_id": verification.ARTIFACT_INTEGRITY_CHECK_ID,
            "actual": {
                "is_valid": True,
                "solid_count": 4,
                "volume_mm3": 25_000.0,
                "watertight": True,
            },
            "method": "opencascade_independent_step_and_canonical_stl",
        },
    )

    assert integrity.status == "fail"
    assert integrity.actual["solid_count"] == 4


def test_fragmented_measurement_overrides_continuity_narrative() -> None:
    feature = verification.FeatureInspection(
        feature_id="whole_artifact",
        status="pass",
        note="The views show a single, continuous solid volume.",
    )
    integrity = verification.MeasuredCheck(
        check_id=verification.ARTIFACT_INTEGRITY_CHECK_ID,
        tool_id=verification.ARTIFACT_INTEGRITY_CHECK_ID,
        status="fail",
        expected={"minimum_solid_count": 1, "maximum_solid_count": 1},
        actual={"solid_count": 4},
        method="opencascade_independent_step_and_canonical_stl",
    )
    report = verification.VerificationReport(
        iteration=1,
        max_iterations=1,
        required_feature_ids=("whole_artifact",),
        required_check_ids=(verification.ACKNOWLEDGED_GAP_CHECK_ID,),
        rendered_views=(),
        feature_inspections=(feature,),
        measured_checks=(integrity,),
        model_usage=(),
    )

    reconciled = _reconcile_continuity_narrative(report)

    assert reconciled.feature_inspections[0].note == (
        "Measured artifact contains 4 solids; single-part continuity is not established."
    )
    assert "single, continuous solid volume" not in (reconciled.feature_inspections[0].note)

from __future__ import annotations

import hashlib

import pytest
from assembly_graph import (
    BoundedMotionInterval,
    ClosureDeclarationSet,
    ClosureFeatureReference,
    MatingEngagementRelationship,
    MotionRelationship,
    ObstructionRelationship,
    RegionInterval,
    StaticRegionRelationship,
    VerdictStatus,
    verify_relation_derived_closure,
)

RETAINED_ARTIFACTS = {
    "connecting_rod": "90245f38ef9f6a25c6a1a7e9be43a48ade2dc50237aacf5a8b1e447db28df5a6",
    "crankcase": "767ac5b79fb6c7747cb9c6e652cd448f357b158fc9ac04f80f520a39f38ad9ff",
    "crankshaft_throw": "7921a3a4f8c1a939521e8259c7d440ee4cb47ecb9625d7937b27068c5e0b574c",
    "cylinder_liner": "a2efd90f4dd04431b7fdb32fcc61bfcd920e14f248f169c16b6aaca4ce728413",
    "piston": "0724c2b8d02f864ec426f6bede1f700f2339a014299c67a9d54aeead79f01a9f",
    "wrist_pin": "483b930e0a3ba93d7789383c5ee3fcd43608e5c325b4704d95c1104936b5a97c",
}
CORRECTED_ARTIFACTS = {
    **RETAINED_ARTIFACTS,
    "crankcase": hashlib.sha256(b"corrected-static-boundary-217-mm").hexdigest(),
    "cylinder_liner": hashlib.sha256(b"corrected-guide-extent-67-to-217-mm").hexdigest(),
}
SOURCE_SHA256 = "9" * 64


def _ref(component_id: str, feature_id: str) -> ClosureFeatureReference:
    return ClosureFeatureReference(component_id, feature_id)


def _closure_case(
    *,
    artifacts: dict[str, str],
    upper_boundary_mm: float,
    guide_bottom_mm: float,
) -> ClosureDeclarationSet:
    frame = "measured-main-axis-frame"
    motions = (
        MotionRelationship(
            id="piston-full-travel",
            feature_ref=_ref("piston", "outer_envelope"),
            artifact_sha256=artifacts["piston"],
            frame_id=frame,
            configuration_variable="input-angle",
            configuration_range=(0.0, 720.0),
            intervals=(BoundedMotionInterval("axial", 106.0, 146.0, 176.0, 216.0, 70.0),),
            bounds_method="certified-closed-form-extrema-from-measured-joint-relations",
            continuous_certified=True,
        ),
        MotionRelationship(
            id="rotating-member-full-sweep",
            feature_ref=_ref("crankshaft_throw", "solid_envelope"),
            artifact_sha256=artifacts["crankshaft_throw"],
            frame_id=frame,
            configuration_variable="input-angle",
            configuration_range=(0.0, 720.0),
            intervals=(
                BoundedMotionInterval("radial", 0.0, 0.0, 50.0, 50.0, 50.0),
                BoundedMotionInterval("axial", -50.0, -50.0, 50.0, 50.0, 100.0),
            ),
            bounds_method="certified-swept-solid-support-bounds",
            continuous_certified=True,
        ),
        MotionRelationship(
            id="linked-member-full-sweep",
            feature_ref=_ref("connecting_rod", "solid_envelope"),
            artifact_sha256=artifacts["connecting_rod"],
            frame_id=frame,
            configuration_variable="input-angle",
            configuration_range=(0.0, 720.0),
            intervals=(
                BoundedMotionInterval("radial", 0.0, 0.0, 54.0, 54.0, 54.0),
                BoundedMotionInterval("axial", -54.0, -54.0, 54.0, 54.0, 108.0),
            ),
            bounds_method="certified-conservative-link-sweep-bounds",
            continuous_certified=True,
        ),
    )
    static_regions = (
        StaticRegionRelationship(
            id="upper-static-body",
            feature_ref=_ref("crankcase", "upper_boundary"),
            artifact_sha256=artifacts["crankcase"],
            frame_id=frame,
            intervals=(RegionInterval("axial", upper_boundary_mm, None),),
            measurement_method="measured-static-boundary-half-space",
        ),
        StaticRegionRelationship(
            id="guide-body",
            feature_ref=_ref("cylinder_liner", "bore_and_wall_extent"),
            artifact_sha256=artifacts["cylinder_liner"],
            frame_id=frame,
            intervals=(
                RegionInterval("radial", 43.00875, None),
                RegionInterval("axial", guide_bottom_mm, upper_boundary_mm),
            ),
            measurement_method="measured-annular-solid-bounds",
        ),
    )
    return ClosureDeclarationSet(
        static_regions=static_regions,
        motions=motions,
        obstructions=(
            ObstructionRelationship(
                id="deck-clearance",
                motion_relationship_id="piston-full-travel",
                static_region_relationship_id="upper-static-body",
                clearance_dimension_ids=("axial",),
                minimum_clearance_mm=1.0,
            ),
            ObstructionRelationship(
                id="liner-extent-vs-rotating-sweep",
                motion_relationship_id="rotating-member-full-sweep",
                static_region_relationship_id="guide-body",
                clearance_dimension_ids=("radial", "axial"),
            ),
            ObstructionRelationship(
                id="liner-extent-vs-linked-sweep",
                motion_relationship_id="linked-member-full-sweep",
                static_region_relationship_id="guide-body",
                clearance_dimension_ids=("radial", "axial"),
            ),
        ),
        mating_engagements=(
            MatingEngagementRelationship(
                id="piston-liner-engagement",
                motion_relationship_id="piston-full-travel",
                static_region_relationship_id="guide-body",
                functional_role="continuous_linear_guidance",
                engagement_dimension_id="axial",
                minimum_engagement_mm=1.0,
            ),
        ),
    )


def _by_suffix(evidence, suffix: str):
    return next(item for item in evidence.verdicts if item.check_id.endswith(suffix))


def test_known_bad_retained_set_names_and_quantifies_whole_set_violations() -> None:
    result = verify_relation_derived_closure(
        _closure_case(
            artifacts=RETAINED_ARTIFACTS,
            upper_boundary_mm=100.0,
            guide_bottom_mm=-50.0,
        ),
        expected_artifact_sha256=RETAINED_ARTIFACTS,
        source_evidence_sha256=SOURCE_SHA256,
    )

    deck = _by_suffix(result, "deck-clearance")
    rotating = _by_suffix(result, "liner-extent-vs-rotating-sweep")
    linked = _by_suffix(result, "liner-extent-vs-linked-sweep")
    engagement = _by_suffix(result, "piston-liner-engagement")

    assert result.status is VerdictStatus.VERIFIED_WRONG
    assert deck.status is VerdictStatus.VERIFIED_WRONG
    assert deck.observed["by_dimension"]["axial"]["overlap_depth_mm"] == pytest.approx(116.0)
    assert deck.observed["by_dimension"]["axial"]["required_separation_mm"] == pytest.approx(117.0)
    assert rotating.observed["by_dimension"]["radial"]["overlap_depth_mm"] == pytest.approx(6.99125)
    assert rotating.observed["by_dimension"]["axial"]["overlap_depth_mm"] == pytest.approx(100.0)
    assert linked.observed["by_dimension"]["axial"]["overlap_depth_mm"] == pytest.approx(104.0)
    assert engagement.status is VerdictStatus.VERIFIED_WRONG
    assert engagement.observed["guaranteed_minimum_engagement_mm"] == 0.0
    assert engagement.observed["disengaged_entire_motion_range"] is True
    assert engagement.observed["closest_separation_while_disengaged_mm"] == pytest.approx(6.0)
    assert result.to_dict()["canonical_sha256"] == result.canonical_sha256


def test_corrected_217_boundary_and_67_guide_bottom_pass_same_generic_constraints() -> None:
    result = verify_relation_derived_closure(
        _closure_case(
            artifacts=CORRECTED_ARTIFACTS,
            upper_boundary_mm=217.0,
            guide_bottom_mm=67.0,
        ),
        expected_artifact_sha256=CORRECTED_ARTIFACTS,
        source_evidence_sha256=SOURCE_SHA256,
    )

    deck = _by_suffix(result, "deck-clearance")
    rotating = _by_suffix(result, "liner-extent-vs-rotating-sweep")
    linked = _by_suffix(result, "liner-extent-vs-linked-sweep")
    engagement = _by_suffix(result, "piston-liner-engagement")

    assert result.status is VerdictStatus.VERIFIED_CORRECT
    assert deck.observed["best_separating_dimension_clearance_mm"] == pytest.approx(1.0)
    assert rotating.observed["by_dimension"]["axial"]["signed_clearance_mm"] == pytest.approx(17.0)
    assert linked.observed["by_dimension"]["axial"]["signed_clearance_mm"] == pytest.approx(13.0)
    assert engagement.observed["guaranteed_minimum_engagement_mm"] > 0.0
    assert engagement.observed["disengaged_entire_motion_range"] is False


def test_missing_or_stale_relationship_evidence_fails_closed() -> None:
    absent = verify_relation_derived_closure(
        None,
        expected_artifact_sha256=RETAINED_ARTIFACTS,
        source_evidence_sha256=SOURCE_SHA256,
    )
    stale_artifacts = {**RETAINED_ARTIFACTS, "piston": "0" * 64}
    stale = verify_relation_derived_closure(
        _closure_case(
            artifacts=RETAINED_ARTIFACTS,
            upper_boundary_mm=217.0,
            guide_bottom_mm=67.0,
        ),
        expected_artifact_sha256=stale_artifacts,
        source_evidence_sha256=SOURCE_SHA256,
    )

    assert absent.status is VerdictStatus.NOT_VERIFIABLE
    assert "static regions" in absent.verdicts[0].reason
    assert stale.status is VerdictStatus.NOT_VERIFIABLE
    assert "stale" in stale.verdicts[0].reason


def test_positive_clearance_cannot_pass_a_declared_non_engaged_linear_mate() -> None:
    result = verify_relation_derived_closure(
        _closure_case(
            artifacts=RETAINED_ARTIFACTS,
            upper_boundary_mm=100.0,
            guide_bottom_mm=-50.0,
        ),
        expected_artifact_sha256=RETAINED_ARTIFACTS,
        source_evidence_sha256=SOURCE_SHA256,
    )
    engagement = _by_suffix(result, "piston-liner-engagement")

    assert engagement.status is VerdictStatus.VERIFIED_WRONG
    assert "disengaged for the entire" in engagement.reason
    assert engagement.observed["closest_separation_while_disengaged_mm"] == pytest.approx(6.0)


def test_same_constraints_apply_to_long_travel_robot_slide_and_frame() -> None:
    artifacts = {"carriage": "1" * 64, "rail": "2" * 64, "frame": "3" * 64}
    motion = MotionRelationship(
        id="carriage-travel",
        feature_ref=_ref("carriage", "bearing_block"),
        artifact_sha256=artifacts["carriage"],
        frame_id="robot-frame",
        configuration_variable="extension",
        configuration_range=(0.0, 80.0),
        intervals=(BoundedMotionInterval("travel-axis", 0.0, 80.0, 20.0, 100.0, 20.0),),
        bounds_method="certified-prismatic-joint-bounds",
        continuous_certified=True,
    )
    declarations = ClosureDeclarationSet(
        static_regions=(
            StaticRegionRelationship(
                id="guide-rail",
                feature_ref=_ref("rail", "guide_span"),
                artifact_sha256=artifacts["rail"],
                frame_id="robot-frame",
                intervals=(RegionInterval("travel-axis", 0.0, 100.0),),
                measurement_method="measured-guide-span",
            ),
            StaticRegionRelationship(
                id="frame-keep-out",
                feature_ref=_ref("frame", "cross_member"),
                artifact_sha256=artifacts["frame"],
                frame_id="robot-frame",
                intervals=(RegionInterval("travel-axis", 95.0, None),),
                measurement_method="measured-frame-half-space",
            ),
        ),
        motions=(motion,),
        obstructions=(
            ObstructionRelationship(
                id="carriage-vs-frame",
                motion_relationship_id="carriage-travel",
                static_region_relationship_id="frame-keep-out",
                clearance_dimension_ids=("travel-axis",),
            ),
        ),
        mating_engagements=(
            MatingEngagementRelationship(
                id="carriage-guide-engagement",
                motion_relationship_id="carriage-travel",
                static_region_relationship_id="guide-rail",
                functional_role="continuous_linear_guidance",
                engagement_dimension_id="travel-axis",
                minimum_engagement_mm=5.0,
            ),
        ),
    )

    result = verify_relation_derived_closure(
        declarations,
        expected_artifact_sha256=artifacts,
        source_evidence_sha256="4" * 64,
    )

    assert result.status is VerdictStatus.VERIFIED_WRONG
    assert _by_suffix(result, "carriage-vs-frame").status is VerdictStatus.VERIFIED_WRONG
    engagement = _by_suffix(result, "carriage-guide-engagement")
    assert engagement.status is VerdictStatus.VERIFIED_CORRECT
    assert engagement.observed["guaranteed_minimum_engagement_mm"] == pytest.approx(20.0)

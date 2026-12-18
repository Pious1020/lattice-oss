from __future__ import annotations

import pytest

from decomposition import (
    ClaimMeasurement,
    DecompositionEngine,
    DecompositionNode,
    NodeStatus,
    StepVerificationEvidence,
)


_BRACKET_FACTS = {
    "overall_length_mm": 120,
    "overall_width_mm": 80,
    "overall_height_mm": 60,
    "thickness_mm": 6,
    "shaft_bore_diameter_mm": 20,
    "shaft_bore_center_x_mm": 60,
    "shaft_bore_center_y_mm": 30,
    "mount_hole_diameter_mm": 8,
    "mount_hole_spacing_mm": 90,
    "dimensional_tolerance_mm": 0.05,
}


def test_plane_engine_tree_names_questions_and_refusal_basis() -> None:
    result = DecompositionEngine().decompose("make me a plane engine")

    assert result.root.status == NodeStatus.DECOMPOSED
    assert [child.status for child in result.root.children] == [
        NodeStatus.REFUSED_UNVERIFIABLE,
        NodeStatus.NEEDS_INPUT,
        NodeStatus.NEEDS_INPUT,
        NodeStatus.DECOMPOSED,
    ]
    assert result.summary.built_and_verified == 0
    assert result.summary.needs_input == 2
    assert result.summary.refused_unverifiable == 6
    assert result.summary.complete is False
    assert len(result.summary.refusals) == 6
    reasons = {path: reason for path, reason in result.summary.refusals}
    assert any("no metrology for aerofoil section laws" in reason for reason in reasons.values())
    assert any(
        "not expressible in the registered archetype kernel path" in reason
        for reason in reasons.values()
    )
    assert any(
        "no thermodynamic or combustion domain basis" in reason for reason in reasons.values()
    )
    assert any("no rotor-dynamic or bearing-life basis" in reason for reason in reasons.values())
    assert any("no control-system, hazard-analysis" in reason for reason in reasons.values())
    assert "supplying an architecture would not unlock" in result.root.children[0].refusal_reason
    assert "not an engine BOM" in result.root.decomposition_basis
    assert "Summary: 0 built and verified, 2 awaiting input, 6 refused." in result.render()


@pytest.mark.parametrize(
    "brief",
    [
        "make me an airplane engine",
        "design a single-spool turbojet with shaft, bearings, and casing",
    ],
)
def test_airplane_and_turbojet_wording_reaches_engine_boundary(brief: str) -> None:
    result = DecompositionEngine().decompose(brief)

    assert result.root.status == NodeStatus.DECOMPOSED
    assert result.root.node_id == "aircraft-engine"
    assert result.summary.refused_unverifiable == 6
    assert "not an engine BOM" in result.root.decomposition_basis


def test_subordinate_shaft_does_not_reclassify_whole_request() -> None:
    result = DecompositionEngine().decompose(
        "design a test fixture with shaft, bearings, and housing"
    )

    assert result.root.status == NodeStatus.REFUSED_UNVERIFIABLE
    assert result.root.node_id == "request"
    assert "no verified decomposition basis" in result.root.refusal_reason


def test_bounded_plane_answers_resolve_questions_without_claiming_core_success() -> None:
    result = DecompositionEngine().decompose(
        "make me a plane engine",
        facts={
            "engine_architecture": "electric",
            "operating_envelope": {
                "power_kw": 75,
                "speed_rpm": 2400,
                "altitude_m": 3000,
                "energy_source": "battery",
                "duty_cycle": "continuous",
                "certification_target": "experimental",
            },
            "include_mounting_bracket": False,
            "include_shaft": False,
        },
    )

    assert result.summary.needs_input == 0
    assert result.summary.refused_unverifiable == 6
    assert "stated 'electric' architecture" in result.root.children[0].refusal_reason


def test_modest_bracket_asks_for_bounded_inputs_instead_of_refusing() -> None:
    result = DecompositionEngine().decompose("make a motor mount bracket with a shaft bore")

    assert result.root.status == NodeStatus.NEEDS_INPUT
    assert result.summary.needs_input == 1
    assert result.summary.refused_unverifiable == 0
    assert "shaft_bore_diameter_mm" in result.root.question
    assert "mount_hole_spacing_mm" in result.root.question


def test_complete_leaf_is_built_only_with_matching_bound_step_evidence() -> None:
    def build_and_verify(request):
        return StepVerificationEvidence(
            step_artifact_id="artifact.fixture.bracket.step",
            step_sha256="a" * 64,
            measurements=tuple(
                ClaimMeasurement(
                    verification_id=f"verification.fixture.{claim.claim_id}",
                    claim_id=claim.claim_id,
                    observed_value=claim.expected_value,
                    unit=claim.unit,
                    method="fixture dimensional metrology",
                )
                for claim in request.claims
            ),
        )

    result = DecompositionEngine(build_and_verify=build_and_verify).decompose(
        "make a motor mount bracket with a shaft bore",
        facts=_BRACKET_FACTS,
    )

    assert result.root.status == NodeStatus.BUILT_AND_VERIFIED
    assert result.status == NodeStatus.BUILT_AND_VERIFIED
    assert result.summary.complete is True
    assert result.root.evidence is not None
    assert result.root.evidence.step_artifact_id == "artifact.fixture.bracket.step"
    assert result.root.evidence.step_sha256 == "a" * 64


def test_complete_geometry_without_adapter_is_visibly_refused() -> None:
    result = DecompositionEngine().decompose(
        "make a motor mount bracket with a shaft bore",
        facts=_BRACKET_FACTS,
    )

    assert result.root.status == NodeStatus.REFUSED_UNVERIFIABLE
    assert result.status != NodeStatus.BUILT_AND_VERIFIED
    assert result.root.evidence is None
    assert "geometry and metrology were not run" in result.root.refusal_reason


def test_out_of_tolerance_measurement_cannot_create_verified_node() -> None:
    def build_and_verify(request):
        return StepVerificationEvidence(
            step_artifact_id="artifact.fixture.bracket.step",
            step_sha256="b" * 64,
            measurements=tuple(
                ClaimMeasurement(
                    verification_id=f"verification.fixture.{claim.claim_id}",
                    claim_id=claim.claim_id,
                    observed_value=(
                        claim.expected_value + 1
                        if claim.claim_id == "shaft_bore_diameter_mm"
                        else claim.expected_value
                    ),
                    unit=claim.unit,
                    method="fixture dimensional metrology",
                )
                for claim in request.claims
            ),
        )

    result = DecompositionEngine(build_and_verify=build_and_verify).decompose(
        "make a motor mount bracket with a shaft bore",
        facts=_BRACKET_FACTS,
    )

    assert result.root.status == NodeStatus.REFUSED_UNVERIFIABLE
    assert "outside claim tolerance" in result.root.refusal_reason
    assert result.root.evidence is None


def test_kernel_failure_is_a_visible_leaf_refusal() -> None:
    def build_and_verify(_request):
        raise RuntimeError("OpenCascade kernel failure while creating the bracket solid")

    result = DecompositionEngine(build_and_verify=build_and_verify).decompose(
        "make a motor mount bracket with a shaft bore",
        facts=_BRACKET_FACTS,
    )

    assert result.root.status == NodeStatus.REFUSED_UNVERIFIABLE
    assert result.summary.refused_unverifiable == 1
    assert "OpenCascade kernel failure" in result.root.refusal_reason
    assert result.root.evidence is None


def test_built_status_cannot_be_constructed_without_evidence() -> None:
    with pytest.raises(ValueError, match="requires claims and STEP evidence"):
        DecompositionNode(
            node_id="bad",
            name="unsupported green",
            status=NodeStatus.BUILT_AND_VERIFIED,
        )


def test_unknown_request_refuses_without_inventing_children() -> None:
    result = DecompositionEngine().decompose("make me a warp drive")

    assert result.root.status == NodeStatus.REFUSED_UNVERIFIABLE
    assert result.root.children == ()
    assert result.root.refusal_reason.startswith("no verified decomposition basis")

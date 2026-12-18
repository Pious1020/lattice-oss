from __future__ import annotations

from engineering_workspaces.publication import (
    CheckStatus,
    PublicationGate,
    PublicationStatus,
)

# §155: a quantitative constraint with no targeted measurement is a coverage
# gap, not a defect. It must publish PRELIMINARY -- visible and uncredited --
# instead of refusing outright, while a measurement that RAN AND FAILED must
# still block. These tests pin the gate side of that distinction.

_STRUCTURAL = {
    "source_policy": CheckStatus.PASS,
    "compilation": CheckStatus.PASS,
    "geometry": CheckStatus.PASS,
    "topology": CheckStatus.PASS,
    "identity": CheckStatus.PASS,
}


def _candidate(checks: dict[str, CheckStatus]):
    from engineering_workspaces.publication import (
        PublicationCandidate,
        RequirementEvidenceRule,
    )

    return PublicationCandidate(
        candidate_id="candidate-preliminary",
        revision_id="revision-preliminary",
        checks=dict(checks),
        requirements=(
            RequirementEvidenceRule(
                requirement_id="requirement-envelope",
                accepted_evidence_types=("structured_measurement",),
                accepted_methods=("independent deterministic fixture",),
                required_criterion_ids=("criterion-envelope",),
            ),
        ),
        evidence=(),
        artifact_hashes={},
    )


def test_preliminary_does_not_require_measurements() -> None:
    required = PublicationGate._REQUIRED_CHECKS[PublicationStatus.PRELIMINARY]

    # This is the property the coverage-gap path depends on: an unmeasured
    # quantity must not bar PRELIMINARY, while structure still must hold.
    assert "measurements" not in required
    assert {"source_policy", "compilation", "geometry", "topology", "identity"} <= required


def test_verified_status_still_requires_measurements() -> None:
    required = PublicationGate._REQUIRED_CHECKS[
        PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS
    ]

    # A coverage gap must never be able to reach the verified claim.
    assert "measurements" in required


def test_preliminary_is_weaker_than_verified() -> None:
    preliminary = PublicationGate._REQUIRED_CHECKS[PublicationStatus.PRELIMINARY]
    verified = PublicationGate._REQUIRED_CHECKS[
        PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS
    ]

    assert preliminary < verified


def test_failed_structural_check_blocks_even_preliminary() -> None:
    checks = dict(_STRUCTURAL)
    checks["geometry"] = CheckStatus.FAIL

    decision = PublicationGate().evaluate(
        _candidate(checks),
        requested_status=PublicationStatus.PRELIMINARY,
    )

    # Downgrading the status must not become a way to publish broken geometry.
    assert not decision.allowed

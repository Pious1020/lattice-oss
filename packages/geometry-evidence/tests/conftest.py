from __future__ import annotations

import sys
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE_ROOT))

from geometry_evidence import (  # noqa: E402
    Applicability,
    ArtifactIdentity,
    Coverage,
    CoverageKind,
    EvidenceStatus,
    ExpectedCondition,
    ExpectedOperator,
    MeasurementEvidence,
    MeasurementMethod,
    MethodKind,
    ObservationKind,
    ObservedValue,
    Provenance,
    ProvenanceKind,
    SubjectRef,
    Tolerance,
    TopologyKind,
    TopologyReference,
    Uncertainty,
    UncertaintyKind,
)


@pytest.fixture
def artifact() -> ArtifactIdentity:
    return ArtifactIdentity.from_bytes(
        artifact_id="art-part-step",
        kind="step",
        content=b"ISO-10303-21; measured part bytes",
    )


@pytest.fixture
def subject() -> SubjectRef:
    return SubjectRef(
        generation_id="gen-0007",
        entity_id="cmp-bracket",
        state_version="ver-0007",
        run_id="run-proof",
    )


@pytest.fixture
def pass_evidence(artifact: ArtifactIdentity, subject: SubjectRef):
    def build(**updates: object) -> MeasurementEvidence:
        values: dict[str, object] = {
            "evidence_id": "evd-bore-diameter",
            "quantity": "bore_diameter",
            "artifact": artifact,
            "subject": subject,
            "method": MeasurementMethod(
                method_id="occ-cylinder-diameter",
                version="1.2.0",
                kind=MethodKind.EXACT_GEOMETRY,
                deterministic=True,
                implementation_sha256="a" * 64,
            ),
            "expected": ExpectedCondition(
                operator=ExpectedOperator.EQUALS,
                value=4.2,
                units="mm",
                description="M4 normal clearance bore",
            ),
            "status": EvidenceStatus.PASS,
            "applicability": Applicability.APPLICABLE,
            "provenance": Provenance(
                kind=ProvenanceKind.CAD_MEASUREMENT,
                producer="cad-runner",
                source_id="attempt-3",
            ),
            "coverage": Coverage(
                kind=CoverageKind.EXACT,
                fraction=1.0,
                required_fraction=1.0,
                sample_count=1,
                population_count=1,
                resolution="analytic BREP cylinder",
            ),
            "uncertainty": Uncertainty(
                kind=UncertaintyKind.EXACT,
                units="mm",
                absolute=0.0,
                basis="analytic surface",
            ),
            "observed": ObservedValue(
                value=4.2,
                units="mm",
                kind=ObservationKind.MEASURED,
            ),
            "tolerance": Tolerance(absolute=0.02, units="mm"),
            "topology_references": (
                TopologyReference(
                    kind=TopologyKind.FACE,
                    topology_id="face-17",
                    persistent_name="bore-wall",
                    path=("solid-1", "shell-1", "face-17"),
                ),
            ),
            "message": "Bore diameter measured from the cylindrical BREP face.",
        }
        values.update(updates)
        return MeasurementEvidence(**values)  # type: ignore[arg-type]

    return build

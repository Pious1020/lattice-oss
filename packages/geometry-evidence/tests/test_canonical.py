from __future__ import annotations

import json

import pytest

from geometry_evidence import (
    ArtifactIdentity,
    CanonicalValueError,
    EvidenceValidationError,
    canonical_json,
    digest_sha256,
    evidence_from_dict,
    evidence_from_json,
    freeze_json,
)


def test_canonical_json_orders_keys_and_normalizes_negative_zero():
    left = {"z": -0.0, "a": {"two": 2, "one": 1}}
    right = {"a": {"one": 1, "two": 2}, "z": 0.0}
    assert canonical_json(left) == '{"a":{"one":1,"two":2},"z":0.0}'
    assert canonical_json(left) == canonical_json(right)
    assert digest_sha256(left) == digest_sha256(right)


def test_evidence_round_trips_without_digest_drift(pass_evidence):
    original = pass_evidence()
    decoded_dict = evidence_from_dict(original.to_dict())
    decoded_json = evidence_from_json(original.canonical_bytes())
    assert decoded_dict == original
    assert decoded_json == original
    assert decoded_json.digest_sha256 == original.digest_sha256
    assert json.loads(original.canonical_bytes())["schema_version"] == "geometry-evidence/v1"


def test_digest_changes_with_artifact_bytes_generation_and_entity(pass_evidence, subject):
    original = pass_evidence()
    other_artifact = ArtifactIdentity.from_bytes(
        artifact_id=original.artifact.artifact_id,
        kind=original.artifact.kind,
        content=b"different STEP bytes",
    )
    assert pass_evidence(artifact=other_artifact).digest_sha256 != original.digest_sha256

    changed_generation = type(subject)(
        generation_id="gen-0008",
        entity_id=subject.entity_id,
        state_version="ver-0008",
        run_id=subject.run_id,
    )
    changed_entity = type(subject)(
        generation_id=subject.generation_id,
        entity_id="cmp-other-bracket",
        state_version=subject.state_version,
        run_id=subject.run_id,
    )
    assert pass_evidence(subject=changed_generation).digest_sha256 != original.digest_sha256
    assert pass_evidence(subject=changed_entity).digest_sha256 != original.digest_sha256


def test_decoder_rejects_unknown_schema_and_fields(pass_evidence):
    payload = pass_evidence().to_dict()
    payload["schema_version"] = "geometry-evidence/v999"
    with pytest.raises(EvidenceValidationError, match="unsupported evidence schema"):
        evidence_from_dict(payload)

    payload = pass_evidence().to_dict()
    payload["invented_pass_signal"] = True
    with pytest.raises(EvidenceValidationError, match="unknown keys"):
        evidence_from_dict(payload)


def test_decoder_rejects_duplicate_json_keys():
    with pytest.raises(EvidenceValidationError, match="duplicate JSON key"):
        evidence_from_json('{"schema_version":"geometry-evidence/v1","schema_version":"x"}')


@pytest.mark.parametrize("value", [b"bytes", {"bad": {1, 2}}, {1: "not a string key"}])
def test_canonical_profile_rejects_lossy_values(value):
    with pytest.raises(CanonicalValueError):
        freeze_json(value)

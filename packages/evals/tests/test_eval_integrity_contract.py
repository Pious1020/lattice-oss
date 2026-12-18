"""Adversarial integrity tests for immutable release-evaluation evidence."""

from __future__ import annotations

import hashlib
import json
import zipfile
from types import SimpleNamespace

import pytest

from evals.benchmarks import BENCHMARKS
from evals.run import (
    _artifact_records,
    _evidence_records,
    _execution_record,
    _verify_passing_package_artifact,
)


def _camera_benchmark():
    return next(item for item in BENCHMARKS if item.id == "cam-01-picam-rail")


def _published_generation(tmp_path):
    from design_state import Project, StateStore

    store = StateStore(tmp_path / "state")
    project = Project(
        id="prj-integrity-test",
        title="integrity test",
        created_at="2026-07-16T00:00:00Z",
        job_class="camera_mount",
    )
    store.save(project)
    version = store.commit("integrity fixture", [project.id])
    result = SimpleNamespace(run=SimpleNamespace(final_version=version.id))
    return version.id, result


def test_execution_rejects_generation_manifest_tamper(tmp_path):
    generation, result = _published_generation(tmp_path)
    manifest_path = tmp_path / "state" / "generations" / generation / "MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["entity_sha256"]["prj-integrity-test"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ValueError, match="generation entity hash mismatch"):
        _execution_record(_camera_benchmark(), result, tmp_path, "tamper-test")


def test_execution_rejects_generation_entity_row_tamper(tmp_path):
    generation, result = _published_generation(tmp_path)
    row_path = (
        tmp_path
        / "state"
        / "generations"
        / generation
        / "entities"
        / "prj-integrity-test.json"
    )
    row = json.loads(row_path.read_text(encoding="utf-8"))
    row["name"] = "mutated after publication"
    row_path.write_text(json.dumps(row), encoding="utf-8")

    with pytest.raises(ValueError, match="generation entity hash mismatch"):
        _execution_record(_camera_benchmark(), result, tmp_path, "tamper-test")


def _owned_evidence_fixture():
    from design_state import ArtifactEvidenceRef, ValidationResult

    digest = hashlib.sha256(b"facts").hexdigest()
    artifact = {
        "id": "art-integrity-facts",
        "run": "run-integrity",
        "kind": "facts",
        "path": "artifacts/facts.json",
        "sha256": digest,
        "producer": "controller.measurement",
    }
    reference = ArtifactEvidenceRef(
        artifact=artifact["id"],
        artifact_kind="facts",
        sha256=digest,
        run="run-integrity",
        producer=artifact["producer"],
        generation="ver-0007",
    )
    result = ValidationResult(
        id="vr-integrity",
        check="chk-solid",
        severity="hard",
        target={"component": "cmp-integrity"},
        status="pass",
        run="run-integrity",
        state_version="ver-0007",
        producer="validator.geometry",
        evidence=[reference],
        requires_geometry_evidence=True,
    )
    return artifact, result, reference


def test_evidence_accepts_exact_registered_artifact_ownership():
    artifact, result, _reference = _owned_evidence_fixture()

    records = _evidence_records([result], [artifact], "run-integrity")

    assert records[0]["evidence"][0] == {
        "kind": "artifact",
        "artifact": artifact["id"],
        "artifact_kind": "facts",
        "sha256": artifact["sha256"],
        "run": "run-integrity",
        "producer": artifact["producer"],
        "generation": "ver-0007",
    }


@pytest.mark.parametrize(
    ("field", "forged"),
    [
        ("artifact_kind", "step"),
        ("producer", "forged-producer"),
        ("generation", "ver-9999"),
        ("run", "run-foreign"),
    ],
)
def test_evidence_rejects_artifact_ownership_tamper(field, forged):
    artifact, result, reference = _owned_evidence_fixture()
    forged_reference = reference.model_copy(update={field: forged})
    forged_result = result.model_copy(update={"evidence": [forged_reference]})

    with pytest.raises(AssertionError, match="invalid artifact ownership"):
        _evidence_records([forged_result], [artifact], "run-integrity")


def test_evidence_rejects_unregistered_artifact_owner_row():
    artifact, result, _reference = _owned_evidence_fixture()
    artifact["run"] = "run-foreign"

    with pytest.raises(AssertionError, match="invalid artifact ownership"):
        _evidence_records([result], [artifact], "run-integrity")


def test_artifact_rows_must_be_exactly_registered_by_final_design_run(tmp_path):
    from design_state import Artifact, DesignRun

    artifact = Artifact(
        id="art-unregistered",
        run="run-integrity",
        kind="facts",
        path="artifacts/facts.json",
        sha256=hashlib.sha256(b"facts").hexdigest(),
        producer="controller.measurement",
    )
    persisted_run = DesignRun(
        id="run-integrity",
        project="prj-integrity",
        artifacts=[],
    )

    with pytest.raises(AssertionError, match="does not exactly own"):
        _artifact_records([artifact], persisted_run, tmp_path)


def test_passing_package_rejects_structural_tamper_even_with_matching_sha(tmp_path):
    package_path = tmp_path / "forged-package.zip"
    with zipfile.ZipFile(package_path, "w") as archive:
        archive.writestr("manifest.json", "{}")
    artifact = {
        "id": "art-forged-package",
        "run": "run-integrity",
        "kind": "package_zip",
        "path": package_path.name,
        "sha256": hashlib.sha256(package_path.read_bytes()).hexdigest(),
        "producer": "controller.package",
    }

    with pytest.raises(AssertionError, match="failed independent verification"):
        _verify_passing_package_artifact(artifact, tmp_path)

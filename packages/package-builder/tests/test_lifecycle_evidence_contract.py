import hashlib
import json
import zipfile

import pytest

from common.errors import PackagingError
from common.rundir import RunDir
from design_state.models import Artifact, ArtifactEvidenceRef, DesignRun, ValidationResult
from package_builder import build_run_package, verify_package
from package_builder.builder import LEGACY_PACKAGE_README


class _Store:
    def __init__(self, entities):
        self._entities = entities

    def all_entities(self):
        return list(self._entities)


def _seed(tmp_path, *, bad_evidence_hash: bool = False):
    rundir = RunDir(tmp_path)
    rundir.artifacts.mkdir(parents=True, exist_ok=True)
    payloads = {
        "bom.csv": b"item,qty\nplate,1\n",
        "report.md": b"# deterministic report\n",
        "part.step": b"ISO-10303-21;\nEND-ISO-10303-21;\n",
        "facts.json": b'{"volume_mm3": 10.0}',
    }
    artifacts = []
    for index, (name, content) in enumerate(payloads.items(), 1):
        path = rundir.artifacts / name
        path.write_bytes(content)
        kind = {
            "bom.csv": "bom_csv",
            "report.md": "report_md",
            "part.step": "step",
            "facts.json": "facts",
        }[name]
        artifacts.append(
            Artifact(
                id=f"art-{index}",
                run="run-lifecycle",
                kind=kind,
                path=f"artifacts/{name}",
                sha256=hashlib.sha256(content).hexdigest(),
                producer="att-part-1" if kind in {"step", "facts"} else "controller",
            )
        )

    step = next(item for item in artifacts if item.kind == "step")
    evidence_hash = "0" * 64 if bad_evidence_hash else step.sha256
    evidence = ArtifactEvidenceRef(
        artifact=step.id,
        artifact_kind="step",
        sha256=evidence_hash,
        run="run-lifecycle",
        producer=step.producer,
    )
    geometry = ValidationResult(
        id="vr-geometry",
        check="chk-wall-thickness",
        severity="hard",
        target={"component": "cmp-part"},
        status="pass",
        run="run-lifecycle",
        producer="validator.geometry_suite",
        requires_geometry_evidence=True,
        evidence=[evidence],
    )
    assembly = ValidationResult(
        id="vr-assembly",
        check="chk-interference",
        severity="hard",
        target={"assembly": "asm-root"},
        status="pass",
        run="run-lifecycle",
        producer="validator.assembly_suite",
        requires_geometry_evidence=True,
        evidence=[evidence],
    )
    run = DesignRun(
        id="run-lifecycle",
        project="project-lifecycle",
        result="success",
        artifacts=[item.id for item in artifacts],
        validation_results=[geometry.id, assembly.id],
    )
    return rundir, run, _Store([*artifacts, geometry, assembly, run])


def _rewrite_manifest(source, destination, mutate, replacements=None):
    replacements = replacements or {}
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(destination, "w") as changed:
        manifest = json.loads(original.read("manifest.json"))
        mutate(manifest)
        for info in original.infolist():
            content = (
                json.dumps(manifest, indent=2, sort_keys=True).encode()
                if info.filename == "manifest.json"
                else replacements[info.filename]
                if info.filename in replacements
                else original.read(info.filename)
            )
            changed.writestr(info, content)


def test_manifest_separates_packaging_from_physical_and_release(tmp_path):
    rundir, run, store = _seed(tmp_path)
    package = build_run_package(rundir, run, store)

    with zipfile.ZipFile(package) as archive:
        manifest = json.loads(archive.read("manifest.json"))

    assert manifest["schema_version"] == 4
    assert manifest["lifecycle"]["packaged"]["status"] == "verified"
    assert manifest["lifecycle"]["physically_validated"] == {
        "status": "not_evaluated",
        "evidence": [],
    }
    assert manifest["lifecycle"]["released"] == {
        "status": "not_evaluated",
        "evidence": [],
    }
    assert [item["validation_id"] for item in manifest["engineering_evidence"]["geometry"]] == [
        "vr-geometry"
    ]
    assert [item["validation_id"] for item in manifest["engineering_evidence"]["assembly"]] == [
        "vr-assembly"
    ]
    for scope in ("geometry", "assembly"):
        binding = manifest["engineering_evidence"][scope][0]["artifacts"][0]
        assert binding["artifact_id"] == "art-3"
        assert binding["sha256"] == hashlib.sha256(
            b"ISO-10303-21;\nEND-ISO-10303-21;\n"
        ).hexdigest()


def test_mismatched_hash_bound_validation_evidence_fails_packaging(tmp_path):
    rundir, run, store = _seed(tmp_path, bad_evidence_hash=True)
    with pytest.raises(PackagingError, match="hash mismatch for art-3"):
        build_run_package(rundir, run, store)


def test_verifier_rejects_lifecycle_promotion_without_evidence(tmp_path):
    rundir, run, store = _seed(tmp_path / "run")
    package = build_run_package(rundir, run, store)
    promoted = tmp_path / "promoted.zip"

    def promote(manifest):
        manifest["lifecycle"]["physically_validated"]["status"] = "verified"

    _rewrite_manifest(package, promoted, promote)
    with pytest.raises(PackagingError, match="lifecycle claim mismatch"):
        verify_package(promoted)


def test_schema_three_adapter_remains_verifiable(tmp_path):
    rundir, run, store = _seed(tmp_path / "run")
    package = build_run_package(rundir, run, store)
    legacy = tmp_path / "legacy.zip"

    legacy_readme = LEGACY_PACKAGE_README.format(run_id=run.id).encode()

    def downgrade(manifest):
        manifest["schema_version"] = 3
        manifest.pop("lifecycle")
        manifest.pop("engineering_evidence")
        readme_entry = next(item for item in manifest["files"] if item["file"] == "README.md")
        readme_entry["sha256"] = hashlib.sha256(legacy_readme).hexdigest()
        closure = sorted((item["file"], item["sha256"]) for item in manifest["files"])
        manifest["files_sha256"] = hashlib.sha256(
            json.dumps(closure, sort_keys=True).encode()
        ).hexdigest()

    _rewrite_manifest(package, legacy, downgrade, {"README.md": legacy_readme})
    verify_package(legacy)

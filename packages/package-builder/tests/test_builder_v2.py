import hashlib
import json
import os
import stat
import zipfile

import pytest

from common.errors import PackagingError
from common.rundir import RunDir
from design_state.models import Artifact, DesignRun
from package_builder.builder import build_run_package


class FakeStore:
    def __init__(self, entities):
        self.entities = entities

    def all_entities(self):
        return self.entities


def _registered(
    rundir,
    artifact_id,
    kind,
    path,
    *,
    run_id="run-1",
    producer="controller",
    stale=False,
):
    return Artifact(
        id=artifact_id,
        run=run_id,
        kind=kind,
        path=path.relative_to(rundir.root).as_posix(),
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        producer=producer,
        stale=stale,
    )


def _required_artifacts(rundir, *, run_id="run-1"):
    paths = {
        "bom_csv": rundir.artifacts / "bom.csv",
        "report_md": rundir.artifacts / "report.md",
        "step": rundir.artifacts / "part.step",
    }
    for kind, path in paths.items():
        path.write_text(kind)
    return [
        _registered(rundir, "art-bom", "bom_csv", paths["bom_csv"], run_id=run_id),
        _registered(rundir, "art-report", "report_md", paths["report_md"], run_id=run_id),
        _registered(rundir, "art-step", "step", paths["step"], run_id=run_id),
    ]


def test_build_run_package_v2(tmp_path):
    rundir = RunDir(tmp_path)
    rundir.artifacts.mkdir(parents=True, exist_ok=True)
    artifacts = _required_artifacts(rundir)

    # Optional outputs ship only through explicit same-run registrations.
    optional = {
        "other": rundir.artifacts / "viewer.html",
        "scene_json": rundir.artifacts / "scene.json",
        "glb": rundir.artifacts / "model.glb",
        "dxf": rundir.artifacts / "layout.dxf",
    }
    for kind, path in optional.items():
        path.write_text(kind)
        artifacts.append(_registered(rundir, f"art-{path.stem}", kind, path))

    run = DesignRun(id="run-1", project="proj-1", result="success")
    out_zip = build_run_package(rundir, run, FakeStore(artifacts))
    assert out_zip.exists()

    with zipfile.ZipFile(out_zip) as archive:
        names = archive.namelist()
        assert "bom.csv" in names
        assert "report.md" in names
        assert "part.step" in names
        assert "preview/viewer.html" in names
        assert "preview/scene.json" in names
        assert "meshes/model.glb" in names
        assert "layout.dxf" in names
        assert "manifest.json" in names
        manifest = json.loads(archive.read("manifest.json"))

    assert "engine_version" in manifest
    assert "contents_summary" in manifest
    assert manifest["contents_summary"]["step"] == 1
    assert manifest["contents_summary"]["other"] == 1
    assert manifest["contents_summary"]["scene_json"] == 1
    assert manifest["contents_summary"]["glb"] == 1
    assert manifest["contents_summary"]["dxf"] == 1

    registered_entries = [entry for entry in manifest["files"] if "artifact_id" in entry]
    assert {entry["artifact_id"] for entry in registered_entries} == {
        "art-bom",
        "art-layout",
        "art-model",
        "art-report",
        "art-scene",
        "art-step",
        "art-viewer",
    }
    for entry in registered_entries:
        assert entry["producer"] == "controller"
        assert entry["artifact_run"] == "run-1"
        assert entry["artifact_kind"] == entry["kind"]
        assert entry["registered_sha256"] == entry["sha256"]
        assert entry["ownership"] == {
            "type": "registered_artifact",
            "run": "run-1",
            "generation": None,
            "artifact_id": entry["artifact_id"],
            "source_path": entry["source_path"],
            "sha256": entry["sha256"],
            "producer": "controller",
        }


def test_build_run_package_missing_bom(tmp_path):
    rundir = RunDir(tmp_path)
    rundir.artifacts.mkdir(parents=True, exist_ok=True)
    report = rundir.artifacts / "report.md"
    step = rundir.artifacts / "part.step"
    report.write_text("report")
    step.write_text("step")
    artifacts = [
        _registered(rundir, "art-report", "report_md", report),
        _registered(rundir, "art-step", "step", step),
    ]

    run = DesignRun(id="run-1", project="proj-1", result="success")
    with pytest.raises(PackagingError, match="missing artifact kinds.*bom_csv"):
        build_run_package(rundir, run, FakeStore(artifacts))


def test_wrong_run_and_stale_artifacts_are_excluded_even_from_discovery(tmp_path):
    rundir = RunDir(tmp_path)
    rundir.artifacts.mkdir(parents=True, exist_ok=True)
    artifacts = _required_artifacts(rundir)
    foreign = rundir.artifacts / "foreign.glb"
    stale = rundir.artifacts / "stale.dxf"
    foreign.write_bytes(b"foreign")
    stale.write_bytes(b"stale")
    artifacts.extend(
        [
            _registered(
                rundir,
                "art-foreign",
                "glb",
                foreign,
                run_id="run-other",
                producer="foreign-attempt",
            ),
            _registered(
                rundir,
                "art-stale",
                "dxf",
                stale,
                producer="failed-attempt",
                stale=True,
            ),
        ]
    )

    package = build_run_package(
        rundir,
        DesignRun(id="run-1", project="proj-1", result="success"),
        FakeStore(artifacts),
    )
    with zipfile.ZipFile(package) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert "meshes/foreign.glb" not in archive.namelist()
        assert "stale.dxf" not in archive.namelist()
    assert {entry.get("artifact_id") for entry in manifest["files"]}.isdisjoint(
        {"art-foreign", "art-stale"}
    )


def test_unregistered_artifact_directory_file_is_not_shipped(tmp_path):
    rundir = RunDir(tmp_path)
    rundir.artifacts.mkdir(parents=True, exist_ok=True)
    artifacts = _required_artifacts(rundir)
    (rundir.artifacts / "unregistered.glb").write_bytes(b"not owned")

    package = build_run_package(
        rundir,
        DesignRun(id="run-1", project="proj-1", result="success"),
        FakeStore(artifacts),
    )

    with zipfile.ZipFile(package) as archive:
        assert "meshes/unregistered.glb" not in archive.namelist()


def test_registered_artifact_requires_full_hash(tmp_path):
    rundir = RunDir(tmp_path)
    rundir.artifacts.mkdir(parents=True, exist_ok=True)
    artifacts = _required_artifacts(rundir)
    other = rundir.artifacts / "notes.txt"
    other.write_text("notes")
    artifacts.append(
        Artifact(
            id="art-unhashed",
            run="run-1",
            kind="other",
            path="artifacts/notes.txt",
            sha256=None,
            producer="controller",
        )
    )

    with pytest.raises(PackagingError, match="art-unhashed.*missing a full SHA-256"):
        build_run_package(
            rundir,
            DesignRun(id="run-1", project="proj-1", result="success"),
            FakeStore(artifacts),
        )


def test_registered_artifact_source_byte_tamper_is_rejected(tmp_path):
    rundir = RunDir(tmp_path)
    rundir.artifacts.mkdir(parents=True, exist_ok=True)
    artifacts = _required_artifacts(rundir)
    (rundir.artifacts / "part.step").write_bytes(b"tampered after registration")

    with pytest.raises(PackagingError, match="art-step SHA-256 mismatch"):
        build_run_package(
            rundir,
            DesignRun(id="run-1", project="proj-1", result="success"),
            FakeStore(artifacts),
        )


def test_registered_artifact_missing_or_escaped_path_is_rejected(tmp_path):
    rundir = RunDir(tmp_path)
    rundir.artifacts.mkdir(parents=True, exist_ok=True)
    artifacts = _required_artifacts(rundir)
    artifacts[-1] = artifacts[-1].model_copy(
        update={"path": "../escaped.step", "sha256": "0" * 64}
    )

    with pytest.raises(PackagingError, match="art-step.*escaped path"):
        build_run_package(
            rundir,
            DesignRun(id="run-1", project="proj-1", result="success"),
            FakeStore(artifacts),
        )

    artifacts[-1] = artifacts[-1].model_copy(update={"path": "artifacts/missing.step"})
    with pytest.raises(PackagingError, match="art-step.*missing"):
        build_run_package(
            rundir,
            DesignRun(id="run-1", project="proj-1", result="success"),
            FakeStore(artifacts),
        )


def test_duplicate_registered_archive_name_is_rejected(tmp_path):
    rundir = RunDir(tmp_path)
    rundir.artifacts.mkdir(parents=True, exist_ok=True)
    artifacts = _required_artifacts(rundir)
    alternate_dir = rundir.root / "alternate"
    alternate_dir.mkdir()
    alternate_step = alternate_dir / "part.step"
    alternate_step.write_bytes(b"different part with same basename")
    artifacts.append(
        _registered(
            rundir,
            "art-step-duplicate",
            "step",
            alternate_step,
            producer="another-attempt",
        )
    )

    with pytest.raises(PackagingError, match="duplicate logical archive name: part.step"):
        build_run_package(
            rundir,
            DesignRun(id="run-1", project="proj-1", result="success"),
            FakeStore(artifacts),
        )


def test_registered_kind_suffix_mismatch_is_rejected(tmp_path):
    rundir = RunDir(tmp_path)
    rundir.artifacts.mkdir(parents=True, exist_ok=True)
    artifacts = _required_artifacts(rundir)
    artifacts[-1] = artifacts[-1].model_copy(update={"path": "artifacts/part.txt"})
    (rundir.artifacts / "part.txt").write_text("step")

    with pytest.raises(PackagingError, match="incompatible suffix"):
        build_run_package(
            rundir,
            DesignRun(id="run-1", project="proj-1", result="success"),
            FakeStore(artifacts),
        )


def test_casefold_aliasing_archive_names_are_rejected(tmp_path):
    rundir = RunDir(tmp_path)
    rundir.artifacts.mkdir(parents=True, exist_ok=True)
    artifacts = _required_artifacts(rundir)
    alternate = rundir.root / "alternate" / "PART.STEP"
    alternate.parent.mkdir()
    alternate.write_text("other step")
    artifacts.append(
        _registered(rundir, "art-case-alias", "step", alternate, producer="attempt-2")
    )

    with pytest.raises(PackagingError, match="aliasing logical archive names"):
        build_run_package(
            rundir,
            DesignRun(id="run-1", project="proj-1", result="success"),
            FakeStore(artifacts),
        )


def test_atomic_package_replacement_fsyncs_file_and_directory(tmp_path, monkeypatch):
    rundir = RunDir(tmp_path)
    rundir.artifacts.mkdir(parents=True, exist_ok=True)
    artifacts = _required_artifacts(rundir)
    real_fsync = os.fsync
    synced_modes = []

    def record_fsync(descriptor):
        synced_modes.append(os.fstat(descriptor).st_mode)
        real_fsync(descriptor)

    monkeypatch.setattr("package_builder.builder.os.fsync", record_fsync)
    package = build_run_package(
        rundir,
        DesignRun(id="run-1", project="proj-1", result="success"),
        FakeStore(artifacts),
    )

    assert package.is_file()
    assert any(stat.S_ISREG(mode) for mode in synced_modes)
    assert any(stat.S_ISDIR(mode) for mode in synced_modes)

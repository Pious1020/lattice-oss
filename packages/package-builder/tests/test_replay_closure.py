import hashlib
import json
import zipfile

import pytest

from common.errors import PackagingError
from common.rundir import RunDir
from design_state import Artifact, DesignRun, InputArtifact, StateStore
from package_builder import build_run_package, verify_package


def _seed_replay_run(tmp_path):
    rundir = RunDir(tmp_path)
    rundir.artifacts.mkdir(parents=True, exist_ok=True)
    inputs = rundir.root / "inputs"
    inputs.mkdir()
    attempt_dir = rundir.root / "attempts" / "part" / "attempt-1"
    attempt_dir.mkdir(parents=True)
    paths = {
        "bom_csv": rundir.artifacts / "bom.csv",
        "report_md": rundir.artifacts / "report.md",
        "step": rundir.artifacts / "part.step",
        "part_ir": attempt_dir / "part_ir.json",
        "postconditions": attempt_dir / "postconditions.json",
    }
    paths["bom_csv"].write_bytes(b"description,qty\nPart,1\n")
    paths["report_md"].write_bytes(b"# Measured report\n")
    paths["step"].write_bytes(b"ISO-10303-21;\nEND-ISO-10303-21;\n")
    paths["part_ir"].write_bytes(b'{"part_id":"part"}\n')
    paths["postconditions"].write_bytes(b"[]\n")
    board = inputs / "board.csv"
    board.write_bytes(b"x_mm,y_mm\n0,0\n10,0\n10,5\n0,5\n")

    artifacts = [
        Artifact(
            id=f"art-{kind.replace('_', '-')}",
            run="run-replay",
            kind=kind,
            path=path.relative_to(rundir.root).as_posix(),
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            producer=(
                "controller"
                if kind in {"bom_csv", "report_md"}
                else "att-replay-part-1"
            ),
        )
        for kind, path in paths.items()
    ]
    input_artifact = InputArtifact(
        id="inp-replay-board",
        kind="board_outline",
        path="inputs/board.csv",
        sha256=hashlib.sha256(board.read_bytes()).hexdigest(),
        provenance={"source": "user_upload", "original_name": "board.csv"},
    )
    store = StateStore(rundir.state)
    generation = store.next_version_id()
    run = DesignRun(
        id="run-replay",
        project="prj-replay",
        result="success",
        artifacts=[artifact.id for artifact in artifacts],
        final_version=generation,
    )
    store.save_many([*artifacts, input_artifact, run])
    committed = store.commit(
        "immutable replay evidence",
        [run.id, input_artifact.id, *run.artifacts],
        author={"kind": "controller", "run": run.id},
    )
    assert committed.id == generation
    return rundir, run, store, generation, artifacts, input_artifact


def test_replay_package_closes_generation_inputs_state_and_outputs(tmp_path):
    rundir, run, store, generation, artifacts, input_artifact = _seed_replay_run(
        tmp_path
    )

    package = build_run_package(
        rundir, run, store, evidence_generation=generation
    )
    verify_package(package)

    with zipfile.ZipFile(package) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        names = set(archive.namelist())
        assert "inputs/board.csv" in names
        assert "ir/att-replay-part-1-part_ir.json" in names
        assert "ir/att-replay-part-1-postconditions.json" in names
        assert "state/MANIFEST.json" in names
        assert f"state/entities/{run.id}.json" in names
        assert f"state/entities/{input_artifact.id}.json" in names
        assert manifest["replay_complete"] is True
        assert manifest["state_generation"]["version"] == generation
        assert manifest["state_generation"]["entity_count"] == len(
            store.verify_generation(generation)
        )

        input_entry = next(
            entry
            for entry in manifest["files"]
            if entry["ownership"]["type"] == "generation_input"
        )
        assert input_entry["input_artifact_id"] == input_artifact.id
        assert input_entry["registered_sha256"] == input_artifact.sha256
        assert input_entry["provenance"] == input_artifact.provenance

        packaged_artifact_ids = {
            entry["artifact_id"]
            for entry in manifest["files"]
            if entry["ownership"]["type"] == "registered_artifact"
        }
        assert packaged_artifact_ids == {artifact.id for artifact in artifacts}


def test_replay_package_uses_immutable_generation_not_mutable_head(tmp_path):
    rundir, run, store, generation, artifacts, _input = _seed_replay_run(tmp_path)
    original_step = next(artifact for artifact in artifacts if artifact.kind == "step")
    replacement = rundir.artifacts / "replacement.step"
    replacement.write_bytes(b"replacement mutable-head bytes")
    store.save(
        original_step.model_copy(
            update={
                "path": "artifacts/replacement.step",
                "sha256": hashlib.sha256(replacement.read_bytes()).hexdigest(),
                "producer": "att-uncommitted",
            }
        )
    )

    package = build_run_package(
        rundir, run, store, evidence_generation=generation
    )
    with zipfile.ZipFile(package) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        step_entry = next(
            entry for entry in manifest["files"] if entry.get("artifact_id") == original_step.id
        )
        assert step_entry["source_path"] == original_step.path
        assert step_entry["producer"] == original_step.producer
        assert archive.read(step_entry["file"]) == (rundir.artifacts / "part.step").read_bytes()


def test_replay_package_rejects_tampered_original_input(tmp_path):
    rundir, run, store, generation, _artifacts, input_artifact = _seed_replay_run(
        tmp_path
    )
    (rundir.root / input_artifact.path).write_bytes(b"tampered upload")

    with pytest.raises(PackagingError, match="input artifact.*SHA-256 mismatch"):
        build_run_package(rundir, run, store, evidence_generation=generation)


def test_evidence_generation_requires_verified_generation_api(tmp_path):
    rundir, run, _store, generation, artifacts, _input = _seed_replay_run(tmp_path)

    class MutableOnlyStore:
        def all_entities(self):
            return [*artifacts, run]

    with pytest.raises(PackagingError, match="verified generation APIs"):
        build_run_package(
            rundir,
            run,
            MutableOnlyStore(),
            evidence_generation=generation,
        )


def test_replay_zip_is_byte_deterministic_with_fixed_metadata(tmp_path):
    rundir, run, store, generation, _artifacts, _input = _seed_replay_run(tmp_path)

    first = build_run_package(
        rundir, run, store, evidence_generation=generation
    ).read_bytes()
    second_path = build_run_package(
        rundir, run, store, evidence_generation=generation
    )
    second = second_path.read_bytes()
    assert first == second

    with zipfile.ZipFile(second_path) as archive:
        infos = archive.infolist()
        assert [info.filename for info in infos[:-1]] == sorted(
            info.filename for info in infos[:-1]
        )
        assert infos[-1].filename == "manifest.json"
        assert {info.date_time for info in infos} == {(1980, 1, 1, 0, 0, 0)}
        assert all((info.external_attr >> 16) & 0o777 == 0o644 for info in infos)

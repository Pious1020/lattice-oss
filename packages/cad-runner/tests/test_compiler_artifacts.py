import hashlib
import json
import os
import stat
import time

import pytest

from cad_runner.compiler_artifacts import (
    ArtifactFinalizationError,
    finalize_compilation_artifacts,
)
import cad_runner.compiler_artifacts as compiler_artifacts


def _stage_outputs(stage):
    stage.mkdir()
    payloads = {
        "raw_geometry.step": b"ISO-10303-21;\nSTEP\nEND-ISO-10303-21;\n",
        "raw_geometry.stl": b"solid lattice\nendsolid lattice\n",
    }
    for name, payload in payloads.items():
        (stage / name).write_bytes(payload)
    return payloads


def test_finalize_hashes_exact_bytes_and_freezes_stage(tmp_path):
    stage = tmp_path / "stage"
    payloads = _stage_outputs(stage)

    metadata = finalize_compilation_artifacts(
        stage,
        started_at_ns=1_000,
        finished_at_ns=2_500,
    )

    assert metadata == json.loads((stage / "compilation_metadata.json").read_text())
    assert metadata["schema_version"] == 1
    assert metadata["bounding_box_mm"] is None
    assert metadata["measurements_performed"] is False
    assert metadata["timing"] == {
        "duration_ns": 1_500,
        "finished_at_unix_ns": 2_500,
        "started_at_unix_ns": 1_000,
    }
    for name, payload in payloads.items():
        assert metadata["artifacts"][name] == {
            "sha256": hashlib.sha256(payload).hexdigest(),
            "size_bytes": len(payload),
        }
        assert stat.S_IMODE((stage / name).stat().st_mode) == 0o444
    assert stat.S_IMODE((stage / "compilation_metadata.json").stat().st_mode) == 0o444
    assert (stage / "compilation_metadata.json").stat().st_nlink == 1
    assert stat.S_IMODE(stage.stat().st_mode) == 0o555
    with pytest.raises(PermissionError):
        (stage / "raw_geometry.step").write_bytes(b"replacement")
    with pytest.raises(PermissionError):
        (stage / "unexpected.txt").write_text("not frozen", encoding="utf-8")


def test_finalize_accepts_monotonic_duration_distinct_from_wall_clock(tmp_path):
    stage = tmp_path / "stage"
    _stage_outputs(stage)

    metadata = finalize_compilation_artifacts(
        stage,
        started_at_ns=1_000,
        finished_at_ns=9_000,
        duration_ns=2_500,
    )

    assert metadata["timing"] == {
        "duration_ns": 2_500,
        "finished_at_unix_ns": 9_000,
        "started_at_unix_ns": 1_000,
    }


@pytest.mark.parametrize("duration", [-1, True, 1.5])
def test_finalize_rejects_invalid_explicit_duration_before_mutation(
    tmp_path, duration
):
    stage = tmp_path / "stage"
    _stage_outputs(stage)

    with pytest.raises((TypeError, ValueError)):
        finalize_compilation_artifacts(
            stage,
            started_at_ns=1,
            finished_at_ns=2,
            duration_ns=duration,
        )

    assert all(stat.S_IMODE(path.stat().st_mode) != 0o444 for path in stage.iterdir())


@pytest.mark.parametrize("missing", ["raw_geometry.step", "raw_geometry.stl"])
def test_finalize_rejects_missing_artifact(tmp_path, missing):
    stage = tmp_path / "stage"
    _stage_outputs(stage)
    (stage / missing).unlink()

    with pytest.raises(ArtifactFinalizationError):
        finalize_compilation_artifacts(stage, started_at_ns=1, finished_at_ns=2)

    assert not (stage / "compilation_metadata.json").exists()


def test_finalize_rejects_empty_artifact(tmp_path):
    stage = tmp_path / "stage"
    _stage_outputs(stage)
    (stage / "raw_geometry.stl").write_bytes(b"")
    original_step_mode = stat.S_IMODE((stage / "raw_geometry.step").stat().st_mode)

    with pytest.raises(ArtifactFinalizationError, match="must not be empty"):
        finalize_compilation_artifacts(stage, started_at_ns=1, finished_at_ns=2)

    assert stat.S_IMODE((stage / "raw_geometry.step").stat().st_mode) == original_step_mode


def test_finalize_rejects_symlink_artifact(tmp_path):
    stage = tmp_path / "stage"
    payloads = _stage_outputs(stage)
    (stage / "raw_geometry.step").unlink()
    target = tmp_path / "outside.step"
    target.write_bytes(payloads["raw_geometry.step"])
    (stage / "raw_geometry.step").symlink_to(target)

    with pytest.raises(ArtifactFinalizationError):
        finalize_compilation_artifacts(stage, started_at_ns=1, finished_at_ns=2)

    assert stat.S_IMODE(target.stat().st_mode) != 0o444


def test_finalize_rejects_hardlinked_artifact_without_freezing_alias(tmp_path):
    stage = tmp_path / "stage"
    payloads = _stage_outputs(stage)
    (stage / "raw_geometry.step").unlink()
    outside = tmp_path / "outside.step"
    outside.write_bytes(payloads["raw_geometry.step"])
    os.link(outside, stage / "raw_geometry.step")

    with pytest.raises(ArtifactFinalizationError, match="exactly one hard link"):
        finalize_compilation_artifacts(stage, started_at_ns=1, finished_at_ns=2)

    assert stat.S_IMODE(outside.stat().st_mode) != 0o444
    assert not (stage / "compilation_metadata.json").exists()


def test_finalize_rejects_fifo_without_blocking(tmp_path):
    stage = tmp_path / "stage"
    _stage_outputs(stage)
    (stage / "raw_geometry.step").unlink()
    os.mkfifo(stage / "raw_geometry.step")

    with pytest.raises(ArtifactFinalizationError, match="not a regular file"):
        finalize_compilation_artifacts(stage, started_at_ns=1, finished_at_ns=2)


def test_finalize_rejects_oversized_sparse_artifact_without_hashing(tmp_path):
    stage = tmp_path / "stage"
    _stage_outputs(stage)
    step = stage / "raw_geometry.step"
    with step.open("r+b") as artifact:
        artifact.truncate(compiler_artifacts.MAX_ARTIFACT_BYTES + 1)

    with pytest.raises(ArtifactFinalizationError, match="exceeds the byte limit"):
        finalize_compilation_artifacts(stage, started_at_ns=1, finished_at_ns=2)

    assert not (stage / "compilation_metadata.json").exists()


def test_finalize_rejects_symlink_stage_directory(tmp_path):
    real_stage = tmp_path / "real-stage"
    _stage_outputs(real_stage)
    linked_stage = tmp_path / "linked-stage"
    linked_stage.symlink_to(real_stage, target_is_directory=True)

    with pytest.raises(ArtifactFinalizationError, match="securely open"):
        finalize_compilation_artifacts(
            linked_stage,
            started_at_ns=1,
            finished_at_ns=2,
        )

    assert stat.S_IMODE(real_stage.stat().st_mode) != 0o555


def test_finalize_detects_artifact_mutation_during_hash(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    stage = tmp_path / "stage"
    _stage_outputs(stage)
    step = stage / "raw_geometry.step"
    step.write_bytes(b"a" * (2 * 1024 * 1024))
    real_read = os.read
    mutated = False

    def racing_read(descriptor, size):
        nonlocal mutated
        chunk = real_read(descriptor, size)
        if chunk and not mutated:
            with step.open("ab") as target:
                target.write(b"changed")
                target.flush()
                os.fsync(target.fileno())
            mutated = True
        return chunk

    monkeypatch.setattr(compiler_artifacts.os, "read", racing_read)

    with pytest.raises(ArtifactFinalizationError, match="changed while"):
        finalize_compilation_artifacts(stage, started_at_ns=1, finished_at_ns=2)

    assert mutated
    assert not (stage / "compilation_metadata.json").exists()


def test_second_artifact_mutation_does_not_partially_freeze_first(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    stage = tmp_path / "stage"
    _stage_outputs(stage)
    step = stage / "raw_geometry.step"
    stl = stage / "raw_geometry.stl"
    step.write_bytes(b"step" * (512 * 1024))
    stl.write_bytes(b"stl" * (700 * 1024))
    original_step_mode = stat.S_IMODE(step.stat().st_mode)
    stl_inode = stl.stat().st_ino
    real_read = os.read
    mutated = False

    def racing_read(descriptor, size):
        nonlocal mutated
        chunk = real_read(descriptor, size)
        if chunk and not mutated and os.fstat(descriptor).st_ino == stl_inode:
            with stl.open("ab") as target:
                target.write(b"changed")
                target.flush()
                os.fsync(target.fileno())
            mutated = True
        return chunk

    monkeypatch.setattr(compiler_artifacts.os, "read", racing_read)

    with pytest.raises(ArtifactFinalizationError, match="changed while"):
        finalize_compilation_artifacts(stage, started_at_ns=1, finished_at_ns=2)

    assert mutated
    assert stat.S_IMODE(step.stat().st_mode) == original_step_mode
    assert not (stage / "compilation_metadata.json").exists()


def test_finalize_detects_same_size_mutation_between_hash_and_freeze(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    stage = tmp_path / "stage"
    _stage_outputs(stage)
    step = stage / "raw_geometry.step"
    step.write_bytes(b"a" * (2 * 1024 * 1024))
    step_inode = step.stat().st_ino
    real_fchmod = os.fchmod
    mutated = False

    def racing_fchmod(descriptor, mode):
        nonlocal mutated
        if not mutated and os.fstat(descriptor).st_ino == step_inode:
            with step.open("r+b") as target:
                target.seek(0)
                target.write(b"changed")
                target.flush()
                os.fsync(target.fileno())
            mutated = True
        return real_fchmod(descriptor, mode)

    monkeypatch.setattr(compiler_artifacts.os, "fchmod", racing_fchmod)

    with pytest.raises(ArtifactFinalizationError, match="changed while"):
        finalize_compilation_artifacts(stage, started_at_ns=1, finished_at_ns=2)

    assert mutated
    assert not (stage / "compilation_metadata.json").exists()


def test_hashing_reads_at_most_admitted_size_plus_growth_probe(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    stage = tmp_path / "stage"
    _stage_outputs(stage)
    step = stage / "raw_geometry.step"
    step.write_bytes(b"a" * 64)
    step_inode = step.stat().st_ino
    real_read = os.read
    appended = False
    step_bytes_read = 0

    def growing_read(descriptor, size):
        nonlocal appended, step_bytes_read
        if os.fstat(descriptor).st_ino == step_inode and not appended:
            with step.open("ab") as target:
                target.write(b"growth-after-admission")
                target.flush()
                os.fsync(target.fileno())
            appended = True
        chunk = real_read(descriptor, size)
        if os.fstat(descriptor).st_ino == step_inode:
            step_bytes_read += len(chunk)
        return chunk

    monkeypatch.setattr(compiler_artifacts, "MAX_ARTIFACT_BYTES", 64)
    monkeypatch.setattr(compiler_artifacts.os, "read", growing_read)

    with pytest.raises(ArtifactFinalizationError, match="changed while"):
        finalize_compilation_artifacts(stage, started_at_ns=1, finished_at_ns=2)

    assert appended
    assert step_bytes_read == 65


def test_final_barrier_detects_open_writer_after_metadata_install(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    stage = tmp_path / "stage"
    _stage_outputs(stage)
    step = stage / "raw_geometry.step"
    writer = os.open(step, os.O_RDWR)
    real_install = compiler_artifacts._write_metadata_atomically

    def install_then_mutate(directory_fd, metadata):
        installed = real_install(directory_fd, metadata)
        os.lseek(writer, 0, os.SEEK_SET)
        os.write(writer, b"changed")
        os.fsync(writer)
        return installed

    monkeypatch.setattr(
        compiler_artifacts,
        "_write_metadata_atomically",
        install_then_mutate,
    )
    try:
        with pytest.raises(ArtifactFinalizationError, match="changed while"):
            finalize_compilation_artifacts(stage, started_at_ns=1, finished_at_ns=2)
    finally:
        os.close(writer)


def test_final_barrier_rejects_late_unexpected_stage_entry(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    stage = tmp_path / "stage"
    _stage_outputs(stage)
    real_install = compiler_artifacts._write_metadata_atomically

    def install_then_inject(directory_fd, metadata):
        installed = real_install(directory_fd, metadata)
        injected = os.open(
            "late-entry",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
            dir_fd=directory_fd,
        )
        os.close(injected)
        return installed

    monkeypatch.setattr(
        compiler_artifacts,
        "_write_metadata_atomically",
        install_then_inject,
    )

    with pytest.raises(ArtifactFinalizationError, match="unexpected"):
        finalize_compilation_artifacts(stage, started_at_ns=1, finished_at_ns=2)


@pytest.mark.parametrize("replaced_name", ["raw_geometry.step", "compilation_metadata.json"])
def test_final_barrier_rejects_path_replacement_after_metadata_install(
    tmp_path, monkeypatch: pytest.MonkeyPatch, replaced_name: str
):
    stage = tmp_path / "stage"
    payloads = _stage_outputs(stage)
    real_install = compiler_artifacts._write_metadata_atomically

    def install_then_replace(directory_fd, metadata):
        installed = real_install(directory_fd, metadata)
        os.unlink(replaced_name, dir_fd=directory_fd)
        replacement = os.open(
            replaced_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o444,
            dir_fd=directory_fd,
        )
        try:
            payload = payloads.get(replaced_name, b"{}\n")
            os.write(replacement, payload)
            os.fchmod(replacement, 0o444)
        finally:
            os.close(replacement)
        return installed

    monkeypatch.setattr(
        compiler_artifacts,
        "_write_metadata_atomically",
        install_then_replace,
    )

    with pytest.raises(ArtifactFinalizationError, match="path changed"):
        finalize_compilation_artifacts(stage, started_at_ns=1, finished_at_ns=2)


def test_finalize_rejects_preexisting_metadata(tmp_path):
    stage = tmp_path / "stage"
    _stage_outputs(stage)
    existing = stage / "compilation_metadata.json"
    existing.write_text("do not replace", encoding="utf-8")

    with pytest.raises(ArtifactFinalizationError, match="unexpected"):
        finalize_compilation_artifacts(stage, started_at_ns=1, finished_at_ns=2)

    assert existing.read_text(encoding="utf-8") == "do not replace"


def test_metadata_install_collision_never_replaces_racing_entry(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    stage = tmp_path / "stage"
    _stage_outputs(stage)
    real_link = os.link
    racing_payload = b"racing metadata must survive"

    def racing_link(
        source,
        destination,
        *,
        src_dir_fd,
        dst_dir_fd,
        follow_symlinks,
    ):
        descriptor = os.open(
            destination,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
            dir_fd=dst_dir_fd,
        )
        try:
            os.write(descriptor, racing_payload)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        return real_link(
            source,
            destination,
            src_dir_fd=src_dir_fd,
            dst_dir_fd=dst_dir_fd,
            follow_symlinks=follow_symlinks,
        )

    monkeypatch.setattr(compiler_artifacts.os, "link", racing_link)

    with pytest.raises(ArtifactFinalizationError, match="atomically write"):
        finalize_compilation_artifacts(stage, started_at_ns=1, finished_at_ns=2)

    metadata = stage / "compilation_metadata.json"
    assert metadata.read_bytes() == racing_payload
    assert not any(path.name.endswith(".tmp") for path in stage.iterdir())


def test_finalize_rejects_unexpected_stage_entry(tmp_path):
    stage = tmp_path / "stage"
    _stage_outputs(stage)
    (stage / "recipe-leak.txt").write_text("unexpected", encoding="utf-8")

    with pytest.raises(ArtifactFinalizationError, match="unexpected"):
        finalize_compilation_artifacts(stage, started_at_ns=1, finished_at_ns=2)


def test_finalize_bounds_large_unexpected_directory_scan(tmp_path):
    stage = tmp_path / "stage"
    _stage_outputs(stage)
    for index in range(1_000):
        (stage / f"unexpected-{index:04d}").touch()

    with pytest.raises(ArtifactFinalizationError) as captured:
        finalize_compilation_artifacts(stage, started_at_ns=1, finished_at_ns=2)

    assert len(str(captured.value)) < 512


def test_finalize_streams_large_artifacts_with_bounded_runtime(tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    chunks = {
        "raw_geometry.step": b"STEP-LARGE-PAYLOAD\n" * 65_536,
        "raw_geometry.stl": b"STL-LARGE-PAYLOAD\n" * 65_536,
    }
    repetitions = 16
    expected = {}
    for name, chunk in chunks.items():
        digest = hashlib.sha256()
        with (stage / name).open("wb") as artifact:
            for _ in range(repetitions):
                artifact.write(chunk)
                digest.update(chunk)
        expected[name] = {
            "sha256": digest.hexdigest(),
            "size_bytes": len(chunk) * repetitions,
        }

    started = time.perf_counter()
    metadata = finalize_compilation_artifacts(
        stage,
        started_at_ns=1,
        finished_at_ns=2,
    )
    elapsed = time.perf_counter() - started

    assert metadata["artifacts"] == expected
    assert elapsed < 15.0


def test_finalize_rejects_non_monotonic_timestamps_before_mutation(tmp_path):
    stage = tmp_path / "stage"
    _stage_outputs(stage)

    with pytest.raises(ValueError, match="must not precede"):
        finalize_compilation_artifacts(stage, started_at_ns=2, finished_at_ns=1)

    assert all(stat.S_IMODE(path.stat().st_mode) != 0o444 for path in stage.iterdir())

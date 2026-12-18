from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import cad_runner.runner as runner
from cad_runner.containment import ContainedProcessResult, ContainmentUnavailable


def _step(path: Path) -> tuple[str, int]:
    content = b"ISO-10303-21;\nEND-ISO-10303-21;\n"
    path.write_bytes(content)
    return hashlib.sha256(content).hexdigest(), len(content)


def _successful_process(config_path: Path, stl: bytes) -> ContainedProcessResult:
    config = json.loads(config_path.read_text(encoding="utf-8"))
    output_path = Path(config["canonical_stl_path"])
    output_path.write_bytes(stl)
    facts = {
        "bounding_box_mm": {},
        "canonical_stl_sha256": hashlib.sha256(stl).hexdigest(),
        "canonical_stl_size_bytes": len(stl),
        "center_of_mass_mm": [],
        "cylindrical_surface_count": 0,
        "hole_count": 0,
        "is_valid": True,
        "kind": "verified_generated_step_artifact",
        "scalar_measurements": {},
        "solid_count": 1,
        "solids": [],
        "source_sha256": config["source_sha256"],
        "source_size_bytes": config["source_size_bytes"],
        "stl_mesh": {},
        "tessellation": {},
        "volume_mm3": 1.0,
    }
    return ContainedProcessResult(
        returncode=0,
        stdout=json.dumps({"status": "ok", "facts": facts}),
        stderr="",
        timed_out=False,
        backend="test-containment",
    )


def test_generated_artifact_uses_private_containment_root_and_atomic_retain(
    tmp_path: Path,
    monkeypatch,
) -> None:
    step_path = tmp_path / "source.step"
    step_sha256, step_size = _step(step_path)
    shared_output = tmp_path / "shared"
    shared_output.mkdir()
    unrelated = shared_output / "unrelated-build-output.o"
    unrelated.write_bytes(b"concurrent build output")
    os.link(unrelated, tmp_path / "unrelated-alias.o")
    assert unrelated.stat().st_nlink == 2

    stl = b"solid private\nendsolid private\n"
    grants: list[tuple[tuple[Path, ...], tuple[Path, ...], Path]] = []

    def contained(command, *, writable_paths, readable_paths, **_kwargs):
        config_path = Path(command[-1])
        config = json.loads(config_path.read_text(encoding="utf-8"))
        staged_output = Path(config["canonical_stl_path"])
        grants.append(
            (
                tuple(Path(path) for path in writable_paths),
                tuple(Path(path) for path in readable_paths),
                staged_output,
            )
        )
        return _successful_process(config_path, stl)

    real_replace = os.replace
    real_fsync = os.fsync
    replacements: list[tuple[Path, Path, bytes]] = []
    fsynced_sizes: list[int] = []

    def fsync(descriptor: int) -> None:
        fsynced_sizes.append(os.fstat(descriptor).st_size)
        real_fsync(descriptor)

    def replace(source, destination):
        source_path = Path(source)
        destination_path = Path(destination)
        replacements.append((source_path, destination_path, source_path.read_bytes()))
        assert not destination_path.exists()
        real_replace(source_path, destination_path)

    monkeypatch.setattr(runner, "_run_contained", contained)
    monkeypatch.setattr(runner.os, "fsync", fsync)
    monkeypatch.setattr(runner.os, "replace", replace)

    output = shared_output / "canonical.stl"
    result = runner.verify_generated_step_artifact(
        step_path,
        expected_sha256=step_sha256,
        expected_size_bytes=step_size,
        canonical_stl_path=output,
    )

    assert result.ok, (result.status, result.error_type, result.error)
    assert output.read_bytes() == stl
    assert result.facts["exports"] == {"stl": str(output)}
    assert len(grants) == 1
    writable, readable, staged_output = grants[0]
    assert writable == readable == (staged_output.parent,)
    assert staged_output.parent != shared_output
    assert replacements == [(replacements[0][0], output, stl)]
    assert replacements[0][0].suffix == ".tmp"
    assert not replacements[0][0].exists()
    assert len(stl) in fsynced_sizes


def test_generated_artifact_containment_failure_remains_transport_class(
    tmp_path: Path,
    monkeypatch,
) -> None:
    step_path = tmp_path / "source.step"
    step_sha256, step_size = _step(step_path)

    def unavailable(*_args, **_kwargs):
        raise ContainmentUnavailable("Darwin untrusted hardlink preflight failed")

    monkeypatch.setattr(runner, "_run_contained", unavailable)
    output = tmp_path / "canonical.stl"
    result = runner.verify_generated_step_artifact(
        step_path,
        expected_sha256=step_sha256,
        expected_size_bytes=step_size,
        canonical_stl_path=output,
    )

    assert result.status == "containment_error"
    assert result.error_type == "ContainmentUnavailable"
    assert result.facts == {}
    assert not output.exists()

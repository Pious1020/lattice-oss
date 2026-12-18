from __future__ import annotations

import hashlib
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cad_runner import CadResult

from agent_orchestrator.construction_replay import create_construction_record
from agent_orchestrator.generated_cad import (
    GeneratedCadExecutionError,
    GeneratedCadExecutor,
    _step_reproducibility_sha256,
)


def _step_bytes(
    *,
    timestamp: str,
    x_coordinate: str = "0.",
    organization: str = "Open CASCADE",
) -> bytes:
    return (
        "ISO-10303-21;\n"
        "HEADER;\n"
        "FILE_DESCRIPTION(('Open CASCADE Model'),'2;1');\n"
        f"FILE_NAME('Open CASCADE Shape Model','{timestamp}',('Author'),"
        f"('{organization}'),'Open CASCADE STEP processor 7.9',"
        "'Open CASCADE 7.9','Unknown');\n"
        "FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\n"
        "ENDSEC;\n"
        "DATA;\n"
        f"#1 = CARTESIAN_POINT('',({x_coordinate},0.,0.));\n"
        "ENDSEC;\n"
        "END-ISO-10303-21;\n"
    ).encode("ascii")


def _raw_binding(path: Path) -> tuple[str, int]:
    content = path.read_bytes()
    return hashlib.sha256(content).hexdigest(), len(content)


def _reproducibility_hash(path: Path) -> str:
    digest, size = _raw_binding(path)
    return _step_reproducibility_sha256(
        path,
        expected_sha256=digest,
        expected_size=size,
    )


def test_step_reproducibility_masks_only_file_name_timestamp(tmp_path: Path) -> None:
    first = tmp_path / "first.step"
    second = tmp_path / "second.step"
    first.write_bytes(_step_bytes(timestamp="2026-07-28T09:23:29"))
    second.write_bytes(_step_bytes(timestamp="2026-07-28T09:23:35"))

    assert _raw_binding(first)[0] != _raw_binding(second)[0]
    assert _reproducibility_hash(first) == _reproducibility_hash(second)


def test_step_reproducibility_keeps_geometry_and_other_header_fields_strict(
    tmp_path: Path,
) -> None:
    reference = tmp_path / "reference.step"
    geometry_changed = tmp_path / "geometry-changed.step"
    organization_changed = tmp_path / "organization-changed.step"
    reference.write_bytes(_step_bytes(timestamp="2026-07-28T09:23:29"))
    geometry_changed.write_bytes(
        _step_bytes(timestamp="2026-07-28T09:23:35", x_coordinate="1.")
    )
    organization_changed.write_bytes(
        _step_bytes(
            timestamp="2026-07-28T09:23:35",
            organization="Different Organization",
        )
    )

    reference_hash = _reproducibility_hash(reference)
    assert _reproducibility_hash(geometry_changed) != reference_hash
    assert _reproducibility_hash(organization_changed) != reference_hash


def _executor_for_rebuild(
    tmp_path: Path,
    *,
    rebuilt_step: bytes,
    canonical_geometry: bytes,
) -> GeneratedCadExecutor:
    def runner(
        _source: str,
        _parameters: dict[str, Any],
        out_dir: str | Path,
        **_kwargs: Any,
    ) -> CadResult:
        root = Path(out_dir)
        step_path = root / "part.step"
        stl_path = root / "part.stl"
        step_path.write_bytes(rebuilt_step)
        stl_path.write_bytes(b"runner-stl-not-authoritative")
        return CadResult(
            status="ok",
            containment_backend="fixture-containment",
            facts={"exports": {"step": str(step_path), "stl": str(stl_path)}},
        )

    def verifier(
        _step_path: str | Path,
        *,
        expected_sha256: str,
        expected_size_bytes: int,
        canonical_stl_path: str | Path,
        **_kwargs: Any,
    ) -> CadResult:
        output = Path(canonical_stl_path)
        output.write_bytes(canonical_geometry)
        return CadResult(
            status="ok",
            containment_backend="fixture-containment",
            facts={
                "source_sha256": expected_sha256,
                "source_size_bytes": expected_size_bytes,
                "canonical_stl_sha256": hashlib.sha256(
                    canonical_geometry
                ).hexdigest(),
                "canonical_stl_size_bytes": len(canonical_geometry),
                "solid_count": 1,
                "is_valid": True,
                "exports": {"stl": str(output)},
            },
        )

    executor = object.__new__(GeneratedCadExecutor)
    executor.root = tmp_path
    executor.reproducibility_runner = runner
    executor.artifact_verifier = verifier
    return executor


def _run_rebuild_gate(
    tmp_path: Path,
    *,
    rebuilt_step: bytes,
) -> dict[str, Any]:
    original = tmp_path / "original.step"
    original.write_bytes(_step_bytes(timestamp="2026-07-28T09:23:29"))
    original_sha256, original_size = _raw_binding(original)
    canonical_geometry = b"stable-canonical-geometry"
    executor = _executor_for_rebuild(
        tmp_path,
        rebuilt_step=rebuilt_step,
        canonical_geometry=canonical_geometry,
    )
    source = "def build(params):\n    return None\n"
    construction_record = create_construction_record(
        source=source,
        parameters={},
        artifact_sha256=original_sha256,
        artifact_size_bytes=original_size,
    )
    return executor._rebuild_proof(
        construction_record=construction_record,
        source=source,
        expected_step_path=original,
        expected_step_sha256=original_sha256,
        expected_step_size=original_size,
        expected_stl_sha256=hashlib.sha256(canonical_geometry).hexdigest(),
        expected_stl_size=len(canonical_geometry),
        cancelled=SimpleNamespace(is_set=lambda: False),
        deadline=time.monotonic() + 30,
        model_usage=(),
    )


def test_rebuild_gate_accepts_timestamp_only_step_difference(tmp_path: Path) -> None:
    proof = _run_rebuild_gate(
        tmp_path,
        rebuilt_step=_step_bytes(timestamp="2026-07-28T09:23:35"),
    )

    assert proof["clean_execution_count"] == 2


def test_rebuild_gate_rejects_genuine_step_geometry_difference(tmp_path: Path) -> None:
    with pytest.raises(
        GeneratedCadExecutionError,
        match="STEP artifact is nondeterministic",
    ):
        _run_rebuild_gate(
            tmp_path,
            rebuilt_step=_step_bytes(
                timestamp="2026-07-28T09:23:35",
                x_coordinate="1.",
            ),
        )

from __future__ import annotations

import hashlib

import cadquery as cq
import pytest

from cad_runner import verify_generated_step_artifact
from cad_runner.containment import detect_capabilities
from cad_runner.runner import verify_generated_step_artifact_with_declared_structure


def _sha256(path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _require_generated_containment() -> None:
    if not detect_capabilities().strong_generated_cad:
        pytest.skip("host lacks strong generated-CAD containment")


def test_generated_step_verifier_derives_repeatable_single_solid_stl(tmp_path) -> None:
    _require_generated_containment()
    step = tmp_path / "source.step"
    shape = cq.Workplane("XY").box(20, 10, 3).faces(">Z").workplane().hole(2)
    cq.exporters.export(shape, str(step))
    digest = _sha256(step)
    size = step.stat().st_size

    first = tmp_path / "first.stl"
    result = verify_generated_step_artifact(
        step,
        expected_sha256=digest,
        expected_size_bytes=size,
        canonical_stl_path=first,
    )
    assert result.ok, result
    assert result.facts["solid_count"] == 1
    assert result.facts["canonical_stl_sha256"] == _sha256(first)

    second = tmp_path / "second.stl"
    repeated = verify_generated_step_artifact(
        step,
        expected_sha256=digest,
        expected_size_bytes=size,
        canonical_stl_path=second,
        expected_stl_sha256=result.facts["canonical_stl_sha256"],
        expected_stl_size_bytes=result.facts["canonical_stl_size_bytes"],
    )
    assert repeated.ok, repeated
    assert first.read_bytes() == second.read_bytes()


def test_generated_step_verifier_accepts_bounded_collection(tmp_path) -> None:
    _require_generated_containment()
    step = tmp_path / "compound.step"
    left = cq.Solid.makeBox(2, 2, 2)
    right = cq.Solid.makeBox(2, 2, 2, cq.Vector(5, 0, 0))
    cq.exporters.export(cq.Compound.makeCompound([left, right]), str(step))

    undeclared = tmp_path / "undeclared.stl"
    rejected = verify_generated_step_artifact(
        step,
        expected_sha256=_sha256(step),
        expected_size_bytes=step.stat().st_size,
        canonical_stl_path=undeclared,
    )
    assert not rejected.ok
    assert rejected.error == (
        "generated STEP solid count does not match its declaration: "
        "declared 1, measured 2"
    )
    assert not undeclared.exists()

    first = tmp_path / "first.stl"
    result = verify_generated_step_artifact_with_declared_structure(
        step,
        expected_sha256=_sha256(step),
        expected_size_bytes=step.stat().st_size,
        expected_solid_count=2,
        canonical_stl_path=first,
    )

    assert result.ok, result
    assert result.facts["solid_count"] == 2
    # Canonical STL is re-tessellated from the exact STEP compound; its closed
    # mesh volume is the sum of both bodies (2*2*2 + 2*2*2 = 16 mm^3).
    assert result.facts["volume_mm3"] == pytest.approx(16.0, abs=1e-6)
    assert result.facts["canonical_stl_sha256"] == _sha256(first)
    assert len(result.facts["solids"]) == 2

    second = tmp_path / "second.stl"
    repeated = verify_generated_step_artifact_with_declared_structure(
        step,
        expected_sha256=_sha256(step),
        expected_size_bytes=step.stat().st_size,
        expected_solid_count=2,
        canonical_stl_path=second,
        expected_stl_sha256=result.facts["canonical_stl_sha256"],
        expected_stl_size_bytes=result.facts["canonical_stl_size_bytes"],
    )
    assert repeated.ok, repeated
    assert first.read_bytes() == second.read_bytes()


def test_generated_step_verifier_rejects_more_than_bounded_bodies(tmp_path) -> None:
    _require_generated_containment()
    step = tmp_path / "swarm.step"
    boxes = [
        cq.Solid.makeBox(1, 1, 1, cq.Vector(3 * index, 0, 0))
        for index in range(65)
    ]
    cq.exporters.export(cq.Compound.makeCompound(boxes), str(step))
    output = tmp_path / "swarm.stl"

    result = verify_generated_step_artifact(
        step,
        expected_sha256=_sha256(step),
        expected_size_bytes=step.stat().st_size,
        canonical_stl_path=output,
    )

    assert not result.ok
    assert not output.exists()


def test_generated_step_verifier_rejects_wrong_expected_stl_binding(tmp_path) -> None:
    _require_generated_containment()
    step = tmp_path / "source.step"
    cq.exporters.export(cq.Workplane("XY").box(5, 4, 3), str(step))
    output = tmp_path / "bound.stl"

    result = verify_generated_step_artifact(
        step,
        expected_sha256=_sha256(step),
        expected_size_bytes=step.stat().st_size,
        canonical_stl_path=output,
        expected_stl_sha256="0" * 64,
        expected_stl_size_bytes=1,
    )

    assert result.status == "protocol_error"
    assert result.error_type == "GeneratedArtifactBindingMismatch"
    assert not output.exists()

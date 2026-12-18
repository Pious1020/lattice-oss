from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import pytest

import cad_runner.topology_exporter as topology_exporter
from cad_runner.topology_exporter import (
    MetadataWriteError,
    export_geometry_bundle,
)


cq = pytest.importorskip(
    "cadquery",
    reason="native topology export compatibility requires CadQuery",
)


_REQUIRED_CHECKS = {
    "artifact_manifest_integrity",
    "gltf_mesh_integrity",
    "shape_sanity",
    "step_reimport",
    "stl_mesh_integrity",
}
_EXPECTED_CHECK_RECORDS = [
    {"code": "artifact_manifest_integrity", "status": "passed"},
    {"code": "gltf_mesh_integrity", "status": "passed"},
    {"code": "shape_sanity", "status": "passed"},
    {"code": "step_reimport", "status": "passed"},
    {"code": "stl_mesh_integrity", "status": "passed"},
]


def _stage(tmp_path: Path) -> Path:
    root = tmp_path.resolve(strict=True) / "native-stage"
    root.mkdir()
    return root


def _independent_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _assert_native_bundle(
    value: object,
    stage: Path,
    *,
    expected_volume_mm3: float,
    expected_solid_count: int,
) -> dict[str, object]:
    metadata = export_geometry_bundle(value, stage, cq_module=cq)
    artifact_records = metadata["artifacts"]
    assert isinstance(artifact_records, dict)
    assert {
        "raw_geometry.step",
        "raw_geometry.stl",
        "raw_geometry.gltf",
    } <= set(artifact_records)

    for name, raw_record in artifact_records.items():
        assert isinstance(name, str)
        assert isinstance(raw_record, dict)
        artifact = stage / name
        assert artifact.is_file()
        assert raw_record["size_bytes"] == artifact.stat().st_size
        assert raw_record["sha256"] == _independent_sha256(artifact)

    serialized = json.loads(
        (stage / "compilation_metadata.json").read_text(encoding="utf-8")
    )
    assert serialized == metadata
    assert metadata["schema_version"] == 1
    assert metadata["units"] == {
        "angle": "rad",
        "length": "mm",
        "volume": "mm3",
    }
    assert metadata["checks"] == _EXPECTED_CHECK_RECORDS
    assert {check["code"] for check in metadata["checks"]} == _REQUIRED_CHECKS

    shape = metadata["shape"]
    assert shape["solid_count"] == expected_solid_count
    assert shape["volume_mm3"] == pytest.approx(expected_volume_mm3, rel=1e-9)
    expected_tolerance = max(
        1.0e-7,
        float(shape["bounding_box_diagonal_mm"]) * 1.0e-4,
    )
    assert metadata["mesh"]["linear_tolerance_mm"] == pytest.approx(
        expected_tolerance,
        rel=1e-12,
    )
    assert metadata["mesh"]["linear_tolerance_auto_scaled"] is True
    assert metadata["mesh"]["linear_tolerance_policy"] == (
        "bbox_diagonal_relative_v2"
    )

    stl = metadata["mesh"]["stl_verification"]
    assert stl["triangle_count"] > 0
    assert stl["manifold_edge_count"] > 0
    assert stl["volume_mm3"] > 0.0
    assert stl["volume_delta_fraction"] <= (
        stl["maximum_allowed_volume_delta_fraction"]
    )

    gltf = metadata["mesh"]["gltf_verification"]
    assert gltf["scene_count"] >= 1
    assert gltf["node_count"] >= 1
    assert gltf["reachable_mesh_count"] >= 1
    assert gltf["primitive_count"] >= 1
    assert gltf["triangle_count"] >= 1

    reimported = cq.importers.importStep(str(stage / "raw_geometry.step"))
    reimported_solids = list(reimported.solids().vals())
    assert len(reimported_solids) == expected_solid_count
    assert sum(float(solid.Volume()) for solid in reimported_solids) == pytest.approx(
        expected_volume_mm3,
        rel=1e-9,
    )

    stage_entries = list(stage.iterdir())
    assert {path.name for path in stage_entries} == {
        *artifact_records,
        "compilation_metadata.json",
    }
    assert all(path.is_file() for path in stage_entries)
    assert not any(
        path.name.startswith(".raw_geometry-export-") for path in stage_entries
    )
    return metadata


@pytest.mark.parametrize("side_mm", [0.25, 20.0, 1_000.0])
def test_native_box_exports_across_geometry_scales(
    tmp_path: Path,
    side_mm: float,
) -> None:
    stage = _stage(tmp_path)
    value = cq.Workplane("XY").box(side_mm, side_mm, side_mm)

    metadata = _assert_native_bundle(
        value,
        stage,
        expected_volume_mm3=side_mm**3,
        expected_solid_count=1,
    )

    expected_diagonal = math.sqrt(3.0) * side_mm
    assert metadata["shape"]["bounding_box_diagonal_mm"] == pytest.approx(
        expected_diagonal,
        rel=1e-9,
        abs=1e-7,
    )


def test_native_sphere_exports_closed_curved_mesh(tmp_path: Path) -> None:
    stage = _stage(tmp_path)
    radius_mm = 5.0
    value = cq.Workplane("XY").sphere(radius_mm)

    _assert_native_bundle(
        value,
        stage,
        expected_volume_mm3=4.0 * math.pi * radius_mm**3 / 3.0,
        expected_solid_count=1,
    )


def test_native_through_hole_preserves_inner_shell(tmp_path: Path) -> None:
    stage = _stage(tmp_path)
    width_mm = 20.0
    depth_mm = 10.0
    hole_radius_mm = 3.0
    value = (
        cq.Workplane("XY")
        .box(width_mm, width_mm, depth_mm)
        .faces(">Z")
        .workplane()
        .hole(hole_radius_mm * 2.0)
    )

    _assert_native_bundle(
        value,
        stage,
        expected_volume_mm3=(
            width_mm * width_mm * depth_mm
            - math.pi * hole_radius_mm**2 * depth_mm
        ),
        expected_solid_count=1,
    )


def test_native_separated_compound_preserves_both_solids(tmp_path: Path) -> None:
    stage = _stage(tmp_path)
    first = cq.Workplane("XY").box(4.0, 4.0, 4.0).val()
    second = (
        cq.Workplane("XY")
        .box(2.0, 3.0, 4.0)
        .translate((10.0, 0.0, 0.0))
        .val()
    )
    value = cq.Compound.makeCompound([first, second])

    _assert_native_bundle(
        value,
        stage,
        expected_volume_mm3=4.0**3 + 2.0 * 3.0 * 4.0,
        expected_solid_count=2,
    )


def test_native_late_metadata_failure_rolls_back_every_artifact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stage = _stage(tmp_path)
    value = cq.Workplane("XY").box(2.0, 3.0, 4.0)
    observed_publication: dict[str, set[str]] = {}

    def reject_metadata(
        stage_path: Path, metadata: dict[str, object]
    ) -> None:
        artifacts = metadata["artifacts"]
        assert isinstance(artifacts, dict)
        observed_publication["artifacts"] = set(artifacts)
        assert {path.name for path in stage_path.iterdir()} == set(artifacts)
        assert not (stage_path / "compilation_metadata.json").exists()
        raise MetadataWriteError("forced native metadata failure")

    monkeypatch.setattr(topology_exporter, "_publish_metadata", reject_metadata)

    with pytest.raises(MetadataWriteError, match="forced native metadata failure"):
        export_geometry_bundle(value, stage, cq_module=cq)

    assert observed_publication["artifacts"] >= {
        "raw_geometry.step",
        "raw_geometry.stl",
        "raw_geometry.gltf",
    }
    assert list(stage.iterdir()) == []

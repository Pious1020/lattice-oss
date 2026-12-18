from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import cadquery as cq
import pytest

import cad_runner.assembly_export as assembly_export
from cad_runner.assembly_export import (
    ASSEMBLY_EXPORT_SCHEMA_VERSION,
    run_assembly_export,
)


def _pose(x: float = 0.0, y: float = 0.0, z: float = 0.0) -> dict:
    return {
        "translation_mm": [x, y, z],
        "rotation_quat": [1.0, 0.0, 0.0, 0.0],
    }


def _export(shape, path):
    cq.exporters.export(shape, str(path))
    assert path.is_file() and path.stat().st_size > 0
    return path


def test_run_assembly_export_returns_hash_bound_reimported_evidence(tmp_path):
    cube1_path = _export(cq.Workplane("XY").box(10, 10, 10), tmp_path / "cube1.step")
    cube2_path = _export(cq.Workplane("XY").box(10, 10, 10), tmp_path / "cube2.step")
    out_path = tmp_path / "assembly.step"
    parts = [
        {"id": "cube1", "step": str(cube1_path), "pose": _pose()},
        {"id": "cube2", "step": str(cube2_path), "pose": _pose(20.0)},
    ]

    result = run_assembly_export(parts, out_path)

    assert result.ok, (result.status, result.error_type, result.error, result.traceback)
    facts = result.facts
    assert facts["schema_version"] == ASSEMBLY_EXPORT_SCHEMA_VERSION
    assert facts["kind"] == "assembly_step_export"
    assert facts["path"] == str(out_path)
    assert facts["sha256"] == hashlib.sha256(out_path.read_bytes()).hexdigest()
    assert facts["size_bytes"] == out_path.stat().st_size
    assert facts["length_unit"] == "mm"
    assert facts["coordinate_convention"] == "right-handed-z-up"
    assert facts["solid_policy"] == "all_relevant_solids"
    assert facts["part_count"] == 2
    assert facts["solid_count"] == 2
    assert facts["reimport_verified"] is True
    assert [part["part_id"] for part in facts["parts"]] == ["cube1", "cube2"]
    assert [part["source_sha256"] for part in facts["parts"]] == [
        hashlib.sha256(cube1_path.read_bytes()).hexdigest(),
        hashlib.sha256(cube2_path.read_bytes()).hexdigest(),
    ]
    assert all(part["solid_policy"] == "all_relevant_solids" for part in facts["parts"])
    imported = cq.importers.importStep(str(out_path))
    solids = imported.solids().vals()
    assert len(solids) == 2
    bbox = imported.val().BoundingBox()
    assert bbox.xmax - bbox.xmin == pytest.approx(30.0, abs=1e-3)
    assert facts["bbox_mm"]["min"] == pytest.approx(
        [bbox.xmin, bbox.ymin, bbox.zmin], abs=1e-7
    )
    assert facts["bbox_mm"]["max"] == pytest.approx(
        [bbox.xmax, bbox.ymax, bbox.zmax], abs=1e-7
    )


def test_multisolid_parts_preserve_members_transforms_and_duplicates(tmp_path):
    first = cq.Workplane("XY").box(4.0, 6.0, 8.0).translate((-10.0, 0.0, 0.0)).val()
    second = cq.Workplane("XY").box(4.0, 6.0, 8.0).translate((10.0, 0.0, 0.0)).val()
    multi_path = _export(
        cq.Compound.makeCompound([first, second]), tmp_path / "multi.step"
    )
    pin_path = _export(
        cq.Workplane("XY").circle(2.0).extrude(12.0), tmp_path / "pin.step"
    )
    output = tmp_path / "assembly.step"

    result = run_assembly_export(
        [
            {"id": "brackets", "step": multi_path, "pose": _pose(5.0, 2.0, 1.0)},
            {"id": "pin", "step": pin_path, "pose": _pose()},
        ],
        output,
    )

    assert result.ok, (result.status, result.error_type, result.error)
    facts = result.facts
    assert facts["solid_count"] == 3
    brackets = facts["parts"][0]
    assert brackets["solid_count"] == 2
    left, right = brackets["solids"]
    assert left["solid_id"] != right["solid_id"]
    assert right["duplicate_geometry_of"] == left["solid_id"]
    assert right["coincident_duplicate"] is False
    assert left["source_transform_matrix_3x4"] != left["posed_transform_matrix_3x4"]
    assert len(cq.importers.importStep(str(output)).solids().vals()) == 3


def test_preexisting_output_is_preserved_without_launch(tmp_path, monkeypatch):
    source = _export(cq.Workplane("XY").box(1, 1, 1), tmp_path / "source.step")
    output = tmp_path / "assembly.step"
    output.write_bytes(b"owner bytes")
    monkeypatch.setattr(
        assembly_export.subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("subprocess must not launch"),
    )

    result = run_assembly_export([{"id": "part", "step": source}], output)

    assert not result.ok
    assert result.status == "policy_error"
    assert output.read_bytes() == b"owner bytes"


@pytest.mark.parametrize(
    "parts",
    [
        [],
        [{"id": "../escape", "step": "missing.step"}],
        [
            {"id": "same", "step": "SOURCE"},
            {"id": "same", "step": "SOURCE"},
        ],
        [
            {
                "id": "bad-pose",
                "step": "SOURCE",
                "pose": {"translation": [0, 0, 0], "rotation_quat": [1, 0, 0, 0]},
            }
        ],
        [
            {
                "id": "bad-unit-quaternion",
                "step": "SOURCE",
                "pose": {
                    "translation_mm": [0, 0, 0],
                    "rotation_quat": [2, 0, 0, 0],
                },
            }
        ],
    ],
)
def test_invalid_part_protocol_fails_before_output(tmp_path, parts):
    source = _export(cq.Workplane("XY").box(1, 1, 1), tmp_path / "source.step")
    rewritten = [
        {key: (str(source) if value == "SOURCE" else value) for key, value in part.items()}
        for part in parts
    ]
    output = tmp_path / "assembly.step"

    result = run_assembly_export(rewritten, output)

    assert not result.ok
    assert result.status == "policy_error"
    assert not output.exists()


def test_malformed_step_fails_closed_without_partial_output(tmp_path):
    source = tmp_path / "malformed.step"
    source.write_bytes(
        b"ISO-10303-21;\nHEADER;\nNOT VALID STEP DATA;\nEND-ISO-10303-21;\n"
    )
    output = tmp_path / "assembly.step"

    result = run_assembly_export([{"id": "bad", "step": source}], output)

    assert not result.ok
    assert result.status == "exec_error"
    assert not output.exists()


def test_parent_rejects_child_claim_without_exact_output_evidence(tmp_path, monkeypatch):
    source = _export(cq.Workplane("XY").box(1, 1, 1), tmp_path / "source.step")
    output = tmp_path / "assembly.step"

    def forged(command, **kwargs):
        config = json.loads(Path(command[-1]).read_text(encoding="utf-8"))
        Path(config["out"]).write_bytes(b"unverified child bytes")
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=json.dumps({"status": "ok", "facts": {}}),
            stderr="",
        )

    monkeypatch.setattr(assembly_export.subprocess, "run", forged)

    result = run_assembly_export([{"id": "part", "step": source}], output)

    assert not result.ok
    assert result.status == "protocol_error"
    assert result.error_type == "InvalidAssemblyExport"
    assert not output.exists()

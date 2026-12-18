"""Real-kernel proof for contained reference STEP measurement."""

from __future__ import annotations

import copy
from dataclasses import replace
import hashlib
import json
import math
from pathlib import Path

import pytest

from cad_runner.containment import detect_capabilities
import cad_runner.runner as runner
from cad_runner.runner import run_reference_step_facts
from cad_runner.step_measurements import measure_step_file

try:
    import cadquery as cq

    _CQ_AVAILABLE = True
except Exception:  # pragma: no cover - dependency-light quick lane
    cq = None
    _CQ_AVAILABLE = False


pytestmark = pytest.mark.skipif(not _CQ_AVAILABLE, reason="cadquery not available")


_TRANSLATION = [100.0, 200.0, 300.0]
_ROTATION_90_Z = [math.sqrt(0.5), 0.0, 0.0, math.sqrt(0.5)]
_FACT_KEYS = {
    "kind",
    "artifact_id",
    "body_id",
    "source_sha256",
    "source_size_bytes",
    "source_datum_id",
    "target_frame_id",
    "transform_id",
    "pose",
    "posed_export",
    "length_unit",
    "coordinate_convention",
    "solid_count",
    "is_valid",
    "volume_mm3",
    "bbox_mm",
    "obb_mm",
    "center_of_mass_mm",
    "solid_policy",
    "solids",
}


def _require_containment() -> None:
    capabilities = detect_capabilities()
    if not capabilities.network_enforced:
        pytest.skip(
            "reference STEP execution requires an enforced no-network CAD backend: "
            f"{capabilities.platform}/{capabilities.backend}"
        )


def _export_box(path: Path) -> Path:
    cq.exporters.export(cq.Workplane("XY").box(10.0, 20.0, 30.0), str(path))
    assert path.is_file() and path.stat().st_size > 0
    return path


def _run(
    path: Path,
    *,
    output: Path | None = None,
    translation: list[float] = _TRANSLATION,
    rotation: list[float] = _ROTATION_90_Z,
    hole_probes: list[dict] | None = None,
):
    data = path.read_bytes()
    return run_reference_step_facts(
        path,
        artifact_id="inp-reference-pcb",
        body_id="body:cmp-pcb:solid:0",
        expected_sha256=hashlib.sha256(data).hexdigest(),
        expected_size_bytes=len(data),
        source_datum_id="frm-pcb-origin",
        target_frame_id="frm-enclosure-interior",
        transform_id="xf-pcb-to-enclosure",
        translation_mm=translation,
        rotation_quat_wxyz=rotation,
        posed_output_path=output,
        hole_probes=hole_probes,
    )


@pytest.mark.parametrize(
    ("translation", "rotation", "expected_min", "expected_max"),
    [
        (
            [0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0, 0.0],
            [-5.0, -10.0, -15.0],
            [5.0, 10.0, 15.0],
        ),
        (
            _TRANSLATION,
            [1.0, 0.0, 0.0, 0.0],
            [95.0, 190.0, 285.0],
            [105.0, 210.0, 315.0],
        ),
        (
            [0.0, 0.0, 0.0],
            _ROTATION_90_Z,
            [-10.0, -5.0, -15.0],
            [10.0, 5.0, 15.0],
        ),
    ],
    ids=["identity", "translated", "rotated"],
)
def test_real_reference_step_is_posed_and_measured_inside_containment(
    tmp_path: Path,
    translation,
    rotation,
    expected_min,
    expected_max,
) -> None:
    _require_containment()
    step = _export_box(tmp_path / "pcb.step")
    output = tmp_path / "pcb-posed.step"
    source_bytes = step.read_bytes()

    result = _run(
        step,
        output=output,
        translation=translation,
        rotation=rotation,
    )

    assert result.ok, (result.status, result.error_type, result.error, result.traceback)
    assert result.containment_backend in {"darwin-sandbox", "linux-seccomp"}
    facts = result.facts
    assert set(facts) == _FACT_KEYS
    assert facts["kind"] == "reference_step_geometry"
    assert facts["artifact_id"] == "inp-reference-pcb"
    assert facts["body_id"] == "body:cmp-pcb:solid:0"
    assert facts["source_sha256"] == hashlib.sha256(source_bytes).hexdigest()
    assert facts["source_size_bytes"] == len(source_bytes)
    assert facts["source_datum_id"] == "frm-pcb-origin"
    assert facts["target_frame_id"] == "frm-enclosure-interior"
    assert facts["transform_id"] == "xf-pcb-to-enclosure"
    assert facts["pose"]["translation_mm"] == pytest.approx(translation)
    assert facts["pose"]["rotation_quat_wxyz"] == pytest.approx(rotation)
    assert facts["length_unit"] == "mm"
    assert facts["coordinate_convention"] == "right-handed-z-up"
    assert facts["solid_count"] == 1
    assert facts["solid_policy"] == "all_relevant_solids"
    assert len(facts["solids"]) == 1
    assert facts["solids"][0]["topology_ordinal"] == 0
    assert facts["solids"][0]["body_id"] == f"{facts['body_id']}:member:0"
    assert facts["solids"][0]["solid_id"].startswith("solid-")
    assert facts["is_valid"] is True
    assert facts["volume_mm3"] == pytest.approx(6000.0, rel=1e-9, abs=1e-7)
    assert facts["bbox_mm"]["min"] == pytest.approx(expected_min, abs=1e-7)
    assert facts["bbox_mm"]["max"] == pytest.approx(expected_max, abs=1e-7)
    assert facts["center_of_mass_mm"] == pytest.approx(translation, abs=1e-7)
    posed_export = facts["posed_export"]
    assert posed_export["path"] == str(output)
    assert posed_export["sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()
    assert posed_export["size_bytes"] == output.stat().st_size
    assert posed_export["source_sha256"] == facts["source_sha256"]
    assert posed_export["pose"] == facts["pose"]
    assert posed_export["target_frame_id"] == facts["target_frame_id"]
    assert posed_export["reimport_verified"] is True
    assert posed_export["bbox_mm"] == facts["bbox_mm"]
    assert posed_export["center_of_mass_mm"] == facts["center_of_mass_mm"]
    assert posed_export["volume_mm3"] == facts["volume_mm3"]
    assert posed_export["solid_policy"] == facts["solid_policy"]
    assert posed_export["solids"] == facts["solids"]
    reimported = cq.importers.importStep(str(output)).solids().vals()
    assert len(reimported) == 1
    bbox = reimported[0].BoundingBox()
    assert [bbox.xmin, bbox.ymin, bbox.zmin] == pytest.approx(expected_min, abs=1e-7)
    assert [bbox.xmax, bbox.ymax, bbox.zmax] == pytest.approx(expected_max, abs=1e-7)
    assert step.read_bytes() == source_bytes


def test_posed_reference_step_attaches_hash_bound_hole_and_wall_evidence(
    tmp_path: Path,
) -> None:
    _require_containment()
    points = [(-26.0, -16.0), (-26.0, 16.0), (26.0, -16.0), (26.0, 16.0)]
    board = (
        cq.Workplane("XY")
        .box(60.0, 40.0, 1.6)
        .translate((0.0, 0.0, -0.8))
        .faces(">Z")
        .workplane()
        .pushPoints(points)
        .hole(3.4)
    )
    step = tmp_path / "pcb-with-holes.step"
    output = tmp_path / "pcb-with-holes-posed.step"
    cq.exporters.export(board, str(step))
    probes = [
        {
            "id": f"ifc-pcb-holes-{index}",
            "axis": [0.0, 0.0, -1.0],
            "center_mm": [x, y, -0.8],
            "diameter_mm": 3.4,
            "center_tolerance_mm": 0.05,
            "diameter_tolerance_mm": 0.05,
            "axial_tolerance_mm": 0.05,
        }
        for index, (x, y) in enumerate(points)
    ]

    result = _run(
        step,
        output=output,
        translation=[0.0, 0.0, 0.0],
        rotation=[1.0, 0.0, 0.0, 0.0],
        hole_probes=probes,
    )

    assert result.ok, (result.status, result.error_type, result.error)
    measurement = result.facts["measured_geometry"]
    assert measurement["status"] == "ok"
    measured = measurement["facts"]
    assert measured["source_sha256"] == result.facts["posed_export"]["sha256"]
    assert measured["source_size_bytes"] == result.facts["posed_export"]["size_bytes"]
    assert [probe["id"] for probe in measured["hole_probe_results"]] == [
        probe["id"] for probe in probes
    ]
    assert all(probe["matched"] is True for probe in measured["hole_probe_results"])
    assert measured["wall_thickness_scope"] == (
        "complete_axis_aligned_z_prismatic_boundary_pairs"
    )
    assert measured["wall_thickness_evidence_complete"] is True
    assert measured["minimum_wall_thickness_mm"] == pytest.approx(1.6, abs=1e-6)


def test_reference_measurement_protocol_rejects_forged_nested_evidence(
    tmp_path: Path,
) -> None:
    points = [(-26.0, -16.0), (-26.0, 16.0), (26.0, -16.0), (26.0, 16.0)]
    board = (
        cq.Workplane("XY")
        .box(60.0, 40.0, 1.6)
        .translate((0.0, 0.0, -0.8))
        .faces(">Z")
        .workplane()
        .pushPoints(points)
        .hole(3.4)
    )
    step = tmp_path / "protocol-pcb.step"
    cq.exporters.export(board, str(step))
    probes = runner._validated_reference_hole_probes(
        [
            {
                "id": f"ifc-pcb-holes-{index}",
                "axis": [0.0, 0.0, -1.0],
                "center_mm": [x, y, -0.8],
                "diameter_mm": 3.4,
                "center_tolerance_mm": 0.05,
                "diameter_tolerance_mm": 0.05,
                "axial_tolerance_mm": 0.05,
            }
            for index, (x, y) in enumerate(points)
        ]
    )
    digest = hashlib.sha256(step.read_bytes()).hexdigest()
    measurement = measure_step_file(
        step,
        expected_sha256=digest,
        hole_probes=probes,
    )
    assert measurement["status"] == "ok", measurement
    measured = measurement["facts"]
    bounds = measured["bounding_box_mm"]
    reference_facts = {
        "bbox_mm": {
            "min": [bounds["x_min"], bounds["y_min"], bounds["z_min"]],
            "max": [bounds["x_max"], bounds["y_max"], bounds["z_max"]],
        },
        "center_of_mass_mm": measured["center_of_mass_mm"],
        "solid_count": measured["solid_count"],
        "volume_mm3": measured["volume_mm3"],
    }
    posed_export = {
        "sha256": digest,
        "size_bytes": step.stat().st_size,
    }
    assert (
        runner._reference_measurement_error(
            measurement,
            expected_hole_probes=probes,
            reference_facts=reference_facts,
            posed_export=posed_export,
        )
        is None
    )

    forged_hash = copy.deepcopy(measurement)
    forged_hash["facts"]["source_sha256"] = "0" * 64
    forged_openness = copy.deepcopy(measurement)
    forged_hole = forged_openness["facts"]["holes"][0]
    forged_hole["openness"]["positive_axis_end"] = "closed_by_material"
    forged_openness["facts"]["hole_probe_results"][0]["actual"] = copy.deepcopy(
        forged_hole
    )
    forged_wall = copy.deepcopy(measurement)
    forged_wall["facts"]["minimum_wall_solid_id"] = "solid-foreign"
    forged_probe = copy.deepcopy(measurement)
    forged_probe["facts"]["hole_probe_results"][0]["id"] = "ifc-foreign-0"

    for forged in (forged_hash, forged_openness, forged_wall, forged_probe):
        assert runner._reference_measurement_error(
            forged,
            expected_hole_probes=probes,
            reference_facts=reference_facts,
            posed_export=posed_export,
        )


def test_reference_measurement_rejects_multisolid_wall_summary_omission(
    tmp_path: Path,
) -> None:
    thick = cq.Workplane("XY").box(10.0, 10.0, 10.0).val()
    thin = (
        cq.Workplane("XY")
        .box(2.0, 2.0, 2.0)
        .translate((25.0, 0.0, 0.0))
        .val()
    )
    step = tmp_path / "two-solid-wall-protocol.step"
    cq.exporters.export(cq.Compound.makeCompound([thick, thin]), str(step))
    digest = hashlib.sha256(step.read_bytes()).hexdigest()
    measurement = measure_step_file(step, expected_sha256=digest)
    assert measurement["status"] == "ok", measurement
    measured = measurement["facts"]
    bounds = measured["bounding_box_mm"]
    reference_facts = {
        "bbox_mm": {
            "min": [bounds["x_min"], bounds["y_min"], bounds["z_min"]],
            "max": [bounds["x_max"], bounds["y_max"], bounds["z_max"]],
        },
        "center_of_mass_mm": measured["center_of_mass_mm"],
        "solid_count": measured["solid_count"],
        "volume_mm3": measured["volume_mm3"],
    }
    posed_export = {
        "sha256": digest,
        "size_bytes": step.stat().st_size,
    }
    assert measured["solid_count"] == 2
    assert (
        runner._reference_measurement_error(
            measurement,
            expected_hole_probes=[],
            reference_facts=reference_facts,
            posed_export=posed_export,
        )
        is None
    )

    forged = copy.deepcopy(measurement)
    summaries = forged["facts"]["wall_thickness_solid_summaries"]
    thin_summary = min(
        summaries, key=lambda summary: summary["minimum_wall_thickness_mm"]
    )
    retained_summary = max(
        summaries, key=lambda summary: summary["minimum_wall_thickness_mm"]
    )
    assert thin_summary["minimum_wall_thickness_mm"] < retained_summary[
        "minimum_wall_thickness_mm"
    ]
    forged["facts"]["wall_thickness_solid_summaries"] = [retained_summary]
    forged["facts"]["wall_thickness_probes"] = [
        record
        for record in forged["facts"]["wall_thickness_probes"]
        if record["solid_id"] != thin_summary["solid_id"]
    ]
    forged["facts"]["minimum_wall_thickness_mm"] = retained_summary[
        "minimum_wall_thickness_mm"
    ]
    forged["facts"]["minimum_wall_thickness_coordinate_mm"] = retained_summary[
        "minimum_wall_thickness_coordinate_mm"
    ]
    forged["facts"]["minimum_wall_solid_id"] = retained_summary["solid_id"]

    error = runner._reference_measurement_error(
        forged,
        expected_hole_probes=[],
        reference_facts=reference_facts,
        posed_export=posed_export,
    )
    assert error is not None
    assert "wall evidence" in error


def test_rejected_nested_reference_measurement_deletes_the_posed_export(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _require_containment()
    points = [(-26.0, -16.0), (-26.0, 16.0), (26.0, -16.0), (26.0, 16.0)]
    board = (
        cq.Workplane("XY")
        .box(60.0, 40.0, 1.6)
        .translate((0.0, 0.0, -0.8))
        .faces(">Z")
        .workplane()
        .pushPoints(points)
        .hole(3.4)
    )
    step = tmp_path / "tampered-protocol-pcb.step"
    output = tmp_path / "tampered-protocol-pcb-posed.step"
    cq.exporters.export(board, str(step))
    probes = [
        {
            "id": f"ifc-pcb-holes-{index}",
            "axis": [0.0, 0.0, -1.0],
            "center_mm": [x, y, -0.8],
            "diameter_mm": 3.4,
        }
        for index, (x, y) in enumerate(points)
    ]
    original_run_contained = runner._run_contained

    def forged_child(command, **kwargs):
        process = original_run_contained(command, **kwargs)
        payload = json.loads(process.stdout)
        payload["facts"]["measured_geometry"]["facts"]["source_sha256"] = "0" * 64
        return replace(process, stdout=json.dumps(payload))

    monkeypatch.setattr(runner, "_run_contained", forged_child)
    result = _run(
        step,
        output=output,
        translation=[0.0, 0.0, 0.0],
        rotation=[1.0, 0.0, 0.0, 0.0],
        hole_probes=probes,
    )

    assert result.status == "protocol_error"
    assert result.error_type == "InvalidReferenceMeasurement"
    assert not output.exists()


def test_real_multisolid_step_preserves_and_measures_every_body(
    tmp_path: Path,
) -> None:
    _require_containment()
    first = cq.Workplane("XY").box(10.0, 10.0, 10.0).val()
    second = cq.Workplane("XY").box(2.0, 2.0, 2.0).translate((25.0, 0.0, 0.0)).val()
    compound = cq.Compound.makeCompound([first, second])
    step = tmp_path / "two-bodies.step"
    cq.exporters.export(compound, str(step))

    result = _run(
        step,
        translation=[0.0, 0.0, 0.0],
        rotation=[1.0, 0.0, 0.0, 0.0],
    )

    assert result.ok, (result.status, result.error_type, result.error)
    facts = result.facts
    assert facts["solid_count"] == 2
    assert facts["solid_policy"] == "all_relevant_solids"
    assert facts["volume_mm3"] == pytest.approx(1008.0, abs=1e-7)
    assert facts["bbox_mm"]["min"] == pytest.approx([-5.0, -5.0, -5.0])
    assert facts["bbox_mm"]["max"] == pytest.approx([26.0, 5.0, 5.0])
    assert [solid["topology_ordinal"] for solid in facts["solids"]] == [0, 1]
    assert len({solid["solid_id"] for solid in facts["solids"]}) == 2
    assert [solid["volume_mm3"] for solid in facts["solids"]] == pytest.approx(
        [1000.0, 8.0], abs=1e-7
    )


def test_malformed_step_cannot_publish_geometry_facts(tmp_path: Path) -> None:
    _require_containment()
    step = tmp_path / "malformed.step"
    step.write_bytes(
        b"ISO-10303-21;\nHEADER;\nTHIS IS NOT VALID STEP DATA;\nEND-ISO-10303-21;\n"
    )

    result = _run(step)

    assert not result.ok
    assert result.status in {"exec_error", "protocol_error"}
    assert result.facts == {}
    assert result.error_type
    assert result.error

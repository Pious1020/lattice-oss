import math
from pathlib import Path

import pytest

from cad_runner import run_generated_part_source, run_interference, run_part_script

FIXTURES = Path(__file__).parent / "fixtures"

PROBES = [
    {"id": f"hole-{i}", "origin": [x, y, 2.0], "axis": [0, 0, 1], "dia_mm": 2.7, "thru": True}
    for i, (x, y) in enumerate([(15, 15), (-15, 15), (-15, -15), (15, -15)])
]


def test_good_plate_executes_exports_and_probes(tmp_path):
    r = run_part_script(
        FIXTURES / "good_plate.py", {"thickness_mm": 4.0}, tmp_path,
        name="plate", hole_probes=PROBES, trust_mode="trusted_codegen",
    )
    assert r.ok, r.error
    assert isinstance(r.containment_backend, str) and r.containment_backend
    assert isinstance(r.facts["build_seconds"], (int, float))
    assert r.facts["build_seconds"] >= 0
    assert r.facts["solid_count"] == 1 and r.facts["is_valid"]
    # 40*40*4 minus 4 holes
    assert 6000 < r.facts["volume_mm3"] < 6400
    assert Path(r.facts["exports"]["step"]).stat().st_size > 0
    assert Path(r.facts["exports"]["stl"]).stat().st_size > 0
    for h in r.facts["hole_probes"]:
        assert h["clear"] and h["has_wall"], h
    measured = r.facts["measured_geometry"]
    assert measured["status"] == "ok"
    assert len(measured["facts"]["source_sha256"]) == 64
    assert measured["facts"]["measurement_method_version"].startswith(
        "occ-step-measurement/"
    )
    assert all(probe["matched"] for probe in measured["facts"]["hole_probe_results"])
    assert measured["facts"]["wall_thickness_evidence_complete"] is True
    assert measured["facts"]["wall_thickness_scope"] == (
        "complete_axis_aligned_z_prismatic_boundary_pairs"
    )
    assert measured["facts"]["minimum_wall_thickness_mm"] == pytest.approx(3.65)


def test_missing_hole_detected_by_probe(tmp_path):
    # probe where there is NO hole -> bore obstructed
    bad_probe = [{"id": "hole-missing", "origin": [0, 0, 2.0], "axis": [0, 0, 1], "dia_mm": 2.7}]
    r = run_part_script(FIXTURES / "good_plate.py", {}, tmp_path, hole_probes=bad_probe)
    assert r.ok
    h = r.facts["hole_probes"][0]
    assert not h["clear"] and h["bore_obstruction_mm3"] > 1.0


def test_broken_script_reports_structured_error(tmp_path):
    r = run_part_script(FIXTURES / "broken_plate.py", {}, tmp_path)
    assert not r.ok
    assert r.status in ("exec_error", "no_solid")


def test_generated_multiface_workplane_error_is_actionable(tmp_path):
    source = '''import cadquery as cq


def build(params):
    part = cq.Workplane("XY").cylinder(10, 5)
    return part.faces().workplane()
'''

    result = run_generated_part_source(source, {}, tmp_path)

    assert result.status == "exec_error", result.as_dict()
    assert result.error_type == "CadQueryWorkplaneSelectionError"
    assert "script.py:6" in (result.error or "")
    assert "selector `.faces()` feeding `.workplane()`" in (result.error or "")
    assert "one intended planar face" in (result.error or "")
    assert not tuple(tmp_path.iterdir())


def test_generated_empty_union_operand_names_call_and_location(tmp_path):
    source = '''import cadquery as cq


def build(params):
    body = cq.Workplane("XY").box(10, 10, 10)
    fins = cq.Workplane("XY")
    return body.union(fins)
'''

    result = run_generated_part_source(source, {}, tmp_path)

    assert result.status == "exec_error", result.as_dict()
    assert result.error_type == "CadQueryEmptyBooleanOperandError"
    assert "script.py:7:" in (result.error or "")
    assert "call `.union(fins)` received a Workplane containing zero solids" in (
        result.error or ""
    )
    assert "initialize from the first generated solid" in (result.error or "")
    assert not tuple(tmp_path.iterdir())


def test_generated_empty_union_stack_names_call_and_location(tmp_path):
    source = '''import cadquery as cq


def build(params):
    empty = cq.Workplane("XY")
    return empty.union()
'''

    result = run_generated_part_source(source, {}, tmp_path)

    assert result.status == "exec_error", result.as_dict()
    assert result.error_type == "CadQueryEmptyBooleanOperandError"
    assert "script.py:6:" in (result.error or "")
    assert "call `.union()` received `None`" in (result.error or "")
    assert "Build and validate the Boolean operand" in (result.error or "")
    assert not tuple(tmp_path.iterdir())


def test_generated_empty_combine_stack_names_call_and_location(tmp_path):
    source = '''import cadquery as cq


def build(params):
    fins = cq.Workplane("XY")
    return fins.combine()
'''

    result = run_generated_part_source(source, {}, tmp_path)

    assert result.status == "exec_error", result.as_dict()
    assert result.error_type == "CadQueryEmptyBooleanOperandError"
    assert "script.py:6:" in (result.error or "")
    assert "call `.combine()` has no solids on its stack" in (result.error or "")
    assert "handle that branch explicitly" in (result.error or "")
    assert not tuple(tmp_path.iterdir())


def test_unknown_trust_mode_fails_before_execution(tmp_path):
    r = run_part_script(
        FIXTURES / "good_plate.py",
        {},
        tmp_path,
        trust_mode="trusted_codegen_typo",  # type: ignore[arg-type]
    )

    assert not r.ok
    assert r.status == "policy_error"
    assert r.error_type == "InvalidConfig"
    assert "unknown trust mode" in (r.error or "")
    assert not tuple(tmp_path.iterdir())


IDENTITY_POSE = {
    "translation_mm": [0.0, 0.0, 0.0],
    "rotation_quat_wxyz": [1.0, 0.0, 0.0, 0.0],
}


def _export_box(tmp_path, name, sx=10.0, sy=10.0, sz=10.0):
    r = run_part_script(
        FIXTURES / "box.py", {"sx_mm": sx, "sy_mm": sy, "sz_mm": sz}, tmp_path, name=name,
    )
    assert r.ok, r.error
    return r.facts["exports"]["step"]


def _pair(step_a, step_b, *, pose_b):
    return {
        "id_a": "cmp-a",
        "body_id_a": "body:cmp-a:solid:0",
        "step_a": step_a,
        "source_frame_id_a": "frm-a",
        "target_frame_id_a": "frm-world",
        "pose_a": IDENTITY_POSE,
        "id_b": "cmp-b",
        "body_id_b": "body:cmp-b:solid:0",
        "step_b": step_b,
        "source_frame_id_b": "frm-b",
        "target_frame_id_b": "frm-world",
        "pose_b": pose_b,
    }


def test_interference_detects_overlapping_boxes(tmp_path):
    step_a = _export_box(tmp_path, "box-a")
    step_b = _export_box(tmp_path, "box-b")
    pose_b = {
        "translation_mm": [5.0, 0.0, 0.0],
        "rotation_quat_wxyz": [1.0, 0.0, 0.0, 0.0],
    }
    r = run_interference([_pair(step_a, step_b, pose_b=pose_b)])
    assert r.ok, r.error
    rec = r.facts["interference"][0]
    assert rec["pair"] == ["cmp-a", "cmp-b"]
    assert rec["body_pair"] == ["body:cmp-a:solid:0", "body:cmp-b:solid:0"]
    assert rec["length_unit"] == "mm"
    assert rec["coordinate_convention"] == "right-handed-z-up"
    # two 10^3 boxes offset by 5mm in x overlap in a 5x10x10 mm region
    assert 490.0 < rec["common_volume_mm3"] < 510.0


def test_interference_clear_for_separated_boxes(tmp_path):
    step_a = _export_box(tmp_path, "box-a")
    step_b = _export_box(tmp_path, "box-b")
    pose_b = {
        "translation_mm": [50.0, 0.0, 0.0],
        "rotation_quat_wxyz": [1.0, 0.0, 0.0, 0.0],
    }
    r = run_interference([_pair(step_a, step_b, pose_b=pose_b)])
    assert r.ok, r.error
    rec = r.facts["interference"][0]
    assert rec["common_volume_mm3"] < 1e-6


def test_interference_applies_nonidentity_translation_and_rotation_once(tmp_path):
    step_a = _export_box(tmp_path, "rect-a", sx=20.0, sy=10.0, sz=10.0)
    step_b = _export_box(tmp_path, "rect-b", sx=20.0, sy=10.0, sz=10.0)
    pose_b = {
        "translation_mm": [10.0, 0.0, 0.0],
        "rotation_quat_wxyz": [math.sqrt(0.5), 0.0, 0.0, math.sqrt(0.5)],
    }

    result = run_interference([_pair(step_a, step_b, pose_b=pose_b)])

    assert result.ok, result.error
    record = result.facts["interference"][0]
    # A 20x10 body and the same body rotated 90 degrees, then translated 10 mm,
    # overlap by 5x10x10 mm. Ignoring, omitting, or double-applying either pose
    # produces a different volume.
    assert 490.0 < record["common_volume_mm3"] < 510.0


def test_interference_preserves_all_multisolid_members_and_stable_ids(tmp_path):
    import cadquery as cq

    left = cq.Workplane("XY").box(4.0, 4.0, 4.0).translate((-10.0, 0.0, 0.0)).val()
    right = cq.Workplane("XY").box(4.0, 4.0, 4.0).translate((10.0, 0.0, 0.0)).val()
    multi_path = tmp_path / "multi.step"
    target_path = tmp_path / "target.step"
    cq.exporters.export(cq.Compound.makeCompound([left, right]), str(multi_path))
    cq.exporters.export(
        cq.Workplane("XY").box(4.0, 4.0, 4.0).translate((10.0, 0.0, 0.0)),
        str(target_path),
    )

    result = run_interference(
        [_pair(str(multi_path), str(target_path), pose_b=IDENTITY_POSE)]
    )

    assert result.ok, (result.status, result.error_type, result.error)
    body_facts = {body["component_id"]: body for body in result.facts["bodies"]}
    assert body_facts["cmp-a"]["solid_count"] == 2
    assert body_facts["cmp-b"]["solid_count"] == 1
    assert body_facts["cmp-a"]["solid_policy"] == "all_relevant_solids"
    first, second = body_facts["cmp-a"]["solids"]
    assert first["solid_id"] != second["solid_id"]
    assert second["duplicate_geometry_of"] == first["solid_id"]
    assert second["coincident_duplicate"] is False
    record = result.facts["interference"][0]
    assert record["solid_policy"] == "all_relevant_solids"
    assert record["solid_count_pair"] == [2, 1]
    assert record["solid_ids_pair"][0] == [
        solid["solid_id"] for solid in body_facts["cmp-a"]["solids"]
    ]
    assert record["common_volume_mm3"] == pytest.approx(64.0, abs=1e-6)


def test_interference_malformed_step_fails_closed(tmp_path):
    step_a = _export_box(tmp_path, "valid")
    malformed = tmp_path / "malformed.step"
    malformed.write_bytes(
        b"ISO-10303-21;\nHEADER;\nNOT VALID STEP DATA;\nEND-ISO-10303-21;\n"
    )

    result = run_interference(
        [_pair(step_a, str(malformed), pose_b=IDENTITY_POSE)]
    )

    assert not result.ok
    assert result.status in {"exec_error", "protocol_error"}
    assert result.facts == {}

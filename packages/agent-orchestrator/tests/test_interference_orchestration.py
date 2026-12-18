"""A4 — the controller must run REAL posed-solid interference and let the release
gate block on overlap, instead of passing an empty interference fact list (which
made chk_interference a vacuous pass). Advisor CP-04.

These tests exercise the actual wiring with real STEP geometry: two boxes are
exported, posed to overlap (or clear), fed through the controller's
_compute_interference, and the resulting records are run through the real
validator chk_interference to prove release blocks correctly.
"""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
from types import SimpleNamespace

import cadquery as cq
import pytest

from agent_orchestrator.controller import DesignRunController
from cad_runner import run_reference_step_facts
from design_state import Component, GeometryRef
from validator.checks import CheckContext, chk_interference


def _export_box(
    tmp_path, name: str, *, sx: float = 10.0, sy: float = 10.0, sz: float = 10.0
) -> str:
    shape = cq.Workplane("XY").box(sx, sy, sz, centered=(True, True, True))
    path = tmp_path / f"{name}.step"
    cq.exporters.export(shape, str(path))
    return str(path)


def _pose(x: float = 0.0):
    return SimpleNamespace(t=(x, 0.0, 0.0), q=(1.0, 0.0, 0.0, 0.0))


def _controller(tmp_path):
    return DesignRunController(
        run_id="run-intf",
        project_id="prj-intf",
        entities=[
            Component(id="cmp-a", name="A", kind="generated", frame="frm-a"),
            Component(id="cmp-b", name="B", kind="generated", frame="frm-b"),
        ],
        out_dir=tmp_path,
    )


def _facts(step: str) -> dict:
    return {
        "exports": {"step": step},
        "solid_count": 1,
        "is_valid": True,
    }


def test_overlapping_parts_block_release(tmp_path):
    step_a = _export_box(tmp_path, "box-a")
    step_b = _export_box(tmp_path, "box-b")
    ctrl = _controller(tmp_path)
    facts_by_part = {
        "cmp-a": _facts(step_a),
        "cmp-b": _facts(step_b),
    }
    poses = {"cmp-a": _pose(0.0), "cmp-b": _pose(5.0)}  # 5mm overlap in x

    records, err = ctrl._compute_interference(facts_by_part, poses)
    assert err is None
    assert len(records) == 1
    assert records[0]["body_pair"] == [
        "body:cmp-a:solid:0",
        "body:cmp-b:solid:0",
    ]
    assert records[0]["common_volume_mm3"] > 100.0  # ~500 mm^3 overlap

    # The real release check must hard-fail on this record.
    ctx = CheckContext(facts={"interference": records})
    res = chk_interference(ctx)
    assert len(res) == 1
    assert res[0].status == "fail"
    assert res[0].severity == "hard"


def test_clear_parts_pass_release(tmp_path):
    step_a = _export_box(tmp_path, "box-a")
    step_b = _export_box(tmp_path, "box-b")
    ctrl = _controller(tmp_path)
    facts_by_part = {
        "cmp-a": _facts(step_a),
        "cmp-b": _facts(step_b),
    }
    poses = {"cmp-a": _pose(0.0), "cmp-b": _pose(50.0)}  # far apart

    records, err = ctrl._compute_interference(facts_by_part, poses)
    assert err is None
    assert len(records) == 1
    assert records[0]["common_volume_mm3"] < 1e-6

    ctx = CheckContext(facts={"interference": records})
    res = chk_interference(ctx)
    assert res[0].status == "pass"


def test_single_solid_is_not_vacuous(tmp_path):
    """With fewer than two exported solids there is genuinely no pair to test —
    an empty record list is honest, and it must not fabricate a passing check."""
    step_a = _export_box(tmp_path, "box-a")
    ctrl = _controller(tmp_path)
    records, err = ctrl._compute_interference(
        {"cmp-a": _facts(step_a)}, {"cmp-a": _pose(0.0)},
    )
    assert err is None
    assert records == []
    # No records -> chk_interference emits no results (nothing to certify).
    assert chk_interference(CheckContext(facts={"interference": records})) == []


def test_reference_binding_pose_is_composed_with_assembly_pose_once(tmp_path):
    step_a = _export_box(tmp_path, "rect-a", sx=20.0, sy=10.0)
    step_b = _export_box(tmp_path, "rect-b", sx=20.0, sy=10.0)
    controller = DesignRunController(
        run_id="run-reference-pose",
        project_id="prj-reference-pose",
        entities=[
            Component(id="cmp-a", name="A", kind="generated", frame="frm-a"),
            Component(
                id="cmp-b",
                name="B",
                kind="reference",
                frame="frm-b",
                geometry=GeometryRef(kind="none"),
            ),
        ],
        out_dir=tmp_path / "reference-pose",
    )
    source = Path(step_b)
    source_bytes = source.read_bytes()
    posed_step = tmp_path / "rect-b-posed.step"
    measured = run_reference_step_facts(
        source,
        artifact_id="inp-reference-b",
        body_id="body:cmp-b:solid:0",
        expected_sha256=hashlib.sha256(source_bytes).hexdigest(),
        expected_size_bytes=len(source_bytes),
        source_datum_id="dat-step-origin",
        target_frame_id="frm-b",
        transform_id="xf-cmp-b-reference-binding",
        translation_mm=[10.0, 0.0, 0.0],
        rotation_quat_wxyz=[
            math.sqrt(0.5),
            0.0,
            0.0,
            math.sqrt(0.5),
        ],
        posed_output_path=posed_step,
    )
    assert measured.ok, (measured.status, measured.error_type, measured.error)
    reference_facts = {
        **measured.facts,
        "exports": {"step": str(posed_step)},
    }

    records, error = controller._compute_interference(
        {"cmp-a": _facts(step_a), "cmp-b": reference_facts},
        {"cmp-a": _pose(), "cmp-b": _pose()},
    )

    assert error is None
    assert len(records) == 1
    assert 490.0 < records[0]["common_volume_mm3"] < 510.0
    assert records[0]["source_sha256_pair"][1] == hashlib.sha256(
        posed_step.read_bytes()
    ).hexdigest()
    assert records[0]["source_sha256_pair"][1] != hashlib.sha256(
        source_bytes
    ).hexdigest()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])

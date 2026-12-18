from __future__ import annotations

import hashlib
import json

from virtual_cad.cam import CAM_SCENE_VERSION, build_cam_scene, render_cam_svg


def _fixture():
    workspace = {
        "id": "workspace.cam",
        "generation": "gen-1",
        "source_geometry": {
            "id": "geometry.main",
            "kind": "step_geometry",
            "sha256": "a" * 64,
        },
        "stock": {
            "bounds_wcs_mm": {"minimum_mm": [0, 0, 0], "maximum_mm": [20, 10, 4]}
        },
        "fixtures": [
            {
                "id": "fixture.one",
                "bounds_wcs_mm": {"minimum_mm": [16, 1, 0], "maximum_mm": [19, 4, 8]},
            }
        ],
        "target": {
            "id": "target.one",
            "occupied_boxes_wcs_mm": [
                {"minimum_mm": [0, 0, 0], "maximum_mm": [20, 10, 3]}
            ],
            "void_boxes_wcs_mm": [
                {"minimum_mm": [5, 3, 0], "maximum_mm": [8, 7, 4]}
            ],
        },
    }
    plan = {
        "workspace_id": "workspace.cam",
        "operations": [
            {"id": "op.pocket", "kind": "pocket_2d", "tool_id": "tool.endmill", "order": 0}
        ],
        "motions": [
            {
                "sequence": 0,
                "kind": "rapid",
                "operation_id": "op.pocket",
                "tool_id": "tool.endmill",
                "start_mm": [1, 1, 8],
                "end_mm": [4, 4, 8],
                "center_mm": None,
                "clockwise": None,
                "phase": "rough",
            },
            {
                "sequence": 1,
                "kind": "feed",
                "operation_id": "op.pocket",
                "tool_id": "tool.endmill",
                "start_mm": [4, 4, 3],
                "end_mm": [12, 4, 3],
                "center_mm": None,
                "clockwise": None,
                "phase": "rough",
            },
        ],
    }
    plan_sha256 = hashlib.sha256(
        json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    simulation = {
        "plan_sha256": plan_sha256,
        "resolution_mm": 1.0,
        "safe": False,
        "removed_voxels": 12,
        "remaining_stock_voxels": 2,
        "gouged_target_voxels": 1,
        "issues": [
            {
                "code": "fixture_collision",
                "severity": "hard",
                "message": "fixture intersection",
                "position_mm": [17, 2, 3],
            }
        ],
    }
    return workspace, plan, simulation


def test_cam_scene_and_svg_are_deterministic_local_and_explicitly_unapproved() -> None:
    workspace, plan, simulation = _fixture()
    scene = build_cam_scene(workspace, plan, simulation)
    assert scene["schema_version"] == CAM_SCENE_VERSION
    assert scene["disposition"] == {
        "approval_state": "unapproved",
        "machine_ready": False,
        "human_manufacturing_approval_required": True,
    }
    svg = render_cam_svg(scene)
    assert svg == render_cam_svg(scene)
    assert svg.startswith('<svg xmlns="http://www.w3.org/2000/svg"')
    assert "UNAPPROVED" in svg and "MACHINE_READY=FALSE" in svg
    assert "https://" not in svg
    assert "<script" not in svg
    assert "/Users/" not in svg
    assert 'class="toolpath"' in svg
    assert 'class="issue hard"' in svg

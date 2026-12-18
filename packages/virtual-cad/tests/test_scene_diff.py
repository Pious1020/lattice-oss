from virtual_cad.scene_diff import diff_scenes, annotate_diff


def test_diff_scenes_basic():
    # 1. Setup base scene structure
    base_scene = {
        "scene_version": 1,
        "run": "run-1",
        "up": "z",
        "units": "mm",
        "nodes": [
            {
                "id": "node-kept",
                "name": "Kept Node",
                "matrix": [1.0] * 16,
                "mesh": "mesh-kept.stl",
            },
            {
                "id": "node-removed",
                "name": "Removed Node",
                "matrix": [1.0] * 16,
                "mesh": "mesh-removed.stl",
            },
            {
                "id": "node-moved",
                "name": "Moved Node",
                "matrix": [1.0] * 16,
                "mesh": "mesh-moved.stl",
            },
            {
                "id": "node-mesh-changed",
                "name": "Mesh Changed Node",
                "matrix": [1.0] * 16,
                "mesh": "mesh-old.stl",
            },
            {
                "id": "node-moved-and-mesh-changed",
                "name": "Both Changed Node",
                "matrix": [1.0] * 16,
                "mesh": "mesh-old.stl",
            },
        ],
        "failures": [
            {
                "type": "failed_check",
                "check": "chk-old-fail",
                "target": "node-kept",
                "message": "Old failure",
            },
            {
                "type": "failed_check",
                "check": "chk-kept-fail",
                "target": "node-moved",
                "message": "Kept failure",
            },
        ],
    }

    # 2. Setup new scene structure
    new_scene = {
        "scene_version": 1,
        "run": "run-2",
        "up": "z",
        "units": "mm",
        "nodes": [
            {
                "id": "node-kept",
                "name": "Kept Node",
                "matrix": [1.0] * 16,
                "mesh": "mesh-kept.stl",
            },
            {
                "id": "node-added",
                "name": "Added Node",
                "matrix": [1.0] * 16,
                "mesh": "mesh-added.stl",
            },
            {
                "id": "node-moved",
                "name": "Moved Node",
                # Matrix changes by 1.1e-6 (greater than 1e-6)
                "matrix": [1.0] * 15 + [1.0000011],
                "mesh": "mesh-moved.stl",
            },
            {
                "id": "node-mesh-changed",
                "name": "Mesh Changed Node",
                "matrix": [1.0] * 16,
                "mesh": "mesh-new.stl",
            },
            {
                "id": "node-moved-and-mesh-changed",
                "name": "Both Changed Node",
                # Matrix changes by 1.1e-6, and mesh changes
                "matrix": [1.0] * 15 + [1.0000011],
                "mesh": "mesh-new.stl",
            },
        ],
        "failures": [
            {
                "type": "failed_check",
                "check": "chk-kept-fail",
                "target": "node-moved",
                "message": "Kept failure",
            },
            {
                "type": "failed_check",
                "check": "chk-new-fail",
                "target": "node-added",
                "message": "New failure",
            },
        ],
    }

    diff = diff_scenes(base_scene, new_scene)

    # Validate output structure and contents
    assert diff["added_nodes"] == {"node-added"}
    assert diff["removed_nodes"] == {"node-removed"}
    assert diff["moved_nodes"] == {"node-moved", "node-moved-and-mesh-changed"}
    assert diff["mesh_changed"] == {"node-mesh-changed", "node-moved-and-mesh-changed"}

    # Validate failure delta
    # "chk-old-fail" is fixed because it was on "node-kept" in old but not in new.
    assert len(diff["failure_delta"]["fixed"]) == 1
    assert diff["failure_delta"]["fixed"][0]["check"] == "chk-old-fail"

    # "chk-new-fail" is new because it is in new but was not in old.
    assert len(diff["failure_delta"]["new"]) == 1
    assert diff["failure_delta"]["new"][0]["check"] == "chk-new-fail"


def test_diff_scenes_matrix_precision():
    # Verify that matrix delta threshold (1e-6) works correctly
    # 1.0000009 difference vs 1.0000001 difference
    old = {
        "nodes": [
            {"id": "n1", "matrix": [1.0] * 16},
            {"id": "n2", "matrix": [1.0] * 16},
        ]
    }
    new = {
        "nodes": [
            {"id": "n1", "matrix": [1.0] * 15 + [1.0000009]},  # delta = 9e-7 <= 1e-6 (no change)
            {"id": "n2", "matrix": [1.0] * 15 + [1.0000011]},  # delta = 1.1e-6 > 1e-6 (moved)
        ]
    }

    diff = diff_scenes(old, new)
    assert "n1" not in diff["moved_nodes"]
    assert "n2" in diff["moved_nodes"]


def test_annotate_diff():
    scene = {
        "nodes": [
            {"id": "node-added"},
            {"id": "node-moved"},
            {"id": "node-mesh-changed"},
            {"id": "node-unchanged"},
        ]
    }
    diff = {
        "added_nodes": {"node-added"},
        "moved_nodes": {"node-moved"},
        "mesh_changed": {"node-mesh-changed"},
        "removed_nodes": {"node-removed"},
    }

    annotated = annotate_diff(scene, diff)

    # Verify original scene is not mutated
    assert "highlight" not in scene["nodes"][0]

    # Verify annotations
    nodes_by_id = {node["id"]: node for node in annotated["nodes"]}
    assert nodes_by_id["node-added"]["highlight"] == "added"
    assert nodes_by_id["node-moved"]["highlight"] == "moved"
    assert nodes_by_id["node-mesh-changed"]["highlight"] == "mesh_changed"
    assert "highlight" not in nodes_by_id["node-unchanged"]

"""Scene diff utilities for Virtual CAD preview scenes.

Compares preview scenes to identify added/removed/moved nodes, changed meshes,
and changes in check failures. Also provides helper to annotate a scene with highlights.
"""

from __future__ import annotations

import copy
from typing import Any


def diff_scenes(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Compare two preview scenes and return the differences.

    Args:
        old: The old scene dictionary.
        new: The new scene dictionary.

    Returns:
        A dictionary containing:
            - added_nodes: set of node IDs in new but not in old.
            - removed_nodes: set of node IDs in old but not in new.
            - moved_nodes: set of node IDs in both with matrix delta > 1e-6.
            - mesh_changed: set of node IDs in both with differing mesh ref.
            - failure_delta: dict with keys "fixed" (list of failures in old but not new)
              and "new" (list of failures in new but not old).
    """
    old_nodes = {node["id"]: node for node in old.get("nodes", []) if "id" in node}
    new_nodes = {node["id"]: node for node in new.get("nodes", []) if "id" in node}

    old_ids = set(old_nodes.keys())
    new_ids = set(new_nodes.keys())

    added_nodes = new_ids - old_ids
    removed_nodes = old_ids - new_ids

    moved_nodes = set()
    mesh_changed = set()

    common_ids = old_ids & new_ids
    for node_id in common_ids:
        old_node = old_nodes[node_id]
        new_node = new_nodes[node_id]

        # Check matrix delta > 1e-6
        old_matrix = old_node.get("matrix")
        new_matrix = new_node.get("matrix")
        if old_matrix and new_matrix and len(old_matrix) == len(new_matrix):
            delta = max(abs(o - n) for o, n in zip(old_matrix, new_matrix))
            if delta > 1e-6:
                moved_nodes.add(node_id)

        # Check mesh ref differs
        if old_node.get("mesh") != new_node.get("mesh"):
            mesh_changed.add(node_id)

    # Compare failures
    old_failures = old.get("failures", [])
    new_failures = new.get("failures", [])

    unmatched_old = list(old_failures)
    new_failures_list = []

    for nf in new_failures:
        # Find a matching failure in unmatched_old by (check, target)
        match_idx = -1
        for idx, of in enumerate(unmatched_old):
            if of.get("check") == nf.get("check") and of.get("target") == nf.get("target"):
                match_idx = idx
                break
        if match_idx != -1:
            unmatched_old.pop(match_idx)
        else:
            new_failures_list.append(nf)

    fixed_failures = unmatched_old

    return {
        "added_nodes": added_nodes,
        "removed_nodes": removed_nodes,
        "moved_nodes": moved_nodes,
        "mesh_changed": mesh_changed,
        "failure_delta": {
            "fixed": fixed_failures,
            "new": new_failures_list,
        },
    }


def annotate_diff(new_scene: dict[str, Any], diff: dict[str, Any]) -> dict[str, Any]:
    """Create a copy of new_scene where changed node dicts gain a 'highlight' field.

    Args:
        new_scene: The new scene dictionary.
        diff: The diff dictionary returned by diff_scenes.

    Returns:
        A deep copy of new_scene with annotated highlights on nodes.
    """
    scene_copy = copy.deepcopy(new_scene)

    added = set(diff.get("added_nodes", []))
    moved = set(diff.get("moved_nodes", []))
    mesh_changed = set(diff.get("mesh_changed", []))

    for node in scene_copy.get("nodes", []):
        node_id = node.get("id")
        if not node_id:
            continue
        if node_id in added:
            node["highlight"] = "added"
        elif node_id in moved:
            node["highlight"] = "moved"
        elif node_id in mesh_changed:
            node["highlight"] = "mesh_changed"

    return scene_copy

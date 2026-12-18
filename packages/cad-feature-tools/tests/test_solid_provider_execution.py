from __future__ import annotations

from pathlib import Path

import pytest

from cad_feature_tools import TOOL_VERSION, create_provider


def _base_plan(*, width=24, height=18, distance=10):
    return {
        "document_id": "provider-solid-document",
        "features": [
            {
                "id": "base",
                "kind": "extrude",
                "operation": "new",
                "parameters": {
                    "distance_mm": distance,
                    "profile": {
                        "type": "rectangle",
                        "width_mm": width,
                        "height_mm": height,
                    },
                },
            }
        ],
    }


def _edge_selector():
    return {
        "id": "base-vertical-edges",
        "owner_feature_id": "base",
        "target_kind": "edge",
        "predicates": [
            {"kind": "geometry_class", "value": "line"},
            {"kind": "axis_parallel", "direction": [0, 0, 1], "tol_deg": 0.1},
        ],
        "cardinality": "all",
    }


def _top_face_selector():
    return {
        "id": "base-top-face",
        "owner_feature_id": "base",
        "target_kind": "face",
        "predicates": [
            {"kind": "normal", "direction": [0, 0, 1], "tol_deg": 0.1}
        ],
        "cardinality": "exactly_one",
        "disambiguator": {
            "kind": "extremum_along",
            "direction": [0, 0, 1],
            "sense": "max",
            "rank": 0,
        },
    }


SOLID_CALLS = (
    (
        "solid.extrude",
        {
            "profile": {"type": "rectangle", "width_mm": 12, "height_mm": 8},
            "distance": 6,
            "operation": "new",
        },
    ),
    (
        "solid.revolve",
        {
            "profile": {
                "type": "rectangle",
                "width_mm": 2,
                "height_mm": 8,
                "center_mm": [5, 0],
            },
            "axis": {"reference": "Y"},
            "angle": 270,
            "operation": "new",
        },
    ),
    (
        "solid.sweep",
        {
            "profile": {"type": "circle", "radius_mm": 2},
            "path": {
                "type": "polyline",
                "points": [[0, 0, 0], [0, 0, 14]],
            },
            "orientation": "frenet",
            "result": "solid",
            "operation": "new",
        },
    ),
    (
        "solid.loft",
        {
            "profiles": [
                {"type": "rectangle", "width_mm": 10, "height_mm": 8, "z_mm": 0},
                {"type": "circle", "radius_mm": 3, "z_mm": 10},
            ],
            "result": "solid",
            "transition": "smooth",
            "operation": "new",
        },
    ),
    (
        "solid.hole",
        {
            "plan": _base_plan(),
            "hole_type": "drilled",
            "diameter": 4,
            "depth": "through",
            "center_mm": [0, 0, 10],
            "axis": [0, 0, -1],
        },
    ),
    (
        "solid.thread",
        {
            "plan": _base_plan(width=18, height=18, distance=8),
            "thread_type": "internal",
            "representation": "cosmetic",
            "diameter": 10,
            "pitch": 1.5,
            "length": 6,
            "handedness": "right",
            "center_mm": [0, 0, 0],
            "axis": [0, 0, 1],
        },
    ),
    (
        "solid.shell",
        {
            "plan": _base_plan(),
            "thickness": 1,
            "direction": "inward",
            "remove_faces": [_top_face_selector()],
        },
    ),
    (
        "solid.fillet",
        {"plan": _base_plan(), "radius": 1, "selector": _edge_selector()},
    ),
    (
        "solid.chamfer",
        {
            "plan": _base_plan(),
            "distance": 1,
            "distance_two": 0.5,
            "selector": _edge_selector(),
        },
    ),
    (
        "solid.pattern",
        {
            "plan": {
                "document_id": "provider-pattern-document",
                "features": [
                    {
                        "id": "seed",
                        "kind": "extrude",
                        "operation": "new",
                        "parameters": {
                            "distance_mm": 3,
                            "profile": {
                                "type": "circle",
                                "radius_mm": 2,
                                "center_mm": [5, 0],
                            },
                        },
                    }
                ],
            },
            "pattern_type": "rectangular",
            "seed_feature_id": "seed",
            "count": 3,
            "spacing": 10,
            "operation": "add",
        },
    ),
)


@pytest.mark.parametrize(("tool_id", "arguments"), SOLID_CALLS)
def test_each_solid_tool_executes_through_provider_with_exported_evidence(
    tmp_path,
    tool_id,
    arguments,
):
    result = create_provider(artifact_root=tmp_path).execute(
        {
            "call_id": f"call-{tool_id.replace('.', '-')}",
            "tool_id": tool_id,
            "tool_version": TOOL_VERSION,
            "arguments": arguments,
            "workspace": str(tmp_path),
            "generation": "generation-provider-solid",
            "dry_run": False,
        }
    )

    assert result["status"] == "success", result
    assert result["error"] is None
    assert result["measurements"]["is_valid"] is True
    assert result["measurements"]["solid_count"] >= 1
    assert result["measurements"]["watertight"] is True
    assert result["evidence"]["geometry"]["status"] == "passed"
    assert result["evidence"]["artifacts"]["step_reimport_verified"] is True
    assert result["artifacts"]["canonical_ir"]["features"][-1]["kind"] == (
        tool_id.removeprefix("solid.")
    )
    assert result["artifacts"]["deterministic_source"].startswith(
        '"""GENERATED by lattice cad_generation feature kernel'
    )
    assert result["artifacts"]["topology_map"][
        "raw_kernel_indexes_are_diagnostic_only"
    ] is True
    assert result["artifacts"]["dfm_facts"]["facts_only"] is True
    assert result["artifacts"]["dfma_evaluation"]["evaluator"] == (
        "dfma.evaluate_dfma"
    )
    artifact_types = {
        artifact["artifact_type"] for artifact in result["artifacts"]["files"]
    }
    assert {"canonical_ir", "deterministic_source", "step", "stl"}.issubset(
        artifact_types
    )


def test_provider_preserves_explicit_boolean_operation_in_feature_dag(tmp_path):
    result = create_provider(artifact_root=tmp_path).execute(
        {
            "call_id": "call-provider-subtract",
            "tool_id": "solid.extrude",
            "tool_version": TOOL_VERSION,
            "arguments": {
                "plan": _base_plan(),
                "profile": {"type": "circle", "radius_mm": 3},
                "distance": 10,
                "operation": "subtract",
            },
            "workspace": str(tmp_path),
            "generation": "generation-provider-subtract",
            "dry_run": False,
        }
    )

    assert result["status"] == "success", result
    feature = result["artifacts"]["canonical_ir"]["features"][-1]
    assert feature["operation"] == "subtract"
    assert result["measurements"]["volume_mm3"] < 24 * 18 * 10


def test_provider_reports_surface_applicability_without_solid_export_claims(tmp_path):
    result = create_provider(artifact_root=tmp_path).execute(
        {
            "call_id": "call-provider-surface-loft",
            "tool_id": "solid.loft",
            "tool_version": TOOL_VERSION,
            "arguments": {
                "feature_id": "feature-surface-loft",
                "profiles": [
                    {"type": "circle", "radius_mm": 5, "z_mm": 0},
                    {"type": "circle", "radius_mm": 2, "z_mm": 8},
                ],
                "result": "surface",
                "transition": "smooth",
                "operation": "new",
            },
            "workspace": str(tmp_path),
            "generation": "generation-provider-surface",
            "dry_run": False,
        }
    )

    assert result["status"] == "success", result
    assert result["measurements"]["solid_count"] == 0
    assert result["measurements"]["watertight"] is False
    assert "no watertight-solid claim" in result["evidence"]["geometry"][
        "applicability"
    ]
    artifact_types = {
        artifact["artifact_type"] for artifact in result["artifacts"]["files"]
    }
    assert "step" not in artifact_types
    assert "stl" not in artifact_types


def test_private_artifact_allocation_does_not_follow_generation_symlinks(tmp_path):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    (allowed / "generation-symlink").symlink_to(outside, target_is_directory=True)

    result = create_provider(artifact_root=allowed).execute(
        {
            "call_id": "call-symlink-proof",
            "tool_id": "solid.extrude",
            "tool_version": TOOL_VERSION,
            "arguments": {
                "profile": {"type": "rectangle", "width_mm": 4, "height_mm": 3},
                "distance": 2,
                "operation": "new",
            },
            "workspace": str(allowed),
            "generation": "generation-symlink",
            "dry_run": False,
        }
    )

    assert result["status"] == "success", result
    assert not any(outside.iterdir())
    assert all(
        Path(artifact["path"]).resolve().is_relative_to(allowed.resolve())
        for artifact in result["artifacts"]["files"]
    )


def test_provider_rejects_presence_only_invalid_solid_evidence(tmp_path, monkeypatch):
    def invalid_backend(_request, *, artifact_root):
        assert artifact_root == tmp_path.resolve()
        artifact_types = {
            "canonical_ir",
            "deterministic_source",
            "dfm_facts",
            "dfma_evaluation",
            "preview_scene",
            "step",
            "stl",
            "topology_map",
        }
        return {
            "status": "success",
            "artifacts": [
                {"artifact_type": artifact_type}
                for artifact_type in sorted(artifact_types)
            ],
            "canonical_ir": {"document_id": "document-invalid-proof"},
            "source": "deterministic source",
            "dfm_facts": {"facts_only": True},
            "dfma_evaluation": {"status": "not_evaluated"},
            "preview_scene": {"nodes": []},
            "topology_map": {"owners": {}},
            "measurements": {
                "bbox_mm": {"min": [0, 0, 0], "max": [1, 1, 1]},
                "is_valid": False,
                "solid_count": 1,
                "watertight": True,
            },
            "evidence": {
                "geometry": {"status": "passed"},
                "artifacts": {
                    "step_reimport_verified": True,
                    "deterministic_normalization": {
                        "public_gltf_reverified": True,
                        "public_stl_reverified": True,
                        "step_reimport_verified": True,
                    },
                },
            },
        }

    monkeypatch.setattr(
        "cad_feature_tools.provider._execute_solid_call",
        invalid_backend,
    )
    result = create_provider(artifact_root=tmp_path).execute(
        {
            "call_id": "call-invalid-proof",
            "tool_id": "solid.extrude",
            "tool_version": TOOL_VERSION,
            "arguments": {
                "profile": {"type": "rectangle", "width_mm": 2, "height_mm": 2},
                "distance": 1,
            },
            "workspace": str(tmp_path),
            "generation": "generation-invalid-proof",
            "dry_run": False,
        }
    )

    assert result["status"] == "failure"
    assert result["error"]["code"] == "execution_error"

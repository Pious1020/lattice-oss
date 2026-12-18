from __future__ import annotations

import json
import math
import tomllib
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from cad_feature_tools import (
    PROTOCOL_VERSION,
    PROVIDER_ID,
    TOOL_IDS,
    TOOL_VERSION,
    canonical_descriptor_json,
    create_provider,
)

EXPECTED_TOOL_IDS = (
    "sketch.line",
    "sketch.rectangle",
    "sketch.circle",
    "sketch.arc",
    "sketch.spline",
    "sketch.offset",
    "sketch.mirror",
    "sketch.trim",
    "sketch.extend",
    "sketch.dimension",
    "sketch.constraint",
    "solid.extrude",
    "solid.revolve",
    "solid.sweep",
    "solid.loft",
    "solid.hole",
    "solid.thread",
    "solid.shell",
    "solid.fillet",
    "solid.chamfer",
    "solid.pattern",
)


def test_declared_entry_point_loads_and_returns_protocol_v1_provider():
    package_root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((package_root / "pyproject.toml").read_text(encoding="utf-8"))
    entries = project["project"]["entry-points"]["lattice.cad_tools.v1"]

    assert entries == {
        "feature_kernel": "cad_feature_tools.provider:create_provider"
    }
    factory = EntryPoint(
        name="feature_kernel",
        value=entries["feature_kernel"],
        group="lattice.cad_tools.v1",
    ).load()
    provider = factory()
    assert provider.protocol_version == 1
    assert len(provider.descriptors()) == 21


def test_provider_has_all_21_versioned_deterministic_descriptors():
    provider = create_provider()
    first = provider.descriptors()
    second = provider.descriptors()

    assert provider.protocol_version == PROTOCOL_VERSION == 1
    assert provider.provider_id == PROVIDER_ID
    assert TOOL_IDS == EXPECTED_TOOL_IDS
    assert tuple(item["tool_id"] for item in first) == tuple(sorted(EXPECTED_TOOL_IDS))
    assert first == second
    assert first is not second
    assert len(first) == 21
    assert canonical_descriptor_json() == provider.canonical_descriptors()
    assert json.dumps(first, sort_keys=True, separators=(",", ":")) == (
        canonical_descriptor_json()
    )


@pytest.mark.parametrize("tool_id", EXPECTED_TOOL_IDS)
def test_each_descriptor_exposes_the_full_protocol_contract(tool_id):
    descriptor = create_provider().descriptor(tool_id)
    assert descriptor["protocol_version"] == 1
    assert descriptor["provider_id"] == PROVIDER_ID
    assert descriptor["version"] == TOOL_VERSION
    assert descriptor["category"] in {"sketch", "solid_feature"}
    assert descriptor["description"]
    assert descriptor["risk_class"]
    assert descriptor["required_capabilities"]
    assert descriptor["artifact_types"]
    assert descriptor["evidence_requirements"]
    assert descriptor["input_schema"]["$schema"].endswith("2020-12/schema")
    assert descriptor["input_schema"]["additionalProperties"] is False
    assert descriptor["output_schema"]["additionalProperties"] is False
    serialized = json.dumps(descriptor["input_schema"], sort_keys=True)
    assert "kernel_index" not in serialized
    assert "edge_index" not in serialized


def test_descriptor_results_are_isolated_from_caller_mutation():
    provider = create_provider()
    changed = provider.descriptor("sketch.line")
    changed["input_schema"]["properties"]["arguments"] = {}
    pristine = provider.descriptor("sketch.line")
    assert pristine["input_schema"]["properties"]["arguments"] != {}


def test_invalid_call_returns_bounded_structured_error():
    result = create_provider().execute({"call_id": "missing-fields"})
    assert result["status"] == "failure"
    assert result["error"]["code"] == "invalid_request"
    assert len(result["error"]["message"]) <= 512
    assert set(result) == {
        "status",
        "artifacts",
        "measurements",
        "evidence",
        "warnings",
        "provenance",
        "error",
    }


def test_dry_run_validates_without_creating_geometry(tmp_path):
    result = create_provider().execute({
        "call_id": "call-line-dry",
        "tool_id": "sketch.line",
        "tool_version": TOOL_VERSION,
        "arguments": {"start": [0, 0], "end": [10, 0]},
        "workspace": str(tmp_path),
        "generation": "generation-1",
        "dry_run": True,
    })
    assert result["status"] == "dry_run"
    assert result["evidence"]["geometry_executed"] is False
    assert not any(tmp_path.iterdir())
    assert result["error"] is None


def test_generation_grammar_matches_the_artifact_kernel(tmp_path):
    result = create_provider().execute({
        "call_id": "call-line-colon-generation",
        "tool_id": "sketch.line",
        "tool_version": TOOL_VERSION,
        "arguments": {"start": [0, 0], "end": [10, 0]},
        "workspace": str(tmp_path),
        "generation": "generation:1",
        "dry_run": True,
    })

    assert result["status"] == "failure"
    assert result["error"]["code"] == "invalid_request"
    assert result["error"]["details"]["field"] == "generation"


def _call(tmp_path, tool_id, arguments, *, dry_run=True):
    return {
        "call_id": f"call-{tool_id.replace('.', '-')}",
        "tool_id": tool_id,
        "tool_version": TOOL_VERSION,
        "arguments": arguments,
        "workspace": str(tmp_path),
        "generation": "generation-1",
        "dry_run": dry_run,
    }


def _solid_plan():
    return {
        "document_id": "document-descriptor-test",
        "features": [
            {
                "id": "feature-seed",
                "kind": "extrude",
                "operation": "new",
                "parameters": {
                    "distance_mm": 2,
                    "profile": {"type": "rectangle", "width_mm": 4, "height_mm": 3},
                },
            }
        ],
    }


@pytest.mark.parametrize(
    ("tool_id", "arguments"),
    [
        ("sketch.line", {"start": [0, 0], "end": ["ten", 0]}),
        ("sketch.line", {"start": [0, 0], "end": [math.nan, 0]}),
        ("sketch.rectangle", {"mode": "diagonal", "corner_a": [0, 0], "corner_b": [1, 1]}),
        ("sketch.rectangle", {"mode": "center", "center": [0, 0], "width": -1, "height": 2}),
        ("sketch.circle", {"center": [0, 0], "radius": 1, "diameter": 2}),
        ("sketch.arc", {"mode": "three_points", "start": [0, 0], "end": [1, 1]}),
        ("solid.pattern", {"pattern_type": "rectangular", "seed_feature_id": "seed", "count": 0}),
        (
            "solid.revolve",
            {
                "profile": {"type": "rectangle", "width_mm": 2, "height_mm": 4},
                "axis": {"start_mm": [0, 0], "end_mm": [0, 0, 1]},
                "angle": 90,
            },
        ),
        (
            "solid.hole",
            {
                "plan": _solid_plan(),
                "hole_type": "drilled",
                "diameter": 2,
                "depth": "through",
                "termination": "blind",
            },
        ),
        (
            "solid.hole",
            {
                "plan": _solid_plan(),
                "hole_type": "counterbored",
                "diameter": 2,
                "depth": "through",
            },
        ),
        (
            "solid.pattern",
            {
                "plan": _solid_plan(),
                "pattern_type": "circular",
                "seed_feature_id": "feature-seed",
                "count": 1,
            },
        ),
        (
            "solid.pattern",
            {
                "plan": _solid_plan(),
                "pattern_type": "path",
                "seed_feature_id": "feature-seed",
                "count": 2,
            },
        ),
    ],
)
def test_dry_run_rejects_values_that_violate_the_published_schema(
    tmp_path,
    tool_id,
    arguments,
):
    result = create_provider().execute(_call(tmp_path, tool_id, arguments))
    assert result["status"] == "failure"
    assert result["error"]["code"] == "invalid_request"


def test_unrepresentably_large_number_returns_a_bounded_invalid_request(tmp_path):
    result = create_provider().execute(
        _call(
            tmp_path,
            "solid.extrude",
            {
                "profile": {"type": "rectangle", "width_mm": 2, "height_mm": 2},
                "distance": 10**10_000,
            },
        )
    )

    assert result["status"] == "failure"
    assert result["error"]["code"] == "invalid_request"
    assert len(result["error"]["message"]) <= 512


def test_transient_topology_indexes_are_rejected_even_inside_nested_plans(tmp_path):
    selector = {
        "id": "selector-edge",
        "owner_feature_id": "feature-seed",
        "target_kind": "edge",
        "predicates": [{"kind": "geometry_class", "value": "line"}],
        "cardinality": "exactly_one",
        "debug_kernel_index": 7,
    }
    result = create_provider().execute(
        _call(tmp_path, "solid.fillet", {"radius": 1, "selector": selector})
    )
    assert result["status"] == "failure"
    assert "transient topology indexes" in result["error"]["message"]

    nested_plan = _solid_plan()
    nested_plan["features"][0]["parameters"]["selector"] = {
        "id": "selector-nested-edge",
        "owner_feature_id": "feature-seed",
        "target_kind": "edge",
        "predicates": [{"kind": "geometry_class", "value": "line"}],
        "cardinality": "exactly_one",
        "index": 0,
    }
    nested = create_provider().execute(
        _call(
            tmp_path,
            "solid.extrude",
            {
                "plan": nested_plan,
                "profile": {"type": "circle", "radius_mm": 1},
                "distance": 1,
            },
        )
    )
    assert nested["status"] == "failure"
    assert nested["error"]["code"] == "invalid_request"


def test_embedded_feature_ids_are_validated_before_dry_run_success(tmp_path):
    plan = _solid_plan()
    plan["features"][0]["id"] = "../../transient"
    result = create_provider().execute(
        _call(
            tmp_path,
            "solid.extrude",
            {
                "plan": plan,
                "profile": {"type": "circle", "radius_mm": 1},
                "distance": 1,
            },
        )
    )

    assert result["status"] == "failure"
    assert result["error"]["code"] == "invalid_request"


def test_semantic_selector_schema_is_closed_and_deterministic(tmp_path):
    selector = {
        "id": "selector-edge",
        "owner_feature_id": "feature-seed",
        "target_kind": "edge",
        "predicates": [
            {"kind": "geometry_class", "value": "line"},
            {"kind": "axis_parallel", "direction": [0, 0, 1], "tol_deg": 0.1},
        ],
        "cardinality": "exactly_one",
        "disambiguator": {
            "kind": "extremum_along",
            "direction": [1, 0, 0],
            "sense": "max",
            "rank": 0,
        },
    }
    result = create_provider().execute(
        _call(
            tmp_path,
            "solid.fillet",
            {"plan": _solid_plan(), "radius": 1, "selector": selector},
        )
    )
    assert result["status"] == "dry_run"
    assert result["error"] is None


def test_non_dry_execution_requires_an_injected_artifact_root(tmp_path):
    result = create_provider().execute(
        _call(
            tmp_path,
            "sketch.line",
            {"start": [0, 0], "end": [1, 0]},
            dry_run=False,
        )
    )

    assert result["status"] == "failure"
    assert result["error"]["code"] == "invalid_request"
    assert "provider-configured artifact root" in result["error"]["message"]


def test_injected_artifact_root_rejects_workspace_escape(tmp_path):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    call = _call(
        outside,
        "sketch.line",
        {"start": [0, 0], "end": [1, 0]},
        dry_run=False,
    )
    result = create_provider(artifact_root=allowed).execute(call)

    assert result["status"] == "failure"
    assert result["error"]["code"] == "invalid_request"
    assert "outside the provider-configured artifact root" in result["error"]["message"]

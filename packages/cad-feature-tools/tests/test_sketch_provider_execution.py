from __future__ import annotations

import copy

import pytest

from cad_feature_tools import TOOL_VERSION, create_provider


def _execute(tmp_path, tool_id, arguments, *, call_id=None):
    result = create_provider(artifact_root=tmp_path).execute({
        "call_id": call_id or f"call-{tool_id.replace('.', '-')}",
        "tool_id": tool_id,
        "tool_version": TOOL_VERSION,
        "arguments": arguments,
        "workspace": str(tmp_path),
        "generation": "generation-1",
        "dry_run": False,
    })
    return result


def _document(result):
    assert result["status"] == "success", result
    return result["artifacts"]["canonical_ir"]


@pytest.mark.parametrize(
    ("tool_id", "arguments", "expected_entities"),
    [
        ("sketch.line", {"start": [0, 0], "end": [10, 0]}, 1),
        (
            "sketch.rectangle",
            {"mode": "center", "center": [0, 0], "width": 20, "height": 10},
            4,
        ),
        ("sketch.circle", {"center": [0, 0], "diameter": 10}, 1),
        (
            "sketch.arc",
            {
                "mode": "three_points",
                "start": [-5, 0],
                "middle": [0, 5],
                "end": [5, 0],
            },
            1,
        ),
        (
            "sketch.spline",
            {
                "mode": "interpolation",
                "points": [[0, 0], [3, 2], [7, -1], [10, 0]],
                "continuity": "C2",
            },
            1,
        ),
    ],
)
def test_direct_primitive_execution_has_solver_and_profile_evidence(
    tmp_path,
    tool_id,
    arguments,
    expected_entities,
):
    result = _execute(tmp_path, tool_id, arguments)
    assert result["status"] == "success", result
    assert result["error"] is None
    assert result["measurements"]["entity_count"] == expected_entities
    assert result["evidence"]["solver_status"] in {
        "under_constrained",
        "fully_constrained",
    }
    assert result["evidence"]["independent_validation"]["passed"] is True
    assert result["evidence"]["profile_state"]["state"] in {"open", "closed"}
    assert result["evidence"]["entity_mapping"]["source_to_outputs"]
    assert result["provenance"]["tool_id"] == tool_id


def test_direct_offset_execution_replaces_stable_ids_with_explicit_lineage(tmp_path):
    seed = _execute(
        tmp_path,
        "sketch.rectangle",
        {
            "mode": "corners",
            "corner_a": [-10, -5],
            "corner_b": [10, 5],
            "feature_id": "rectangle-seed",
        },
        call_id="call-offset-seed",
    )
    document = _document(seed)
    source_ids = [entity["id"] for entity in document["sketch"]["entities"]]
    result = _execute(
        tmp_path,
        "sketch.offset",
        {
            "document": document,
            "entity_ids": source_ids,
            "distance": 1,
            "side": "left",
            "feature_id": "offset-one",
        },
    )
    assert result["status"] == "success", result
    mapping = result["evidence"]["entity_mapping"]
    assert set(mapping["source_to_outputs"]) == set(source_ids)
    assert all(mapping["source_to_outputs"][source] for source in source_ids)
    new_ids = {
        entity["id"] for entity in result["artifacts"]["canonical_ir"]["sketch"]["entities"]
    }
    assert not new_ids.intersection(source_ids)


def test_direct_mirror_execution_uses_workplane_axis_and_stable_mapping(tmp_path):
    seed = _execute(
        tmp_path,
        "sketch.line",
        {"start": [1, 0], "end": [3, 2], "feature_id": "mirror-seed"},
        call_id="call-mirror-seed",
    )
    result = _execute(
        tmp_path,
        "sketch.mirror",
        {
            "document": _document(seed),
            "entity_ids": ["mirror-seed"],
            "axis_start": [0, -10],
            "axis_end": [0, 10],
            "feature_id": "mirror-op",
        },
    )
    assert result["status"] == "success", result
    entity = result["artifacts"]["canonical_ir"]["sketch"]["entities"][0]
    assert entity["start"] == {"x": -1.0, "y": 0.0}
    assert result["evidence"]["entity_mapping"]["source_to_outputs"] == {
        "mirror-seed": ["mirror-op.entity-1"]
    }


def test_direct_trim_execution_requires_unambiguous_intersections(tmp_path):
    target = _execute(
        tmp_path,
        "sketch.line",
        {"start": [-5, 0], "end": [5, 0], "feature_id": "trim-target"},
        call_id="call-trim-target",
    )
    left = _execute(
        tmp_path,
        "sketch.line",
        {
            "document": _document(target),
            "start": [-2, -2],
            "end": [-2, 2],
            "feature_id": "trim-left",
            "construction": True,
        },
        call_id="call-trim-left",
    )
    right = _execute(
        tmp_path,
        "sketch.line",
        {
            "document": _document(left),
            "start": [2, -2],
            "end": [2, 2],
            "feature_id": "trim-right",
            "construction": True,
        },
        call_id="call-trim-right",
    )
    result = _execute(
        tmp_path,
        "sketch.trim",
        {
            "document": _document(right),
            "entity_id": "trim-target",
            "cutter_entity_ids": ["trim-left", "trim-right"],
            "trim_point": [0, 0],
            "feature_id": "trim-op",
        },
    )
    assert result["status"] == "success", result
    outputs = result["evidence"]["entity_mapping"]["source_to_outputs"]["trim-target"]
    assert outputs == ["trim-op.segment-1", "trim-op.segment-2"]


def test_direct_extend_execution_stops_at_nearest_semantic_target(tmp_path):
    target = _execute(
        tmp_path,
        "sketch.line",
        {"start": [0, 0], "end": [1, 0], "feature_id": "extend-target"},
        call_id="call-extend-target",
    )
    cutter = _execute(
        tmp_path,
        "sketch.line",
        {
            "document": _document(target),
            "start": [3, -2],
            "end": [3, 2],
            "feature_id": "extend-cutter",
            "construction": True,
        },
        call_id="call-extend-cutter",
    )
    result = _execute(
        tmp_path,
        "sketch.extend",
        {
            "document": _document(cutter),
            "entity_id": "extend-target",
            "target_entity_ids": ["extend-cutter"],
            "endpoint": "end",
            "feature_id": "extend-op",
        },
    )
    assert result["status"] == "success", result
    entities = result["artifacts"]["canonical_ir"]["sketch"]["entities"]
    extended = next(entity for entity in entities if entity["id"] == "extend-op.extended")
    assert extended["end"] == {"x": 3.0, "y": 0.0}


def test_direct_dimension_execution_preserves_original_unit_provenance(tmp_path):
    seed = _execute(
        tmp_path,
        "sketch.line",
        {"start": [0, 0], "end": [25.4, 0], "feature_id": "dimension-line"},
        call_id="call-dimension-seed",
    )
    result = _execute(
        tmp_path,
        "sketch.dimension",
        {
            "document": _document(seed),
            "dimension_type": "length",
            "entity_ids": ["dimension-line"],
            "value": 1,
            "unit": "in",
            "feature_id": "dimension-one-inch",
        },
    )
    assert result["status"] == "success", result
    dimension = result["artifacts"]["canonical_ir"]["sketch"]["dimensions"][0]
    assert dimension["value"]["value"] == 25.4
    assert dimension["value"]["unit"] == "mm"
    assert dimension["value"]["original_value"] == 1.0
    assert dimension["value"]["original_unit"] == "in"


def test_direct_constraint_execution_reports_degrees_of_freedom(tmp_path):
    seed = _execute(
        tmp_path,
        "sketch.line",
        {"start": [0, 0], "end": [10, 0], "feature_id": "constraint-line"},
        call_id="call-constraint-seed",
    )
    result = _execute(
        tmp_path,
        "sketch.constraint",
        {
            "document": _document(seed),
            "constraint_type": "horizontal",
            "entity_ids": ["constraint-line"],
            "feature_id": "constraint-horizontal",
        },
    )
    assert result["status"] == "success", result
    assert result["evidence"]["solver_status"] == "under_constrained"
    assert result["measurements"]["degrees_of_freedom"] == 3


def test_failed_over_constrained_recompute_does_not_mutate_prior_document(tmp_path):
    seed = _execute(
        tmp_path,
        "sketch.line",
        {"start": [0, 0], "end": [10, 0], "feature_id": "rollback-line"},
        call_id="call-rollback-seed",
    )
    first = _execute(
        tmp_path,
        "sketch.dimension",
        {
            "document": _document(seed),
            "dimension_type": "length",
            "entity_ids": ["rollback-line"],
            "value": 10,
            "unit": "mm",
            "feature_id": "dimension-ten",
        },
        call_id="call-dimension-ten",
    )
    prior = _document(first)
    prior_copy = copy.deepcopy(prior)
    failed = _execute(
        tmp_path,
        "sketch.dimension",
        {
            "document": prior,
            "dimension_type": "length",
            "entity_ids": ["rollback-line"],
            "value": 12,
            "unit": "mm",
            "feature_id": "dimension-twelve",
        },
        call_id="call-dimension-twelve",
    )
    assert failed["status"] == "failure"
    assert failed["evidence"]["solver_status"] == "over_constrained"
    assert failed["evidence"]["conflicting_constraint_ids"]
    assert prior == prior_copy


def test_sketch_success_requires_a_valid_parametric_document_v2(tmp_path):
    seed = _execute(
        tmp_path,
        "sketch.line",
        {"start": [0, 0], "end": [10, 0], "feature_id": "validated-line"},
        call_id="call-validated-seed",
    )
    invalid = copy.deepcopy(_document(seed))
    invalid["name"] = ""

    result = _execute(
        tmp_path,
        "sketch.line",
        {
            "document": invalid,
            "start": [0, 1],
            "end": [10, 1],
            "feature_id": "second-validated-line",
        },
        call_id="call-invalid-v2-document",
    )

    assert result["status"] == "failure"
    assert result["error"] is not None

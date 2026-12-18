import json

import pytest
from pydantic import ValidationError

from cad_ir import (
    Body,
    Constraint,
    CoordinateFrame,
    Dimension,
    DocumentEdit,
    DocumentEngine,
    FeatureNode,
    OutputRecord,
    ParametricDocument,
    PointReference,
    SelectorDisambiguation,
    SemanticSelector,
    Sketch,
    UnitValue,
    create_line,
    migrate_parametric_document,
    parametric_document_from_json,
)


def frame(frame_id="frame-world", **updates):
    return CoordinateFrame(id=frame_id, **updates)


def document(*features, sketches=(), frames=None, bodies=(), selectors=(), outputs=()):
    return ParametricDocument(
        id="document-test",
        name="Parametric test",
        frames=tuple(frames or (frame(),)),
        bodies=tuple(bodies),
        sketches=tuple(sketches),
        features=tuple(features),
        selectors=tuple(selectors),
        outputs=tuple(outputs),
    )


def test_unit_values_convert_to_canonical_units_and_keep_provenance():
    inch = UnitValue.length(2, "in")
    radians = UnitValue.angle(3.141592653589793, "rad")

    assert inch.value == pytest.approx(50.8)
    assert inch.unit == "mm"
    assert (inch.original_value, inch.original_unit) == (2.0, "in")
    assert radians.value == pytest.approx(180)
    assert radians.unit == "deg"
    assert UnitValue.length(2500, "um").value == pytest.approx(2.5)
    with pytest.raises(ValueError, match="unsupported length unit"):
        UnitValue.length(1, "parsec")


def test_unit_value_rejects_false_provenance():
    with pytest.raises(ValidationError, match="does not match original-unit provenance"):
        UnitValue(
            dimension="length",
            value=10,
            unit="mm",
            original_value=1,
            original_unit="in",
            conversion_factor=25.4,
        )


def test_coordinate_frames_require_right_handed_orthonormal_axes():
    child = frame("frame-child", parent_id="frame-world", origin_mm=(1, 2, 3))
    doc = document(frames=(frame(), child))
    assert doc.frames[0].id == "frame-child"
    with pytest.raises(ValidationError, match="unit length"):
        frame(x_axis=(2, 0, 0))
    with pytest.raises(ValidationError, match="right-handed"):
        frame(z_axis=(0, 0, -1))


def test_frame_references_and_cycles_are_rejected():
    with pytest.raises(ValidationError, match="missing parent"):
        document(frames=(frame("frame-child", parent_id="frame-missing"),))
    with pytest.raises(ValidationError, match="contains a cycle"):
        document(
            frames=(
                frame("frame-a", parent_id="frame-b"),
                frame("frame-b", parent_id="frame-a"),
            )
        )


def test_dependency_dag_is_validated_and_topologically_sorted_by_stable_id():
    first = FeatureNode(id="feature-a", kind="sketch.line")
    second = FeatureNode(id="feature-b", kind="solid.extrude", dependencies=(first.id,))
    independent = FeatureNode(id="feature-c", kind="sketch.circle")
    doc = document(second, independent, first)

    assert doc.dependency_order() == ("feature-a", "feature-b", "feature-c")
    assert [feature.id for feature in doc.features] == list(doc.dependency_order())
    with pytest.raises(ValidationError, match="missing dependencies"):
        document(FeatureNode(id="feature-a", kind="x", dependencies=("feature-missing",)))
    with pytest.raises(ValidationError, match="contains a cycle"):
        document(
            FeatureNode(id="feature-a", kind="x", dependencies=("feature-b",)),
            FeatureNode(id="feature-b", kind="x", dependencies=("feature-a",)),
        )


def test_stable_ids_are_global_and_bounded():
    with pytest.raises(ValidationError, match="must match"):
        FeatureNode(id="bad id", kind="x")
    duplicate = create_line("feature-a", (0, 0), (1, 0))
    sketch = Sketch(id="sketch-a", frame_id="frame-world", entities=(duplicate,))
    with pytest.raises(ValidationError, match="shared by"):
        document(FeatureNode(id="feature-a", kind="x"), sketches=(sketch,))


def test_body_sketch_feature_and_output_references_are_checked():
    body = Body(id="body-main", name="Main", frame_id="frame-world")
    sketch = Sketch(id="sketch-main", frame_id="frame-world", body_id=body.id)
    feature = FeatureNode(
        id="feature-main", kind="extrude", body_id=body.id, sketch_id=sketch.id
    )
    output = OutputRecord(
        id="output-main", feature_id=feature.id, kind="solid", artifact_type="brep"
    )
    assert document(
        feature, sketches=(sketch,), bodies=(body,), outputs=(output,)
    ).outputs[0].id == "output-main"
    with pytest.raises(ValidationError, match="missing body"):
        document(FeatureNode(id="feature-main", kind="x", body_id="body-missing"))


def test_semantic_selector_contains_no_transient_topology_authority():
    feature = FeatureNode(id="feature-main", kind="fillet")
    selector = SemanticSelector(
        id="selector-edge",
        owner_feature_id=feature.id,
        topology_type="edge",
        geometry_class="circle",
        frame_id="frame-world",
        direction=(0, 0, 1),
        adjacency=("feature-main",),
        dimensions={"radius_mm": 2.0},
        disambiguation=SelectorDisambiguation(
            frame_id="frame-world", direction=(1, 0, 0), order_by="max_projection"
        ),
    )
    parsed = document(feature, selectors=(selector,)).to_dict()["selectors"][0]

    assert selector.owning_feature_id == "feature-main"
    assert "edge_index" not in parsed
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        SemanticSelector.model_validate({**parsed, "edge_index": 7})


def test_serialization_is_deterministic_for_equivalent_input_order():
    first = FeatureNode(id="feature-a", kind="line", parameters={"z": 2, "a": 1})
    second = FeatureNode(id="feature-b", kind="circle")
    frame_a = frame("frame-a")
    frame_b = frame("frame-b", parent_id="frame-a")
    left = document(first, second, frames=(frame_b, frame_a))
    right = document(second, first, frames=(frame_a, frame_b))

    assert left.canonical_json() == right.canonical_json()
    assert left.graph_hash() == right.graph_hash()
    assert left.to_dict() == json.loads(left.canonical_json())


def test_schema_v1_migrates_deterministically_and_v2_round_trips():
    legacy = {
        "schema_version": 1,
        "document_id": "document-test",
        "name": "Legacy",
        "units": {"length": "in", "angle": "deg"},
        "workplanes": [{"id": "frame-world"}],
        "features": [
            {
                "feature_id": "feature-b",
                "type": "extrude",
                "mode": "add",
                "depends_on": ["feature-a"],
                "parameters": {"distance_mm": 25.4},
            },
            {"feature_id": "feature-a", "tool_id": "rectangle"},
        ],
    }
    migrated = migrate_parametric_document(legacy)
    doc = parametric_document_from_json(legacy)

    assert migrated["schema_version"] == 2
    assert doc.dependency_order() == ("feature-a", "feature-b")
    assert doc.metadata["original_default_units"] == legacy["units"]
    assert parametric_document_from_json(doc.canonical_json()) == doc
    with pytest.raises(ValueError, match="unsupported parametric"):
        migrate_parametric_document({"schema_version": 99})


def test_json_loader_rejects_duplicate_keys_and_non_finite_numbers():
    with pytest.raises(ValueError, match="duplicate JSON object key"):
        parametric_document_from_json('{"id":"document-a","id":"document-b"}')
    with pytest.raises(ValueError, match="non-finite JSON number"):
        parametric_document_from_json('{"schema_version":2,"value":NaN}')


def test_parameter_edit_and_leaf_suppression_are_copy_on_write():
    original = document(
        FeatureNode(id="feature-a", kind="line", parameters={"length_mm": 10}),
        FeatureNode(id="feature-b", kind="fillet", dependencies=("feature-a",)),
    )
    edited = original.with_parameter_edit("feature-a", "length_mm", 20)
    suppressed = edited.with_feature_suppression("feature-b")

    assert original.feature("feature-a").parameters["length_mm"] == 10
    assert edited.feature("feature-a").parameters["length_mm"] == 20
    assert suppressed.feature("feature-b").suppressed is True


def test_failed_recompute_isolates_branches_and_preserves_prior_generation():
    doc = document(
        FeatureNode(id="feature-root", kind="root", parameters={"explode": False}),
        FeatureNode(
            id="feature-dependent", kind="dependent", dependencies=("feature-root",)
        ),
        FeatureNode(id="feature-independent", kind="independent"),
    )

    def evaluator(feature, dependencies):
        if feature.parameters.get("explode"):
            raise RuntimeError("bounded boom")
        return {"id": feature.id, "dependency_count": len(dependencies)}

    engine = DocumentEngine(doc, evaluator=evaluator)
    prior_generation = engine.active_generation_id
    result = engine.recompute(
        edits=(
            DocumentEdit(
                kind="set_parameter",
                target_id="feature-root",
                parameter="explode",
                value=True,
            ),
        )
    )
    statuses = {item.feature_id: item.status for item in result.attempt.feature_results}

    assert result.promoted is False
    assert result.active_generation_id == prior_generation
    assert engine.current_document.feature("feature-root").parameters["explode"] is False
    assert statuses == {
        "feature-independent": "success",
        "feature-root": "failed",
        "feature-dependent": "blocked",
    }
    assert result.attempt.diagnostics[0].message.endswith("bounded boom")


def test_successful_recompute_can_rollback_by_selecting_an_immutable_snapshot():
    engine = DocumentEngine(
        document(FeatureNode(id="feature-a", kind="line", parameters={"length_mm": 10}))
    )
    first_generation = engine.active_generation_id
    result = engine.recompute(
        edits=(
            DocumentEdit(
                kind="set_parameter",
                target_id="feature-a",
                parameter="length_mm",
                value=15,
            ),
        )
    )
    assert result.promoted is True
    assert engine.current_document.feature("feature-a").parameters["length_mm"] == 15

    restored = engine.rollback(first_generation)
    assert restored.status == "success"
    assert engine.current_document.feature("feature-a").parameters["length_mm"] == 10
    with pytest.raises(ValueError, match="failed generation"):
        failed = engine.recompute(
            edits=(DocumentEdit(kind="suppress_feature", target_id="feature-missing"),)
        )
        engine.rollback(failed.attempt.generation_id)


def test_snapshot_document_access_returns_a_fresh_copy():
    engine = DocumentEngine(
        document(FeatureNode(id="feature-a", kind="line", parameters={"nested": {"x": 1}}))
    )
    exposed = engine.current_document
    exposed.feature("feature-a").parameters["nested"]["x"] = 99

    assert engine.current_document.feature("feature-a").parameters["nested"]["x"] == 1


def test_unsolved_driving_sketch_is_not_silently_promoted():
    line = create_line("line-a", (0, 0), (10, 0))
    baseline = Sketch(id="sketch-main", frame_id="frame-world", entities=(line,))
    feature = FeatureNode(id="feature-main", kind="extrude", sketch_id=baseline.id)
    engine = DocumentEngine(document(feature, sketches=(baseline,)))
    unsolved = Sketch(
        id=baseline.id,
        frame_id=baseline.frame_id,
        entities=(line,),
        dimensions=(
            Dimension(
                id="dimension-length",
                kind="length",
                value=UnitValue.length(20),
                entity_ids=(line.id,),
            ),
        ),
        constraints=(
            Constraint(
                id="constraint-horizontal", kind="horizontal", entity_ids=(line.id,)
            ),
        ),
    )

    result = engine.recompute(
        edits=(
            DocumentEdit(
                kind="replace_sketch", target_id=unsolved.id, value=unsolved
            ),
        )
    )

    assert result.promoted is False
    assert result.attempt.feature_results[0].error.code == "sketch_not_fully_constrained"
    assert engine.current_document.sketch("sketch-main").dimensions == ()


def test_point_reference_schema_is_stable_for_dimensions():
    reference = PointReference(entity_id="line-a", point="start")
    assert reference.model_dump(mode="json") == {"entity_id": "line-a", "point": "start"}

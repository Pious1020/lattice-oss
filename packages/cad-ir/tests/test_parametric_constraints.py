import pytest
from pydantic import ValidationError

from cad_ir import (
    Constraint,
    Dimension,
    PointReference,
    Sketch,
    UnitValue,
    circle_by_radius,
    create_line,
    solve_sketch,
    validate_solved_sketch,
)


def solve(entities, *, dimensions=(), constraints=(), tolerance=1e-7):
    return solve_sketch(
        Sketch(
            id="sketch-test",
            frame_id="frame-world",
            entities=tuple(entities),
            dimensions=tuple(dimensions),
            constraints=tuple(constraints),
        ),
        tolerance=tolerance,
    )


@pytest.mark.parametrize(
    ("dimension", "entities"),
    [
        (
            Dimension(
                id="dimension-length",
                kind="length",
                value=UnitValue.length(5),
                entity_ids=("line-a",),
            ),
            (create_line("line-a", (0, 0), (3, 4)),),
        ),
        (
            Dimension(
                id="dimension-horizontal",
                kind="horizontal_distance",
                value=UnitValue.length(3),
                references=(
                    PointReference(entity_id="line-a", point="start"),
                    PointReference(entity_id="line-a", point="end"),
                ),
            ),
            (create_line("line-a", (0, 0), (3, 4)),),
        ),
        (
            Dimension(
                id="dimension-vertical",
                kind="vertical_distance",
                value=UnitValue.length(4),
                references=(
                    PointReference(entity_id="line-a", point="start"),
                    PointReference(entity_id="line-a", point="end"),
                ),
            ),
            (create_line("line-a", (0, 0), (3, 4)),),
        ),
        (
            Dimension(
                id="dimension-point-distance",
                kind="point_distance",
                value=UnitValue.length(5),
                references=(
                    PointReference(entity_id="line-a", point="start"),
                    PointReference(entity_id="line-a", point="end"),
                ),
            ),
            (create_line("line-a", (0, 0), (3, 4)),),
        ),
        (
            Dimension(
                id="dimension-angle",
                kind="angle",
                value=UnitValue.angle(90),
                entity_ids=("line-a", "line-b"),
            ),
            (
                create_line("line-a", (0, 0), (4, 0)),
                create_line("line-b", (0, 0), (0, 3)),
            ),
        ),
        (
            Dimension(
                id="dimension-radius",
                kind="radius",
                value=UnitValue.length(2),
                entity_ids=("circle-a",),
            ),
            (circle_by_radius("circle-a", (0, 0), 2),),
        ),
        (
            Dimension(
                id="dimension-diameter",
                kind="diameter",
                value=UnitValue.length(4),
                entity_ids=("circle-a",),
            ),
            (circle_by_radius("circle-a", (0, 0), 2),),
        ),
    ],
)
def test_every_required_dimension_kind_has_deterministic_residuals(dimension, entities):
    result = solve(entities, dimensions=(dimension,))

    assert result.status == "under_constrained"
    assert result.accepted is False
    assert result.degrees_of_freedom > 0
    assert result.max_residual <= result.tolerance
    assert result.independently_validated is True


@pytest.mark.parametrize(
    ("constraint", "entities"),
    [
        (
            Constraint(id="constraint-horizontal", kind="horizontal", entity_ids=("line-a",)),
            (create_line("line-a", (0, 0), (4, 0)),),
        ),
        (
            Constraint(id="constraint-vertical", kind="vertical", entity_ids=("line-a",)),
            (create_line("line-a", (0, 0), (0, 4)),),
        ),
        (
            Constraint(
                id="constraint-coincident",
                kind="coincident",
                references=(
                    PointReference(entity_id="line-a", point="end"),
                    PointReference(entity_id="line-b", point="start"),
                ),
            ),
            (
                create_line("line-a", (0, 0), (2, 0)),
                create_line("line-b", (2, 0), (3, 1)),
            ),
        ),
        (
            Constraint(
                id="constraint-tangent",
                kind="tangent",
                entity_ids=("line-a", "circle-a"),
            ),
            (
                create_line("line-a", (-5, 2), (5, 2), construction=True),
                circle_by_radius("circle-a", (0, 0), 2),
            ),
        ),
        (
            Constraint(
                id="constraint-equal", kind="equal", entity_ids=("line-a", "line-b")
            ),
            (
                create_line("line-a", (0, 0), (3, 0)),
                create_line("line-b", (0, 2), (0, 5)),
            ),
        ),
        (
            Constraint(
                id="constraint-parallel",
                kind="parallel",
                entity_ids=("line-a", "line-b"),
            ),
            (
                create_line("line-a", (0, 0), (3, 0)),
                create_line("line-b", (0, 2), (3, 2)),
            ),
        ),
        (
            Constraint(
                id="constraint-perpendicular",
                kind="perpendicular",
                entity_ids=("line-a", "line-b"),
            ),
            (
                create_line("line-a", (0, 0), (3, 0)),
                create_line("line-b", (0, 0), (0, 3)),
            ),
        ),
        (
            Constraint(
                id="constraint-concentric",
                kind="concentric",
                entity_ids=("circle-a", "circle-b"),
            ),
            (
                circle_by_radius("circle-a", (0, 0), 2),
                circle_by_radius("circle-b", (0, 0), 4),
            ),
        ),
    ],
)
def test_every_non_fixed_constraint_kind_is_solved_but_not_silently_accepted(
    constraint, entities
):
    result = solve(entities, constraints=(constraint,))

    assert result.status == "under_constrained"
    assert result.accepted is False
    assert result.degrees_of_freedom > 0
    assert result.independently_validated is True
    assert result.max_residual <= result.tolerance


def test_fixed_constraint_produces_fully_constrained_accepted_sketch():
    line = create_line("line-a", (0, 0), (3, 4))
    fixed = Constraint(id="constraint-fixed", kind="fixed", entity_ids=(line.id,))
    result = solve((line,), constraints=(fixed,))

    assert result.status == "fully_constrained"
    assert result.accepted is True
    assert result.degrees_of_freedom == 0
    assert result.independently_validated is True
    assert result.sketch.solver_status == "fully_constrained"


def test_under_constrained_status_reports_exact_degrees_of_freedom():
    line = create_line("line-a", (0, 0), (3, 4))
    unconstrained = solve((line,))
    horizontal = solve(
        (line,),
        constraints=(
            Constraint(id="constraint-horizontal", kind="horizontal", entity_ids=(line.id,)),
        ),
    )

    assert unconstrained.status == "under_constrained"
    assert unconstrained.degrees_of_freedom == 4
    assert horizontal.status == "under_constrained"
    assert horizontal.degrees_of_freedom == 3


def test_driving_dimension_updates_coordinates_but_remains_explicitly_under_constrained():
    line = create_line("line-a", (0, 0), (3, 4))
    dimension = Dimension(
        id="dimension-length",
        kind="length",
        value=UnitValue.length(10),
        entity_ids=(line.id,),
    )
    result = solve((line,), dimensions=(dimension,))
    solved_line = result.sketch.entity(line.id)

    assert solved_line.length == pytest.approx(10, abs=1e-6)
    assert result.status == "under_constrained"
    assert result.degrees_of_freedom == 3
    assert result.accepted is False


def test_conflicting_dimensions_report_over_constrained_and_minimal_conflict_set():
    line = create_line("line-a", (0, 0), (10, 0))
    dimensions = (
        Dimension(
            id="dimension-ten",
            kind="length",
            value=UnitValue.length(10),
            entity_ids=(line.id,),
        ),
        Dimension(
            id="dimension-twenty",
            kind="length",
            value=UnitValue.length(20),
            entity_ids=(line.id,),
        ),
    )
    result = solve((line,), dimensions=dimensions)

    assert result.status == "over_constrained"
    assert result.accepted is False
    assert result.minimal_conflicting_constraint_set == (
        "dimension-ten",
        "dimension-twenty",
    )
    assert any(item.code == "conflicting_constraints" for item in result.diagnostics)


def test_redundant_constraints_are_distinguished_from_conflicts():
    line = create_line("line-a", (0, 0), (10, 0))
    constraints = (
        Constraint(id="constraint-horizontal-a", kind="horizontal", entity_ids=(line.id,)),
        Constraint(id="constraint-horizontal-b", kind="horizontal", entity_ids=(line.id,)),
    )
    result = solve((line,), constraints=constraints)

    assert result.status == "over_constrained"
    assert result.conflicting_record_ids == ()
    assert result.redundant_record_ids == (
        "constraint-horizontal-a",
        "constraint-horizontal-b",
    )
    assert any(item.code == "redundant_constraints" for item in result.diagnostics)


def test_independent_validation_detects_tampered_solved_coordinates():
    line = create_line("line-a", (0, 0), (10, 0))
    dimension = Dimension(
        id="dimension-length",
        kind="length",
        value=UnitValue.length(10),
        entity_ids=(line.id,),
    )
    solved = solve((line,), dimensions=(dimension,)).sketch
    tampered_line = create_line("line-a", (0, 0), (12, 0))
    tampered = Sketch.model_validate(
        {**solved.model_dump(mode="python"), "entities": (tampered_line,)}
    )
    diagnostics = validate_solved_sketch(tampered)

    assert diagnostics[0].code == "constraint_residual"
    assert diagnostics[0].record_ids == (dimension.id,)


def test_validation_tolerance_is_deterministic_at_boundary():
    dimension = Dimension(
        id="dimension-length",
        kind="length",
        value=UnitValue.length(10),
        entity_ids=("line-a",),
        tolerance=1e-5,
    )
    within = Sketch(
        id="sketch-within",
        frame_id="frame-world",
        entities=(create_line("line-a", (0, 0), (10.000005, 0)),),
        dimensions=(dimension,),
        solver_status="under_constrained",
        degrees_of_freedom=3,
        solver_tolerance=1e-7,
    )
    outside = Sketch.model_validate(
        {
            **within.model_dump(mode="python"),
            "id": "sketch-outside",
            "entities": (create_line("line-a", (0, 0), (10.00002, 0)),),
        }
    )

    assert validate_solved_sketch(within) == ()
    assert validate_solved_sketch(outside)[0].code == "constraint_residual"


def test_invalid_constraint_entity_types_return_invalid_status_not_an_exception():
    circle = circle_by_radius("circle-a", (0, 0), 2)
    invalid = Constraint(
        id="constraint-horizontal", kind="horizontal", entity_ids=(circle.id,)
    )
    result = solve((circle,), constraints=(invalid,))

    assert result.status == "invalid"
    assert result.accepted is False
    assert result.diagnostics[0].code == "invalid_constraint"


def test_dimension_and_constraint_record_shapes_are_strict():
    with pytest.raises(ValidationError, match="requires a length UnitValue"):
        Dimension(
            id="dimension-radius",
            kind="radius",
            value=UnitValue.angle(2),
            entity_ids=("circle-a",),
        )
    with pytest.raises(ValidationError, match="exactly two point references"):
        Constraint(id="constraint-coincident", kind="coincident")
    with pytest.raises(ValidationError, match="missing entities"):
        Sketch(
            id="sketch-test",
            frame_id="frame-world",
            entities=(create_line("line-a", (0, 0), (1, 0)),),
            constraints=(
                Constraint(
                    id="constraint-horizontal",
                    kind="horizontal",
                    entity_ids=("line-missing",),
                ),
            ),
        )


def test_empty_sketch_is_fully_constrained_with_zero_dof():
    result = solve(())
    assert result.status == "fully_constrained"
    assert result.accepted is True
    assert result.degrees_of_freedom == 0

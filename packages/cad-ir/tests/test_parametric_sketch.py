import math

import pytest
from pydantic import ValidationError

from cad_ir import (
    ArcEntity,
    CircleEntity,
    GeometryError,
    LineEntity,
    Point2D,
    Sketch,
    SplineEntity,
    arc_by_center_endpoints,
    arc_by_three_points,
    arc_tangent,
    circle_by_diameter,
    circle_by_radius,
    create_line,
    create_spline,
    entity_intersections,
    extend_entity,
    mirror_entities,
    offset_entities,
    rectangle_by_center,
    rectangle_by_corners,
    trim_entity,
    validate_sketch,
)


def sketch(*entities, sketch_id="sketch-main"):
    return Sketch(id=sketch_id, frame_id="frame-world", entities=entities)


def test_line_rejects_zero_length_and_non_finite_geometry():
    assert create_line("line-a", (0, 0), (3, 4)).length == pytest.approx(5)
    with pytest.raises(ValidationError, match="zero-length"):
        create_line("line-a", (1, 1), (1, 1))
    with pytest.raises(ValidationError, match="finite"):
        create_line("line-a", (0, 0), (math.inf, 1))


def test_rectangle_center_and_corner_modes_are_equivalent_closed_profiles():
    corners = rectangle_by_corners("rectangle-a", (-5, -2), (5, 2))
    center = rectangle_by_center("rectangle-a", (0, 0), 10, 4)

    assert corners.entities == center.entities
    assert [entity.id for entity in corners.entities] == [
        "rectangle-a.edge-1",
        "rectangle-a.edge-2",
        "rectangle-a.edge-3",
        "rectangle-a.edge-4",
    ]
    assert validate_sketch(sketch(*corners.entities)).state == "closed"
    assert corners.mapping.source_to_outputs["rectangle-a"] == tuple(
        entity.id for entity in corners.entities
    )
    with pytest.raises(GeometryError, match="width and height") as error:
        rectangle_by_center("rectangle-a", (0, 0), 0, 4)
    assert error.value.code == "zero_length_geometry"


def test_circle_radius_and_diameter_modes_preserve_canonical_mm():
    by_radius = circle_by_radius("circle-a", (1, 2), 0.5, unit="in")
    by_diameter = circle_by_diameter("circle-b", (1, 2), 25.4, unit="mm")

    assert by_radius.radius_mm == pytest.approx(12.7)
    assert by_diameter.radius_mm == pytest.approx(12.7)
    assert by_diameter.diameter_mm == pytest.approx(25.4)
    with pytest.raises((ValidationError, GeometryError), match="positive|greater"):
        circle_by_radius("circle-c", (0, 0), -1)


def test_three_point_arc_resolves_center_direction_and_through_point():
    arc = arc_by_three_points("arc-three", (1, 0), (0, 1), (-1, 0))

    assert arc.source_mode == "three_points"
    assert arc.center.as_tuple() == pytest.approx((0, 0))
    assert arc.radius_mm == pytest.approx(1)
    assert arc.clockwise is False
    assert arc.sweep_degrees == pytest.approx(180)
    assert arc.through_point == Point2D(x=0, y=1)
    with pytest.raises(GeometryError, match="collinear") as error:
        arc_by_three_points("arc-bad", (0, 0), (1, 0), (2, 0))
    assert error.value.code == "collinear_points"


def test_tangent_arc_honors_start_tangent_and_rejects_infinite_radius():
    arc = arc_tangent("arc-tangent", (0, 0), (1, 1), (1, 0))
    radius = (arc.start.x - arc.center.x, arc.start.y - arc.center.y)
    tangent = arc.start_tangent.as_tuple()

    assert arc.source_mode == "tangent"
    assert radius[0] * tangent[0] + radius[1] * tangent[1] == pytest.approx(0)
    assert arc.center.as_tuple() == pytest.approx((0, 1))
    assert arc.sweep_degrees == pytest.approx(90)
    with pytest.raises(GeometryError, match="no finite-radius") as error:
        arc_tangent("arc-bad", (0, 0), (2, 0), (1, 0))
    assert error.value.code == "invalid_tangent_arc"


def test_center_endpoint_arc_supports_minor_major_and_clockwise_modes():
    minor = arc_by_center_endpoints("arc-minor", (0, 0), (1, 0), (0, 1))
    major = arc_by_center_endpoints(
        "arc-major", (0, 0), (1, 0), (0, 1), major=True
    )
    clockwise = arc_by_center_endpoints(
        "arc-clockwise", (0, 0), (1, 0), (0, -1), clockwise=True
    )

    assert minor.sweep_degrees == pytest.approx(90)
    assert major.sweep_degrees == pytest.approx(270)
    assert major.clockwise is True
    assert clockwise.clockwise is True
    assert clockwise.sweep_degrees == pytest.approx(90)
    with pytest.raises(GeometryError, match="equal endpoint radii"):
        arc_by_center_endpoints("arc-bad", (0, 0), (1, 0), (0, 2))


def test_spline_supports_interpolation_control_points_degree_and_continuity():
    interpolation = create_spline(
        "spline-interpolation",
        interpolation_points=((0, 0), (1, 2), (3, 2)),
        degree=3,
        continuity="G2",
    )
    control = create_spline(
        "spline-control",
        control_points=((0, 0), (1, 2), (2, 2), (3, 0)),
        degree=3,
        continuity="C1",
    )

    assert interpolation.interpolation_points[1] == Point2D(x=1, y=2)
    assert interpolation.continuity == "G2"
    assert control.control_points[-1] == Point2D(x=3, y=0)
    assert control.degree == 3
    with pytest.raises(ValidationError, match="degree must be less"):
        create_spline(
            "spline-bad", control_points=((0, 0), (1, 1), (2, 0)), degree=3
        )


def test_spline_self_intersection_is_reported():
    bow = create_spline(
        "spline-bow",
        interpolation_points=((0, 0), (2, 2), (0, 2), (2, 0)),
        continuity="C0",
    )
    report = validate_sketch(sketch(bow))

    assert report.state == "invalid"
    assert any(diagnostic.code == "self_intersection" for diagnostic in report.diagnostics)


def test_profile_state_distinguishes_open_closed_multiple_and_mixed():
    open_report = validate_sketch(sketch(create_line("line-a", (0, 0), (1, 0))))
    rectangle = rectangle_by_corners("rectangle-a", (0, 0), (4, 2)).entities
    closed_report = validate_sketch(sketch(*rectangle))
    multiple_report = validate_sketch(
        sketch(*rectangle, circle_by_radius("circle-a", (10, 10), 1))
    )
    mixed_report = validate_sketch(
        sketch(*rectangle, create_line("line-open", (10, 0), (11, 0)))
    )

    assert open_report.state == "open"
    assert len(open_report.open_endpoints) == 2
    assert closed_report.state == "closed"
    assert multiple_report.state == "multiple_closed"
    assert multiple_report.closed_loop_count == 2
    assert mixed_report.state == "mixed"


def test_interior_entity_crossings_make_profile_invalid():
    report = validate_sketch(
        sketch(
            create_line("line-a", (0, 0), (2, 2)),
            create_line("line-b", (0, 2), (2, 0)),
        )
    )
    assert report.state == "invalid"
    assert report.diagnostics[0].entity_ids == ("line-a", "line-b")


def test_offset_miters_closed_line_loop_and_returns_stable_mapping():
    rectangle = rectangle_by_corners("rectangle-a", (0, 0), (10, 5)).entities
    original = sketch(*rectangle)
    result = offset_entities(
        original, [entity.id for entity in rectangle], 1.0, "offset-a"
    )
    output = Sketch(id="sketch-offset", frame_id="frame-world", entities=result.entities)

    assert validate_sketch(output).state == "closed"
    assert len(result.entities) == 4
    assert set(result.mapping.source_to_outputs) == {entity.id for entity in rectangle}
    assert all(
        len(outputs) == 1 for outputs in result.mapping.source_to_outputs.values()
    )
    bounds = [
        point.as_tuple()
        for entity in result.entities
        if isinstance(entity, LineEntity)
        for point in (entity.start, entity.end)
    ]
    assert min(point[0] for point in bounds) == pytest.approx(1)
    assert max(point[0] for point in bounds) == pytest.approx(9)
    assert min(point[1] for point in bounds) == pytest.approx(1)
    assert max(point[1] for point in bounds) == pytest.approx(4)


def test_offset_handles_circles_arcs_splines_and_radius_collapse():
    circle = circle_by_radius("circle-a", (0, 0), 2)
    arc = arc_by_center_endpoints("arc-a", (5, 0), (7, 0), (5, 2))
    spline = create_spline(
        "spline-a", interpolation_points=((10, 0), (11, 1), (12, 0))
    )
    original = sketch(circle, arc, spline)
    result = offset_entities(
        original, (circle.id, arc.id, spline.id), 0.5, "offset-mixed"
    )
    outputs = {entity.id: entity for entity in result.entities}

    offset_circle = outputs[result.mapping.source_to_outputs[circle.id][0]]
    offset_arc = outputs[result.mapping.source_to_outputs[arc.id][0]]
    offset_spline = outputs[result.mapping.source_to_outputs[spline.id][0]]
    assert isinstance(offset_circle, CircleEntity)
    assert offset_circle.radius_mm == pytest.approx(2.5)
    assert isinstance(offset_arc, ArcEntity)
    assert offset_arc.radius_mm == pytest.approx(1.5)
    assert isinstance(offset_spline, SplineEntity)
    assert offset_spline.interpolation_points != spline.interpolation_points
    with pytest.raises(GeometryError, match="collapses") as error:
        offset_entities(sketch(circle), (circle.id,), -2, "offset-collapse")
    assert error.value.code == "invalid_radius"


def test_mirror_transforms_every_entity_kind_and_reverses_arc_direction():
    line = create_line("line-a", (1, 0), (2, 1))
    circle = circle_by_radius("circle-a", (2, 3), 1)
    arc = arc_by_center_endpoints("arc-a", (4, 0), (5, 0), (4, 1))
    spline = create_spline(
        "spline-a", interpolation_points=((6, 0), (7, 1), (8, 0))
    )
    original = sketch(line, circle, arc, spline)
    result = mirror_entities(
        original,
        (line.id, circle.id, arc.id, spline.id),
        (0, -10),
        (0, 10),
        "mirror-a",
    )
    outputs = {entity.id: entity for entity in result.entities}

    mirrored_line = outputs[result.mapping.source_to_outputs[line.id][0]]
    mirrored_circle = outputs[result.mapping.source_to_outputs[circle.id][0]]
    mirrored_arc = outputs[result.mapping.source_to_outputs[arc.id][0]]
    assert mirrored_line.start.as_tuple() == pytest.approx((-1, 0))
    assert mirrored_circle.center.as_tuple() == pytest.approx((-2, 3))
    assert mirrored_arc.clockwise is not arc.clockwise
    assert set(result.mapping.output_to_sources) == {
        output for outputs in result.mapping.source_to_outputs.values() for output in outputs
    }


def test_trim_line_removes_picked_interval_and_maps_one_source_to_two_outputs():
    target = create_line("line-target", (0, 0), (10, 0))
    cutter_a = create_line("line-cutter-a", (3, -1), (3, 1), construction=True)
    cutter_b = create_line("line-cutter-b", (7, -1), (7, 1), construction=True)
    original = sketch(target, cutter_a, cutter_b)
    result = trim_entity(
        original,
        target.id,
        (cutter_a.id, cutter_b.id),
        (5, 0),
        "trim-a",
    )
    output_ids = result.mapping.source_to_outputs[target.id]
    outputs = [entity for entity in result.entities if entity.id in output_ids]

    assert output_ids == ("trim-a.segment-1", "trim-a.segment-2")
    assert [(line.start.x, line.end.x) for line in outputs] == [(0, 3), (7, 10)]
    assert target.id not in {entity.id for entity in result.entities}


def test_trim_detects_ambiguous_boundary_pick_and_coincident_curves():
    target = create_line("line-target", (0, 0), (10, 0))
    cutter = create_line("line-cutter", (3, -1), (3, 1))
    with pytest.raises(GeometryError, match="intersection boundary") as error:
        trim_entity(
            sketch(target, cutter), target.id, (cutter.id,), (3, 0), "trim-a"
        )
    assert error.value.code == "ambiguous_intersection"

    circle_a = circle_by_radius("circle-a", (0, 0), 2)
    circle_b = circle_by_radius("circle-b", (0, 0), 2)
    with pytest.raises(GeometryError, match="infinitely many") as coincident:
        entity_intersections(circle_a, circle_b)
    assert coincident.value.code == "ambiguous_intersection"


def test_trim_circle_returns_arcs_and_spline_trim_is_explicitly_rejected():
    circle = circle_by_radius("circle-target", (0, 0), 5)
    cutter = create_line("line-cutter", (-10, 0), (10, 0), construction=True)
    circle_result = trim_entity(
        sketch(circle, cutter), circle.id, (cutter.id,), (0, 5), "trim-circle"
    )
    circle_outputs = circle_result.mapping.source_to_outputs[circle.id]
    assert len(circle_outputs) == 1
    assert isinstance(
        next(entity for entity in circle_result.entities if entity.id in circle_outputs),
        ArcEntity,
    )

    spline = create_spline(
        "spline-target", interpolation_points=((0, 0), (1, 1), (2, 0))
    )
    with pytest.raises(GeometryError, match="exact curve kernel") as error:
        trim_entity(
            sketch(spline, cutter), spline.id, (cutter.id,), (1, 1), "trim-spline"
        )
    assert error.value.code == "unsupported_geometry"


def test_extend_line_and_arc_choose_nearest_forward_intersection():
    target = create_line("line-target", (0, 0), (5, 0))
    near = create_line("line-near", (8, -2), (8, 2), construction=True)
    far = create_line("line-far", (10, -2), (10, 2), construction=True)
    line_result = extend_entity(
        sketch(target, near, far),
        target.id,
        (far.id, near.id),
        "end",
        "extend-line",
    )
    extended_line = next(
        entity
        for entity in line_result.entities
        if entity.id == line_result.mapping.source_to_outputs[target.id][0]
    )
    assert extended_line.end.as_tuple() == pytest.approx((8, 0))

    arc = arc_by_center_endpoints("arc-target", (0, 0), (5, 0), (0, 5))
    arc_cutter = create_line("line-arc-cutter", (-10, -5), (10, -5), construction=True)
    arc_result = extend_entity(
        sketch(arc, arc_cutter),
        arc.id,
        (arc_cutter.id,),
        "end",
        "extend-arc",
    )
    extended_arc = next(
        entity
        for entity in arc_result.entities
        if entity.id == arc_result.mapping.source_to_outputs[arc.id][0]
    )
    assert extended_arc.sweep_degrees == pytest.approx(270)
    assert extended_arc.end.as_tuple() == pytest.approx((0, -5))


def test_extend_reports_no_intersection_and_unsupported_entity():
    target = create_line("line-target", (0, 0), (5, 0))
    parallel = create_line("line-parallel", (0, 2), (5, 2))
    with pytest.raises(GeometryError, match="no cutter intersects") as error:
        extend_entity(
            sketch(target, parallel),
            target.id,
            (parallel.id,),
            "end",
            "extend-a",
        )
    assert error.value.code == "no_intersection"

    circle = circle_by_radius("circle-a", (0, 0), 2)
    with pytest.raises(GeometryError, match="only line and arc") as unsupported:
        extend_entity(
            sketch(circle, target), circle.id, (target.id,), "end", "extend-circle"
        )
    assert unsupported.value.code == "unsupported_geometry"

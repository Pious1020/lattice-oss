from __future__ import annotations

import math

import pytest

from cad_generation import execute_feature_plan
from cad_ir import (
    ArcEntity,
    Body,
    CircleEntity,
    CoordinateFrame,
    FeatureNode,
    LineEntity,
    ParametricDocument,
    Point2D,
    Sketch,
    SplineEntity,
)


def _point(x: float, y: float) -> Point2D:
    return Point2D(x=x, y=y)


def _document(
    entities,
    *,
    document_id: str = "document-profile-compiler",
    sketch_id: str = "sketch-profile-compiler",
    feature_kind: str = "extrude",
    parameters=None,
    solver_tolerance: float = 1.0e-7,
) -> ParametricDocument:
    return ParametricDocument(
        id=document_id,
        name="Profile compiler fixture",
        frames=(CoordinateFrame(id="frame-xy"),),
        bodies=(Body(id="body-main", name="Main", frame_id="frame-xy"),),
        sketches=(
            Sketch(
                id=sketch_id,
                frame_id="frame-xy",
                body_id="body-main",
                entities=tuple(entities),
                solver_tolerance=solver_tolerance,
            ),
        ),
        features=(
            FeatureNode(
                id=f"feature-{feature_kind}",
                kind=feature_kind,
                operation="new",
                body_id="body-main",
                sketch_id=sketch_id,
                parameters=parameters or {"distance_mm": 6},
            ),
        ),
    )


def rounded_plate_document(*, right_hole_construction: bool = False) -> ParametricDocument:
    """Rounded 40x20 plate with shuffled/reversed curves and stable-ID holes."""

    entities = (
        LineEntity(id="curve-80", start=_point(-15, -10), end=_point(15, -10)),
        ArcEntity(
            id="curve-10",
            center=_point(15, -5),
            radius_mm=5,
            start=_point(15, -10),
            end=_point(20, -5),
            clockwise=False,
            sweep_degrees=90,
            source_mode="center_endpoints",
        ),
        # These two lines intentionally run opposite the outer loop traversal.
        LineEntity(id="curve-70", start=_point(20, 5), end=_point(20, -5)),
        ArcEntity(
            id="curve-20",
            center=_point(15, 5),
            radius_mm=5,
            start=_point(20, 5),
            end=_point(15, 10),
            clockwise=False,
            sweep_degrees=90,
            source_mode="center_endpoints",
        ),
        LineEntity(id="curve-60", start=_point(-15, 10), end=_point(15, 10)),
        ArcEntity(
            id="curve-30",
            center=_point(-15, 5),
            radius_mm=5,
            start=_point(-15, 10),
            end=_point(-20, 5),
            clockwise=False,
            sweep_degrees=90,
            source_mode="center_endpoints",
        ),
        LineEntity(id="curve-50", start=_point(-20, -5), end=_point(-20, 5)),
        ArcEntity(
            id="curve-40",
            center=_point(-15, -5),
            radius_mm=5,
            start=_point(-20, -5),
            end=_point(-15, -10),
            clockwise=False,
            sweep_degrees=90,
            source_mode="center_endpoints",
        ),
        CircleEntity(id="hole-left", center=_point(-8, 0), radius_mm=2),
        CircleEntity(
            id="hole-right",
            center=_point(8, 0),
            radius_mm=2,
            construction=right_hole_construction,
        ),
        LineEntity(
            id="construction-axis",
            start=_point(-25, 0),
            end=_point(25, 0),
            construction=True,
        ),
    )
    return _document(
        entities,
        document_id="document-rounded-plate",
        sketch_id="sketch-rounded-plate",
    )


def _execute(document: ParametricDocument):
    result = execute_feature_plan(document, export_artifacts=False)
    assert result.status == "success", [item.as_mapping() for item in result.diagnostics]
    return result


def test_unordered_mixed_curve_profile_compiles_holes_and_excludes_construction():
    result = _execute(rounded_plate_document())

    expected_area = 700 + 17 * math.pi
    assert result.measurements["bbox_mm"] == {
        "min": pytest.approx([-20, -10, 0]),
        "max": pytest.approx([20, 10, 6]),
    }
    assert result.measurements["volume_mm3"] == pytest.approx(expected_area * 6)
    assert result.measurements["face_count"] == 12
    assert result.measurements["solid_count"] == 1
    assert result.measurements["watertight"] is True

    evidence = result.evidence["profile_compilation"]
    assert evidence["status"] == "passed"
    assert evidence["toolchain"] == {"cadquery": "2.8.0", "ocp": "7.9.3.1"}
    assert evidence["records"] == [
        {
            "active_entity_ids": [
                "curve-10",
                "curve-20",
                "curve-30",
                "curve-40",
                "curve-50",
                "curve-60",
                "curve-70",
                "curve-80",
                "hole-left",
                "hole-right",
            ],
            "construction_entity_count": 1,
            "curve_counts": {"arc": 4, "circle": 2, "line": 4},
            "exact_kernel": True,
            "feature_id": "feature-extrude",
            "hole_count": 2,
            "loop_count": 3,
            "outer_region_count": 1,
            "profile_area_mm2": pytest.approx(expected_area),
            "profile_id": "sketch-rounded-plate",
            "schema_version": 1,
            "spline_modes": {},
            "tolerance_mm": 1.0e-7,
        }
    ]


def test_profile_recompute_keeps_stable_ids_while_hole_topology_changes():
    two_holes = _execute(rounded_plate_document())
    one_hole = _execute(rounded_plate_document(right_hole_construction=True))

    first_ids = [
        entity["id"] for entity in two_holes.canonical_ir["sketches"][0]["entities"]
    ]
    second_ids = [
        entity["id"] for entity in one_hole.canonical_ir["sketches"][0]["entities"]
    ]
    assert first_ids == second_ids
    assert two_holes.measurements["face_count"] == 12
    assert one_hole.measurements["face_count"] == 11
    assert one_hole.measurements["volume_mm3"] - two_holes.measurements[
        "volume_mm3"
    ] == pytest.approx(math.pi * 2**2 * 6)
    assert two_holes.evidence["profile_compilation"]["records"][0]["hole_count"] == 2
    assert one_hole.evidence["profile_compilation"]["records"][0]["hole_count"] == 1
    assert one_hole.evidence["profile_compilation"]["records"][0][
        "construction_entity_count"
    ] == 2


def test_arc_profile_revolves_to_an_exact_measured_sphere():
    document = _document(
        (
            ArcEntity(
                id="curve-z-arc",
                center=_point(0, 0),
                radius_mm=5,
                start=_point(0, -5),
                end=_point(0, 5),
                clockwise=False,
                sweep_degrees=180,
                source_mode="three_points",
                through_point=_point(5, 0),
            ),
            LineEntity(
                id="curve-a-axis",
                start=_point(0, 5),
                end=_point(0, -5),
            ),
        ),
        document_id="document-revolved-sphere",
        sketch_id="sketch-semicircle",
        feature_kind="revolve",
        parameters={"angle_deg": 360, "axis": "Y"},
    )
    result = _execute(document)

    assert result.measurements["bbox_mm"] == {
        "min": pytest.approx([-5, -5, -5]),
        "max": pytest.approx([5, 5, 5]),
    }
    assert result.measurements["volume_mm3"] == pytest.approx(4 * math.pi * 5**3 / 3)
    assert result.measurements["face_count"] == 1
    record = result.evidence["profile_compilation"]["records"][0]
    assert record["curve_counts"] == {"arc": 1, "line": 1}
    assert record["profile_area_mm2"] == pytest.approx(math.pi * 5**2 / 2)


def test_extrude_uses_the_persisted_sketch_frame_without_an_explicit_override():
    document = ParametricDocument(
        id="document-transformed-frame",
        name="Transformed frame profile",
        frames=(
            CoordinateFrame(
                id="frame-side",
                origin_mm=(2, 3, 4),
                x_axis=(1, 0, 0),
                y_axis=(0, 0, 1),
                z_axis=(0, -1, 0),
            ),
        ),
        bodies=(Body(id="body-main", name="Main", frame_id="frame-side"),),
        sketches=(
            Sketch(
                id="sketch-side",
                frame_id="frame-side",
                body_id="body-main",
                entities=(
                    LineEntity(id="side-d", start=_point(-2, -1), end=_point(2, -1)),
                    LineEntity(id="side-a", start=_point(2, 1), end=_point(2, -1)),
                    LineEntity(id="side-c", start=_point(2, 1), end=_point(-2, 1)),
                    LineEntity(id="side-b", start=_point(-2, -1), end=_point(-2, 1)),
                ),
            ),
        ),
        features=(
            FeatureNode(
                id="feature-side-extrude",
                kind="extrude",
                operation="new",
                body_id="body-main",
                sketch_id="sketch-side",
                parameters={"distance_mm": 3},
            ),
        ),
    )
    result = _execute(document)

    assert result.measurements["bbox_mm"] == {
        "min": pytest.approx([0, 0, 3]),
        "max": pytest.approx([4, 3, 5]),
    }
    assert result.measurements["volume_mm3"] == pytest.approx(24)


def test_profile_compiler_composes_parented_coordinate_frames():
    document = ParametricDocument(
        id="document-parented-frame",
        name="Parented frame profile",
        frames=(
            CoordinateFrame(
                id="frame-parent",
                origin_mm=(100, 0, 0),
                x_axis=(0, 1, 0),
                y_axis=(-1, 0, 0),
                z_axis=(0, 0, 1),
            ),
            CoordinateFrame(
                id="frame-child",
                parent_id="frame-parent",
                origin_mm=(0, 10, 0),
            ),
        ),
        bodies=(Body(id="body-main", name="Main", frame_id="frame-child"),),
        sketches=(
            Sketch(
                id="sketch-child",
                frame_id="frame-child",
                body_id="body-main",
                entities=(
                    LineEntity(id="side-d", start=_point(-2, -1), end=_point(2, -1)),
                    LineEntity(id="side-a", start=_point(2, 1), end=_point(2, -1)),
                    LineEntity(id="side-c", start=_point(2, 1), end=_point(-2, 1)),
                    LineEntity(id="side-b", start=_point(-2, -1), end=_point(-2, 1)),
                ),
            ),
        ),
        features=(
            FeatureNode(
                id="feature-child-extrude",
                kind="extrude",
                operation="new",
                body_id="body-main",
                sketch_id="sketch-child",
                parameters={"distance_mm": 2},
            ),
        ),
    )
    result = _execute(document)

    assert result.measurements["bbox_mm"] == {
        "min": pytest.approx([89, -2, 0]),
        "max": pytest.approx([91, 2, 2]),
    }
    assert result.measurements["volume_mm3"] == pytest.approx(16)


def test_loft_reuses_mixed_curve_compiler_across_persisted_sketch_frames():
    def semicircle(sketch_id: str, frame_id: str) -> Sketch:
        return Sketch(
            id=sketch_id,
            frame_id=frame_id,
            body_id="body-main",
            entities=(
                ArcEntity(
                    id=f"{sketch_id}.arc",
                    center=_point(0, 0),
                    radius_mm=3,
                    start=_point(0, -3),
                    end=_point(0, 3),
                    clockwise=False,
                    sweep_degrees=180,
                    source_mode="three_points",
                    through_point=_point(3, 0),
                ),
                LineEntity(
                    id=f"{sketch_id}.axis",
                    start=_point(0, 3),
                    end=_point(0, -3),
                ),
            ),
        )

    document = ParametricDocument(
        id="document-mixed-curve-loft",
        name="Mixed curve loft",
        frames=(
            CoordinateFrame(id="frame-loft-bottom"),
            CoordinateFrame(id="frame-loft-top", origin_mm=(0, 0, 10)),
        ),
        bodies=(Body(id="body-main", name="Main", frame_id="frame-loft-bottom"),),
        sketches=(
            semicircle("sketch-loft-bottom", "frame-loft-bottom"),
            semicircle("sketch-loft-top", "frame-loft-top"),
        ),
        features=(
            FeatureNode(
                id="feature-loft",
                kind="loft",
                operation="new",
                body_id="body-main",
                parameters={
                    "profiles": [
                        {"sketch_id": "sketch-loft-bottom"},
                        {"sketch_id": "sketch-loft-top"},
                    ],
                    "result_type": "solid",
                },
            ),
        ),
    )
    result = _execute(document)

    assert result.measurements["bbox_mm"] == {
        "min": pytest.approx([0, -3, 0], abs=1.0e-6),
        "max": pytest.approx([3, 3, 10], abs=1.0e-6),
    }
    assert result.measurements["volume_mm3"] == pytest.approx(math.pi * 3**2 * 10 / 2)
    assert len(result.evidence["profile_compilation"]["records"]) == 2
    assert {
        record["profile_id"]
        for record in result.evidence["profile_compilation"]["records"]
    } == {"sketch-loft-bottom", "sketch-loft-top"}


def test_loft_with_profile_holes_fails_closed_instead_of_dropping_inner_wires():
    def annulus(sketch_id: str, frame_id: str) -> Sketch:
        return Sketch(
            id=sketch_id,
            frame_id=frame_id,
            body_id="body-main",
            entities=(
                CircleEntity(id=f"{sketch_id}.outer", center=_point(0, 0), radius_mm=5),
                CircleEntity(id=f"{sketch_id}.inner", center=_point(0, 0), radius_mm=2),
            ),
        )

    document = ParametricDocument(
        id="document-holed-loft",
        name="Holed loft rejection",
        frames=(
            CoordinateFrame(id="frame-bottom"),
            CoordinateFrame(id="frame-top", origin_mm=(0, 0, 8)),
        ),
        bodies=(Body(id="body-main", name="Main", frame_id="frame-bottom"),),
        sketches=(
            annulus("sketch-bottom", "frame-bottom"),
            annulus("sketch-top", "frame-top"),
        ),
        features=(
            FeatureNode(
                id="feature-loft",
                kind="loft",
                operation="new",
                body_id="body-main",
                parameters={
                    "profiles": [
                        {"sketch_id": "sketch-bottom"},
                        {"sketch_id": "sketch-top"},
                    ]
                },
            ),
        ),
    )
    result = execute_feature_plan(document, export_artifacts=False)

    assert result.status == "failed"
    assert result.diagnostics[0].code == "unsupported_profile_holes"
    assert result.evidence["profile_compilation"]["records"] == []


def test_failed_later_feature_rolls_back_its_profile_evidence():
    def rectangle(sketch_id: str, frame_id: str) -> Sketch:
        return Sketch(
            id=sketch_id,
            frame_id=frame_id,
            body_id="body-main",
            entities=(
                LineEntity(id=f"{sketch_id}.a", start=_point(-2, -2), end=_point(2, -2)),
                LineEntity(id=f"{sketch_id}.b", start=_point(2, -2), end=_point(2, 2)),
                LineEntity(id=f"{sketch_id}.c", start=_point(2, 2), end=_point(-2, 2)),
                LineEntity(id=f"{sketch_id}.d", start=_point(-2, 2), end=_point(-2, -2)),
            ),
        )

    document = ParametricDocument(
        id="document-profile-rollback",
        name="Profile evidence rollback",
        frames=(
            CoordinateFrame(id="frame-base"),
            CoordinateFrame(id="frame-disjoint", origin_mm=(100, 0, 0)),
        ),
        bodies=(Body(id="body-main", name="Main", frame_id="frame-base"),),
        sketches=(
            rectangle("sketch-base", "frame-base"),
            rectangle("sketch-disjoint", "frame-disjoint"),
        ),
        features=(
            FeatureNode(
                id="feature-base",
                kind="extrude",
                operation="new",
                body_id="body-main",
                sketch_id="sketch-base",
                parameters={"distance_mm": 4},
            ),
            FeatureNode(
                id="feature-empty-intersection",
                kind="extrude",
                operation="intersect",
                body_id="body-main",
                sketch_id="sketch-disjoint",
                parameters={"distance_mm": 4},
                dependencies=("feature-base",),
            ),
        ),
    )
    result = execute_feature_plan(document, export_artifacts=False)

    assert result.status == "failed"
    assert [record["profile_id"] for record in result.evidence["profile_compilation"]["records"]] == [
        "sketch-base"
    ]
    assert result.feature_results[0]["status"] == "success"
    assert result.feature_results[1]["status"] == "failed"


def test_control_and_interpolation_splines_compile_with_explicit_exact_semantics():
    bezier = _document(
        (
            SplineEntity(
                id="curve-z-bezier",
                control_points=(
                    _point(-10, 0),
                    _point(-5, 10),
                    _point(5, 10),
                    _point(10, 0),
                ),
                degree=3,
                continuity="C2",
            ),
            LineEntity(
                id="curve-a-base",
                start=_point(10, 0),
                end=_point(-10, 0),
            ),
        ),
        document_id="document-bezier-grip",
        sketch_id="sketch-bezier-grip",
        parameters={"distance_mm": 4},
    )
    bezier_result = _execute(bezier)
    assert bezier_result.measurements["bbox_mm"] == {
        "min": pytest.approx([-10, 0, 0], abs=1.0e-6),
        "max": pytest.approx([10, 7.5, 4], abs=1.0e-6),
    }
    assert bezier_result.measurements["volume_mm3"] == pytest.approx(105 * 4)
    assert bezier_result.evidence["profile_compilation"]["records"][0][
        "spline_modes"
    ] == {"control_bezier": 1}

    periodic = _document(
        (
            SplineEntity(
                id="curve-periodic",
                interpolation_points=(
                    _point(-8, 0),
                    _point(0, -4),
                    _point(8, 0),
                    _point(0, 4),
                ),
                degree=3,
                continuity="C2",
                closed=True,
            ),
        ),
        document_id="document-periodic-profile",
        sketch_id="sketch-periodic-profile",
        parameters={"distance_mm": 2},
    )
    periodic_result = _execute(periodic)
    assert periodic_result.measurements["solid_count"] == 1
    assert periodic_result.measurements["is_valid"] is True
    assert periodic_result.measurements["volume_mm3"] > 0
    assert periodic_result.evidence["profile_compilation"]["records"][0][
        "spline_modes"
    ] == {"interpolation": 1}


def test_endpoint_connection_uses_the_recorded_sketch_tolerance():
    near_gap = _document(
        (
            LineEntity(id="side-a", start=_point(0, 0), end=_point(10, 0)),
            LineEntity(id="side-b", start=_point(10, 0), end=_point(10, 10)),
            LineEntity(id="side-c", start=_point(10, 10), end=_point(0, 10)),
            LineEntity(id="side-d", start=_point(0, 10), end=_point(5.0e-6, 0)),
        ),
        document_id="document-near-gap",
        sketch_id="sketch-near-gap",
        solver_tolerance=1.0e-5,
    )
    result = _execute(near_gap)
    assert result.measurements["volume_mm3"] == pytest.approx(600, rel=1.0e-6)
    assert result.evidence["profile_compilation"]["records"][0][
        "tolerance_mm"
    ] == 1.0e-5

    far_gap = _document(
        (
            LineEntity(id="side-a", start=_point(0, 0), end=_point(10, 0)),
            LineEntity(id="side-b", start=_point(10, 0), end=_point(10, 10)),
            LineEntity(id="side-c", start=_point(10, 10), end=_point(0, 10)),
            LineEntity(id="side-d", start=_point(0, 10), end=_point(-2.0e-4, 0)),
        ),
        document_id="document-far-gap",
        sketch_id="sketch-far-gap",
        solver_tolerance=1.0e-5,
    )
    failed = execute_feature_plan(far_gap, export_artifacts=False)
    assert failed.status == "failed"
    assert failed.diagnostics[0].code == "open_profile"


@pytest.mark.parametrize(
    ("entities", "expected_code"),
    (
        pytest.param(
            (
                LineEntity(id="line-a", start=_point(0, 0), end=_point(2, 0)),
                LineEntity(id="line-b", start=_point(2, 0), end=_point(2, 2)),
            ),
            "open_profile",
            id="open-chain",
        ),
        pytest.param(
            (
                LineEntity(id="branch-a", start=_point(0, 0), end=_point(2, 0)),
                LineEntity(id="branch-b", start=_point(0, 0), end=_point(0, 2)),
                LineEntity(id="branch-c", start=_point(0, 0), end=_point(-2, 0)),
            ),
            "non_manifold_profile",
            id="branched-chain",
        ),
        pytest.param(
            (
                CircleEntity(id="circle-a", center=_point(-5, 0), radius_mm=2),
                CircleEntity(id="circle-b", center=_point(5, 0), radius_mm=2),
            ),
            "unsupported_disjoint_profile",
            id="disjoint-outers",
        ),
        pytest.param(
            (
                LineEntity(id="bow-a", start=_point(0, 0), end=_point(4, 4)),
                LineEntity(id="bow-b", start=_point(4, 4), end=_point(0, 4)),
                LineEntity(id="bow-c", start=_point(0, 4), end=_point(4, 0)),
                LineEntity(id="bow-d", start=_point(4, 0), end=_point(0, 0)),
            ),
            "self_intersection",
            id="self-intersection",
        ),
        pytest.param(
            (
                SplineEntity(
                    id="closed-control-spline",
                    control_points=(
                        _point(-2, 0),
                        _point(0, -2),
                        _point(2, 0),
                        _point(0, 2),
                    ),
                    degree=3,
                    continuity="C2",
                    closed=True,
                ),
            ),
            "unsupported_spline_definition",
            id="control-spline-without-knot-policy",
        ),
        pytest.param(
            (
                ArcEntity(
                    id="contradictory-tangent",
                    center=_point(0, 0),
                    radius_mm=5,
                    start=_point(5, 0),
                    end=_point(0, 5),
                    clockwise=False,
                    sweep_degrees=90,
                    source_mode="tangent",
                    start_tangent=_point(0, -1),
                ),
                LineEntity(
                    id="closing-line",
                    start=_point(0, 5),
                    end=_point(5, 0),
                ),
            ),
            "invalid_arc_intent",
            id="contradictory-tangent-intent",
        ),
        pytest.param(
            (
                ArcEntity(
                    id="missing-through-point",
                    center=_point(0, 0),
                    radius_mm=5,
                    start=_point(5, 0),
                    end=_point(0, 5),
                    clockwise=False,
                    sweep_degrees=90,
                    source_mode="three_points",
                ),
                LineEntity(
                    id="closing-line",
                    start=_point(0, 5),
                    end=_point(5, 0),
                ),
            ),
            "invalid_arc_intent",
            id="missing-three-point-intent",
        ),
        pytest.param(
            (
                CircleEntity(id="outer", center=_point(0, 0), radius_mm=6),
                CircleEntity(id="hole", center=_point(0, 0), radius_mm=4),
                CircleEntity(id="island", center=_point(0, 0), radius_mm=2),
            ),
            "unsupported_nested_profile",
            id="nested-island",
        ),
        pytest.param(
            (
                CircleEntity(id="outer", center=_point(0, 0), radius_mm=6),
                CircleEntity(id="touching", center=_point(4, 0), radius_mm=2),
            ),
            "self_intersection",
            id="touching-loops",
        ),
    ),
)
def test_invalid_or_ambiguous_profiles_fail_closed(entities, expected_code):
    result = execute_feature_plan(_document(entities), export_artifacts=False)

    assert result.status == "failed"
    assert result.diagnostics[0].code == expected_code
    assert result.evidence["profile_compilation"]["records"] == []


def test_legacy_single_circle_and_reversed_rectangle_profiles_remain_exact():
    circle = _execute(
        _document(
            (CircleEntity(id="circle-profile", center=_point(0, 0), radius_mm=3),),
            document_id="document-circle-regression",
            sketch_id="sketch-circle-regression",
            parameters={"distance_mm": 5},
        )
    )
    rectangle = _execute(
        _document(
            (
                LineEntity(id="side-d", start=_point(-2, -1), end=_point(2, -1)),
                LineEntity(id="side-a", start=_point(2, 1), end=_point(2, -1)),
                LineEntity(id="side-c", start=_point(2, 1), end=_point(-2, 1)),
                LineEntity(id="side-b", start=_point(-2, -1), end=_point(-2, 1)),
            ),
            document_id="document-rectangle-regression",
            sketch_id="sketch-rectangle-regression",
            parameters={"distance_mm": 5},
        )
    )

    assert circle.measurements["volume_mm3"] == pytest.approx(math.pi * 3**2 * 5)
    assert rectangle.measurements["volume_mm3"] == pytest.approx(4 * 2 * 5)
    assert circle.measurements["face_count"] == 3
    assert rectangle.measurements["face_count"] == 6

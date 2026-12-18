from __future__ import annotations

import math

import pytest

from advanced_cad.construction import (
    ConstructionError,
    construct_axis,
    construct_plane,
    construct_point,
)
from advanced_cad.inspection import (
    Body,
    Edge,
    Face,
    PlaneFrame,
    Transform,
    interference,
    measure,
    section_analysis,
)


def test_measure_point_edge_face_and_angle() -> None:
    edge = Edge("edge", (0, 0, 0), (10, 0, 0))
    face = Face("face", ((0, 0, 0), (10, 0, 0), (0, 10, 0)))

    assert measure("distance", (5, 3, 0), edge).value == pytest.approx(3.0)
    assert measure("distance", (2, 2, 4), face).value == pytest.approx(4.0)
    assert measure("angle", edge, {"direction": (0, 1, 0)}).value == pytest.approx(90.0)
    assert measure("length", edge).value == pytest.approx(10.0)


def test_measure_radius_area_volume_mass_and_bounds() -> None:
    body = Body.box("steel", (0, 0, 0), (10, 20, 30), density_kg_m3=7_850)
    circle = Edge(
        "circle",
        (5, 0, 0),
        (5, 0, 0),
        kind="circle",
        radius=5,
        center=(0, 0, 0),
    )

    assert measure("radius", circle).value == 5
    assert measure("diameter", circle).value == 10
    assert measure("volume", body).value == pytest.approx(6_000)
    assert measure("area", body).value == pytest.approx(2_200)
    center = measure("center_of_mass", body)
    assert center.status == "evaluated"
    assert center.value == pytest.approx((5, 10, 15))
    assert center.witness["mass_kg"] == pytest.approx(0.0471)
    assert measure("bounding_box", body).value["size"] == (10, 20, 30)


def test_center_of_mass_is_not_evaluated_without_density() -> None:
    result = measure("center_of_mass", Body.box("unknown", (0, 0, 0), (1, 1, 1)))

    assert result.status == "not_evaluated"
    assert result.value is None
    assert "density" in result.diagnostics[0]


def test_volume_does_not_trust_a_caller_supplied_closed_flag() -> None:
    open_triangle = Body(
        "open",
        vertices=((0, 0, 0), (1, 0, 0), (0, 1, 0)),
        triangles=((0, 1, 2),),
        closed=True,
        density_kg_m3=1_000,
    )

    volume = measure("volume", open_triangle)
    center = measure("center_of_mass", open_triangle)

    assert volume.status == "not_evaluated"
    assert volume.value is None
    assert "free edges" in volume.diagnostics[0]
    assert center.status == "not_evaluated"


def test_transformed_multisolid_interference_positive_and_negative() -> None:
    fixture = Body(
        "fixture",
        solids=(
            Body.box("left", (0, 0, 0), (10, 10, 10)),
            Body.box("right", (20, 0, 0), (30, 10, 10)),
        ),
        closed=True,
    )
    intruder = Body.box("intruder", (8, 2, 2), (12, 8, 8))
    clear = Body.box(
        "clear",
        (0, 0, 0),
        (4, 4, 4),
        transform=Transform(translation=(40, 0, 0)),
    )

    positive = interference((fixture, intruder))
    negative = interference((fixture, clear))

    assert positive.status == "penetration"
    assert positive.pairs[0].intersecting_volume_mm3 == pytest.approx(72.0)
    assert positive.pairs[0].clearance_mm == 0
    assert negative.status == "clear"
    assert negative.pairs[0].clearance_mm == pytest.approx(10.0)


def test_parent_transform_applies_to_every_multisolid_child() -> None:
    moved_fixture = Body(
        "moved-fixture",
        solids=(
            Body.box("left", (0, 0, 0), (10, 10, 10)),
            Body.box("right", (20, 0, 0), (30, 10, 10)),
        ),
        transform=Transform(translation=(5, 0, 0)),
        closed=True,
    )
    intruder = Body.box("intruder", (13, 2, 2), (17, 8, 8))

    result = interference((moved_fixture, intruder)).pairs[0]

    assert moved_fixture.bounding_box.minimum == (5, 0, 0)
    assert result.status == "penetration"
    assert result.intersecting_volume_mm3 == pytest.approx(72.0)


def test_axis_aligned_box_reports_contact_separately_from_penetration() -> None:
    first = Body.box("first", (0, 0, 0), (10, 10, 10))
    touching = Body.box("touching", (10, 2, 2), (12, 8, 8))
    penetrating = Body.box("penetrating", (9, 2, 2), (12, 8, 8))

    contact = interference(first, touching).pairs[0]
    overlap = interference(first, penetrating).pairs[0]

    assert contact.status == "contact"
    assert contact.intersecting_volume_mm3 == 0
    assert overlap.status == "penetration"
    assert overlap.intersecting_volume_mm3 == pytest.approx(36.0)


def test_sectioned_enclosure_produces_closed_loop_and_preview() -> None:
    enclosure = Body.box("enclosure", (-10, -5, -4), (10, 5, 4))
    section = section_analysis(enclosure, PlaneFrame((0, 0, 0), (0, 0, 1)))

    assert section.status == "evaluated"
    assert len(section.loops) == 1
    assert section.loops[0].area_mm2 == pytest.approx(200.0)
    assert section.cavity_visibility == "none_detected"
    assert section.artifact["mime_type"] == "image/svg+xml"
    assert "<svg" in section.artifact["content"]


def test_section_reports_nested_cavity_and_local_wall_distance() -> None:
    outer = Body.box("outer", (-10, -10, -5), (10, 10, 5))
    inner = Body.box("inner", (-5, -5, -5), (5, 5, 5))
    shell_evidence = Body("shell", solids=(outer, inner), closed=True)

    section = section_analysis(shell_evidence, PlaneFrame((0, 0, 0), (0, 0, 1)))

    assert len(section.loops) == 2
    assert section.cavity_visibility == "visible"
    assert min(section.local_wall_distances_mm) == pytest.approx(5.0)


def test_construct_plane_variants_are_reference_only_and_deterministic() -> None:
    base = construct_plane("explicit", origin=(0, 0, 0), normal=(0, 0, 1))
    offset = construct_plane("offset", plane=base, offset=5)
    axis = construct_axis("two_points", first=(0, 0, 0), second=(1, 0, 0))
    angled = construct_plane("angled", plane=base, axis=axis, angle_degrees=30)
    three_point = construct_plane(
        "three_point",
        first=(0, 0, 0),
        second=(1, 0, 0),
        third=(0, 1, 1),
    )
    midplane = construct_plane("midplane", first=base, second=offset)

    assert base.id == construct_plane("explicit", origin=(0, 0, 0), normal=(0, 0, 1)).id
    assert offset.origin == (0, 0, 5)
    assert angled.is_reference and math.isclose(angled.normal[1], -0.5, abs_tol=1e-9)
    assert three_point.is_reference
    assert midplane.origin == (0, 0, 2.5)


def test_construct_tangent_plane_and_surface_axes() -> None:
    cylinder = {
        "id": "cylinder",
        "kind": "cylinder",
        "origin": (0, 0, 0),
        "axis": (0, 0, 1),
        "radius": 5,
    }

    tangent = construct_plane("tangent", reference=cylinder, point=(5, 0, 3))
    axis = construct_axis("cylinder", reference=cylinder)

    assert tangent.normal == pytest.approx((1, 0, 0))
    assert axis.direction == (0, 0, 1)
    assert tangent.references == ("cylinder",)


def test_construct_axis_plane_intersection_and_points() -> None:
    xy = construct_plane("explicit", id="xy", origin=(0, 0, 0), normal=(0, 0, 1))
    yz = construct_plane("explicit", id="yz", origin=(2, 0, 0), normal=(1, 0, 0))
    intersection_axis = construct_axis("intersection", first=xy, second=yz)
    crossing_axis = construct_axis(
        "explicit",
        origin=(2, 3, -4),
        direction=(0, 0, 1),
    )

    intersection = construct_point("intersection", first=xy, second=crossing_axis)
    projected = construct_point("projection", point=(4, 5, 6), target=xy)
    center = construct_point("center", reference=Body.box("box", (0, 0, 0), (2, 4, 6)))

    assert intersection_axis.origin == pytest.approx((2, 0, 0))
    assert abs(intersection_axis.direction[1]) == pytest.approx(1.0)
    assert intersection.position == pytest.approx((2, 3, 0))
    assert projected.position == pytest.approx((4, 5, 0))
    assert center.position == pytest.approx((1, 2, 3))


def test_invalid_construction_geometry_fails_closed() -> None:
    first = construct_plane("explicit", origin=(0, 0, 0), normal=(0, 0, 1))
    second = construct_plane("explicit", origin=(0, 0, 1), normal=(0, 0, 1))

    with pytest.raises(ConstructionError, match="parallel planes"):
        construct_axis("intersection", first=first, second=second)
    with pytest.raises(ConstructionError, match="three-point"):
        construct_plane(
            "three_point",
            first=(0, 0, 0),
            second=(1, 0, 0),
            third=(2, 0, 0),
        )

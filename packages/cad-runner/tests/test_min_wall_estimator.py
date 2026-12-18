from __future__ import annotations

from collections.abc import Callable

import cadquery as cq
import pytest

from cad_runner.driver import _estimate_min_wall


def _production_compound(workplane: cq.Workplane) -> cq.Compound:
    solids = workplane.val().Solids()
    assert len(solids) == 1
    return cq.Compound.makeCompound(solids)


def _l_bracket() -> cq.Workplane:
    vertical = cq.Workplane("XY").box(3.0, 30.0, 20.0).translate((-8.5, 0.0, 0.0))
    horizontal = cq.Workplane("XY").box(20.0, 30.0, 3.0).translate((0.0, 0.0, -8.5))
    return vertical.union(horizontal)


def _part_with_thin_fin() -> cq.Workplane:
    base = cq.Workplane("XY").box(20.0, 20.0, 4.0)
    fin = cq.Workplane("XY").box(1.0, 10.0, 6.0).translate((0.0, 0.0, 5.0))
    return base.union(fin)


@pytest.mark.parametrize(
    ("build", "expected_mm"),
    [
        (lambda: cq.Workplane("XY").box(100.0, 100.0, 4.0), 4.0),
        (lambda: cq.Workplane("XY").box(20.0, 20.0, 20.0), 20.0),
        (lambda: cq.Workplane("XY").box(40.0, 40.0, 40.0).shell(-2.0), 2.0),
        (lambda: cq.Workplane("XY").box(2.0, 40.0, 10.0), 2.0),
        (_l_bracket, 3.0),
        (_part_with_thin_fin, 1.0),
    ],
    ids=(
        "solid-plate-4mm",
        "solid-cube-20mm",
        "hollow-shell-2mm",
        "solid-fin-2mm",
        "l-bracket-3mm",
        "genuine-thin-region-1mm",
    ),
)
def test_min_wall_matches_hand_computable_axis_aligned_geometry(
    build: Callable[[], cq.Workplane],
    expected_mm: float,
) -> None:
    shape = _production_compound(build())

    measured = _estimate_min_wall(shape, shape.BoundingBox())

    assert measured == pytest.approx(expected_mm, abs=0.02)


def test_min_wall_gate_still_rejects_a_real_sub_1_6mm_region() -> None:
    shape = _production_compound(_part_with_thin_fin())

    measured = _estimate_min_wall(shape, shape.BoundingBox())

    assert measured == pytest.approx(1.0, abs=0.02)
    assert measured < 1.6


def test_min_wall_is_identical_for_solid_and_wrapping_compound() -> None:
    workplane = cq.Workplane("XY").box(40.0, 40.0, 40.0).shell(-2.0)
    solid = workplane.val().Solids()[0]
    compound = cq.Compound.makeCompound([solid])

    solid_result = _estimate_min_wall(solid, solid.BoundingBox())
    compound_result = _estimate_min_wall(compound, compound.BoundingBox())

    assert solid_result == pytest.approx(2.0, abs=0.02)
    assert compound_result == pytest.approx(solid_result, abs=1.0e-9)


def test_min_wall_without_a_solid_is_an_error_not_zero() -> None:
    class EmptyShape:
        @staticmethod
        def Solids() -> list[object]:
            return []

    with pytest.raises(
        ValueError,
        match="minimum wall estimation requires at least one solid",
    ):
        _estimate_min_wall(EmptyShape(), None)

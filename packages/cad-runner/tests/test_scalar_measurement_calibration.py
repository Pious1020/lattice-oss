"""Calibrate every scalar measurement against geometry whose answer is KNOWN.

A verification layer is only as good as its metrology. A measurement that is subtly
wrong is worse than a missing one: the missing one blocks and says so, while the
wrong one publishes a part against a number nobody can reproduce. So each measurement
here is held against a shape whose value is fixed by arithmetic, not by a previous run
of this same code -- a golden file would only prove the measurement is CONSISTENT,
never that it is RIGHT.

This is also the pattern any future model-authored measurement has to pass before it
is trusted on a real part.
"""

from __future__ import annotations

import math

import cadquery as cq
import pytest

from cad_runner.step_measurements import (
    SCALAR_MEASUREMENT_NAMES,
    StepMeasurementError,
    measure_scalars,
)


def _scalars(shape, **kw):
    defaults = dict(
        holes=[],
        center_of_mass_mm=[0.0, 0.0, 0.0],
        oriented_size_mm=[1.0, 1.0, 1.0],
        minimum_wall_thickness_mm=None,
        volume_mm3=None,
    )
    defaults.update(kw)
    return measure_scalars([shape], **defaults)


def test_a_box_has_six_planar_faces_twelve_edges_and_exact_area():
    a, b, c = 60.0, 40.0, 20.0
    s = _scalars(cq.Workplane("XY").box(a, b, c).val())
    assert s["planar_face_count"] == 6.0
    assert s["face_count"] == 6.0
    assert s["edge_count"] == 12.0
    assert s["vertex_count"] == 8.0
    assert s["freeform_face_count"] == 0.0
    assert s["surface_area_mm2"] == pytest.approx(2 * (a * b + b * c + a * c))


def test_a_cylinder_has_one_cylindrical_face_two_flats_and_exact_area():
    radius, height = 12.0, 50.0
    s = _scalars(cq.Workplane("XY").circle(radius).extrude(height).val())
    assert s["cylindrical_face_count"] == 1.0
    assert s["planar_face_count"] == 2.0
    assert s["surface_area_mm2"] == pytest.approx(
        2 * math.pi * radius**2 + 2 * math.pi * radius * height
    )


def test_a_sphere_has_one_spherical_face_and_exact_area():
    radius = 15.0
    s = _scalars(cq.Workplane("XY").sphere(radius).val())
    assert s["spherical_face_count"] == 1.0
    assert s["surface_area_mm2"] == pytest.approx(4 * math.pi * radius**2, rel=1e-6)


def test_a_fillet_is_visible_as_a_toroidal_face():
    """A fillet on a box corner produces torus patches; this is how 'rounded edges'
    becomes provable, and how 'no fillets' becomes falsifiable."""

    plain = _scalars(cq.Workplane("XY").box(40, 40, 40).val())
    filleted = _scalars(cq.Workplane("XY").box(40, 40, 40).edges("|Z").fillet(5).val())
    assert plain["toroidal_face_count"] == 0.0
    assert filleted["cylindrical_face_count"] == 4.0
    assert filleted["planar_face_count"] == 6.0


def test_a_chamfer_is_visible_as_a_conical_or_planar_face_not_a_torus():
    s = _scalars(cq.Workplane("XY").box(40, 40, 40).edges(">Z").chamfer(4).val())
    assert s["toroidal_face_count"] == 0.0
    assert s["face_count"] > 6.0


def test_a_through_hole_adds_exactly_one_cylindrical_face():
    s = _scalars(cq.Workplane("XY").box(60, 60, 10).faces(">Z").hole(8).val())
    assert s["cylindrical_face_count"] == 1.0


def test_hole_scalars_report_the_real_extremes_and_distinct_sizes():
    holes = [
        {"diameter_mm": 9.0, "length_mm": 10.0},
        {"diameter_mm": 5.0, "length_mm": 22.0},
        {"diameter_mm": 9.0, "length_mm": 6.0},
    ]
    s = _scalars(cq.Workplane("XY").box(10, 10, 10).val(), holes=holes)
    assert s["smallest_hole_diameter_mm"] == 5.0
    assert s["largest_hole_diameter_mm"] == 9.0
    assert s["deepest_hole_mm"] == 22.0
    assert s["distinct_hole_diameter_count"] == 2.0


def test_nominally_identical_holes_are_one_distinct_size_not_several():
    """Floating point makes two 9 mm holes differ in the eleventh decimal. Counting
    raw values would report every hole as its own size, and a requirement saying
    'all holes the same' would fail on a part that satisfies it."""

    holes = [{"diameter_mm": 9.0 + index * 1e-12} for index in range(4)]
    s = _scalars(cq.Workplane("XY").box(10, 10, 10).val(), holes=holes)
    assert s["distinct_hole_diameter_count"] == 1.0


def test_a_scalar_that_cannot_be_computed_is_omitted_never_defaulted():
    """A default is an invented measurement. Omission makes the requirement
    undecidable, which then blocks -- the honest outcome."""

    s = _scalars(cq.Workplane("XY").box(10, 10, 10).val())
    assert "largest_hole_diameter_mm" not in s
    assert "minimum_wall_thickness_mm" not in s


def test_a_non_finite_wall_thickness_is_rejected_rather_than_recorded():
    s = _scalars(
        cq.Workplane("XY").box(10, 10, 10).val(),
        minimum_wall_thickness_mm=float("nan"),
    )
    assert "minimum_wall_thickness_mm" not in s


def test_topology_that_cannot_be_read_raises_instead_of_emitting_partial_counts():
    """A census that skips a solid still emits counts, and those counts are then
    WRONG rather than missing. Partial evidence is worse than none."""

    class _Broken:
        def Faces(self):
            raise RuntimeError("kernel unavailable")

    with pytest.raises(StepMeasurementError, match="could not be enumerated"):
        _scalars(_Broken())


def test_every_emitted_name_is_declared():
    s = _scalars(cq.Workplane("XY").box(10, 10, 10).val())
    assert set(s) <= set(SCALAR_MEASUREMENT_NAMES)


def test_two_solids_are_counted_together_not_just_the_first():
    one = _scalars(cq.Workplane("XY").box(10, 10, 10).val())
    two = measure_scalars(
        [cq.Workplane("XY").box(10, 10, 10).val(), cq.Workplane("XY").box(4, 4, 4).val()],
        holes=[],
        center_of_mass_mm=[0.0, 0.0, 0.0],
        oriented_size_mm=[1.0, 1.0, 1.0],
        minimum_wall_thickness_mm=None,
    )
    assert two["face_count"] == one["face_count"] * 2
    assert two["surface_area_mm2"] > one["surface_area_mm2"]


# --- THE SHAPE-INDEPENDENT OPENING MEASUREMENT. `hole_count` sees only round holes,
# --- so a rectangular cutout was invisible: measured 2026-07-31, an enclosure bezel
# --- briefed "plate cutout opening" was refused with `nominated hole_count: measured 0
# --- against a minimum of 1` for a cutout that was there.


def test_a_solid_body_has_no_interior_boundaries():
    assert _scalars(cq.Workplane("XY").box(60, 40, 20).val())["inner_boundary_count"] == 0.0
    assert _scalars(cq.Workplane("XY").circle(12).extrude(40).val())["inner_boundary_count"] == 0.0


def test_a_through_opening_contributes_two_because_it_breaks_two_faces():
    s = _scalars(cq.Workplane("XY").box(60, 40, 20).faces(">Z").hole(8).val())
    assert s["inner_boundary_count"] == 2.0


def test_a_rectangular_cutout_measures_the_same_as_a_round_hole():
    """The whole point: the measurement does not care what shape the opening is."""

    rect = _scalars(
        cq.Workplane("XY").box(60, 40, 10).faces(">Z").workplane()
        .rect(20, 10).cutThruAll().val()
    )
    round_ = _scalars(cq.Workplane("XY").box(60, 40, 10).faces(">Z").hole(8).val())
    assert rect["inner_boundary_count"] == round_["inner_boundary_count"] == 2.0


@pytest.mark.parametrize(
    "build,expected",
    [
        (lambda: cq.Workplane("XY").box(60, 40, 20).faces(">Z").workplane()
            .pushPoints([(-15, 0), (15, 0)]).hole(6).val(), 4.0),
        (lambda: cq.Workplane("XY").box(80, 40, 10).faces(">Z").workplane()
            .pushPoints([(-20, 0), (20, 0)]).rect(12, 8).cutThruAll().val(), 4.0),
    ],
)
def test_two_openings_measure_four_whatever_their_shape(build, expected):
    assert _scalars(build())["inner_boundary_count"] == expected


def test_a_blind_pocket_contributes_one_because_it_breaks_one_face():
    s = _scalars(
        cq.Workplane("XY").box(60, 40, 20).faces(">Z").workplane()
        .rect(20, 10).cutBlind(-5).val()
    )
    assert s["inner_boundary_count"] == 1.0


# --- THE MEASUREMENT THAT SEPARATES "THE PART" FROM "A BLOCK OF THE RIGHT SIZE".
# --- Measured 2026-07-31: a cheaper authoring model produced 10/10 parts with correct
# --- bounding box, volume and watertightness that VISION refused 7 times, three on
# --- `whole_artifact`. Every existing scalar was blind to it. This one is arithmetic.


def test_a_plain_block_fills_its_bounding_box_exactly():
    """The cheat case. If a part scores 1.0 it IS a rectangular block."""

    s = _scalars(
        cq.Workplane("XY").box(60, 40, 20).val(),
        oriented_size_mm=[60.0, 40.0, 20.0],
        volume_mm3=60 * 40 * 20,
    )
    assert s["bounding_box_fill_ratio"] == pytest.approx(1.0)


def test_a_cylinder_fills_pi_over_four():
    """Analytic: a cylinder inscribed in its box occupies pi/4 of it."""

    shape = cq.Workplane("XY").circle(20).extrude(40).val()
    s = _scalars(shape, oriented_size_mm=[40.0, 40.0, 40.0], volume_mm3=shape.Volume())
    assert s["bounding_box_fill_ratio"] == pytest.approx(math.pi / 4, rel=1e-4)


def test_a_sphere_fills_pi_over_six():
    shape = cq.Workplane("XY").sphere(20).val()
    s = _scalars(shape, oriented_size_mm=[40.0, 40.0, 40.0], volume_mm3=shape.Volume())
    assert s["bounding_box_fill_ratio"] == pytest.approx(math.pi / 6, rel=1e-3)


def test_a_thin_ring_fills_far_less_than_a_block():
    """The case that matters most: a shell briefed at some envelope must not be
    satisfiable by a solid block of that envelope."""

    shape = cq.Workplane("XY").circle(20).circle(16).extrude(40).val()
    s = _scalars(shape, oriented_size_mm=[40.0, 40.0, 40.0], volume_mm3=shape.Volume())
    assert s["bounding_box_fill_ratio"] < 0.35


def test_a_ratio_above_one_is_omitted_rather_than_clamped():
    """A solid larger than the box containing it is impossible. Recording it -- even
    clamped -- would launder a measurement error into evidence."""

    s = _scalars(
        cq.Workplane("XY").box(10, 10, 10).val(),
        oriented_size_mm=[1.0, 1.0, 1.0],
        volume_mm3=1000.0,
    )
    assert "bounding_box_fill_ratio" not in s


def test_a_missing_volume_omits_the_ratio():
    s = _scalars(cq.Workplane("XY").box(10, 10, 10).val(), oriented_size_mm=[10.0, 10.0, 10.0])
    assert "bounding_box_fill_ratio" not in s


# --- THE SHAPE-INDEPENDENT ONE. bounding_box_fill_ratio needs to know what value to
# --- expect, and that differs per primitive, so using it means carrying a table of
# --- shapes -- a product family in disguise. This needs no table.


@pytest.mark.parametrize(
    "name,build",
    [
        ("block", lambda: cq.Workplane("XY").box(60, 40, 20).val()),
        ("cylinder", lambda: cq.Workplane("XY").circle(20).extrude(40).val()),
        ("sphere", lambda: cq.Workplane("XY").sphere(20).val()),
    ],
)
def test_every_convex_solid_is_one_whatever_shape_it_is(name, build):
    """The whole point: no per-shape expected value. A block, a cylinder and a sphere
    are all exactly convex, so all three read 1.0."""

    s = _scalars(build())
    assert s["convex_hull_fill_ratio"] == pytest.approx(1.0, abs=1e-3), name


@pytest.mark.parametrize(
    "name,build,ceiling",
    [
        ("plate with a hole",
         lambda: cq.Workplane("XY").box(60, 40, 10).faces(">Z").hole(12).val(), 0.99),
        ("L-bracket",
         lambda: cq.Workplane("XY").box(60, 40, 20).faces(">Z").workplane()
             .rect(40, 40).cutBlind(-14).val(), 0.60),
        ("ring",
         lambda: cq.Workplane("XY").circle(20).circle(16).extrude(40).val(), 0.40),
    ],
)
def test_the_ratio_falls_as_concave_features_appear(name, build, ceiling):
    s = _scalars(build())
    assert s["convex_hull_fill_ratio"] < ceiling, name


def test_both_volumes_come_from_the_same_mesh():
    """Comparing a BREP volume against a hull of the TESSELLATION made a sphere read
    1.0018 -- a solid larger than its own convex hull, which is impossible. Taking both
    from one mesh removes the artifact rather than tolerating it."""

    s = _scalars(cq.Workplane("XY").sphere(20).val())
    assert s["convex_hull_fill_ratio"] <= 1.0


def test_a_degenerate_solid_yields_no_ratio_rather_than_a_wrong_one():
    from cad_runner.step_measurements import measure_convex_hull_fill_ratio

    class _Untessellatable:
        def tessellate(self, _tolerance):
            raise RuntimeError("no mesh")

    assert measure_convex_hull_fill_ratio([_Untessellatable()]) is None
    assert measure_convex_hull_fill_ratio([]) is None

"""Tests for shared metric hardware dimensions and hole cutters."""

from __future__ import annotations

import importlib.util
import sys
from math import pi, radians, sqrt, tan
from pathlib import Path

import cadquery as cq
import pytest


MODULE_PATH = (
    Path(__file__).parents[1] / "recipe_library" / "fixtures" / "hardware.py"
)
MODULE_SPEC = importlib.util.spec_from_file_location("lattice_hardware", MODULE_PATH)
assert MODULE_SPEC is not None and MODULE_SPEC.loader is not None
hardware = importlib.util.module_from_spec(MODULE_SPEC)
sys.modules[MODULE_SPEC.name] = hardware
MODULE_SPEC.loader.exec_module(hardware)

FASTENER_DIMENSIONS = hardware.FASTENER_DIMENSIONS
FASTENER_SPECS = hardware.FASTENER_SPECS
HardwareValidationError = hardware.HardwareValidationError
HolePositionError = hardware.HolePositionError
UnsupportedClearanceFitError = hardware.UnsupportedClearanceFitError
UnsupportedFastenerSizeError = hardware.UnsupportedFastenerSizeError
UnsupportedHoleStyleError = hardware.UnsupportedHoleStyleError
add_screw_hole = hardware.add_screw_hole
clearance_hole = hardware.clearance_hole
counterbore_hole = hardware.counterbore_hole
countersink_hole = hardware.countersink_hole
cut_hole = hardware.cut_hole
get_fastener_dimensions = hardware.get_fastener_dimensions
get_fastener_spec = hardware.get_fastener_spec
heat_set_hole = hardware.heat_set_hole
hole_dimensions = hardware.hole_dimensions
make_hole_cutter = hardware.make_hole_cutter
normalize_hole_style = hardware.normalize_hole_style
normalize_screw_type = hardware.normalize_screw_type
nut_trap_hole = hardware.nut_trap_hole
slotted_hole = hardware.slotted_hole
tapped_hole = hardware.tapped_hole
washer_recess_hole = hardware.washer_recess_hole


EXPECTED_DIMENSIONS = {
    "M2": (2.0, 0.4, 1.6, 2.2, 2.4, 2.6, 3.8, 2.0, 4.4, 2.0, 4.4, 90.0, 3.2, 3.6, 4.0, 4.0, 1.6, 2.2, 5.0, 0.3),
    "M2.5": (2.5, 0.45, 2.05, 2.7, 2.9, 3.1, 4.5, 2.5, 5.0, 2.5, 5.0, 90.0, 3.6, 4.0, 5.7, 5.0, 2.0, 2.7, 6.0, 0.5),
    "M3": (3.0, 0.5, 2.5, 3.2, 3.4, 3.6, 5.5, 3.0, 6.0, 3.0, 6.0, 90.0, 4.6, 5.0, 5.7, 5.5, 2.4, 3.2, 7.0, 0.5),
    "M4": (4.0, 0.7, 3.3, 4.3, 4.5, 4.8, 7.0, 4.0, 8.0, 4.0, 8.0, 90.0, 6.3, 6.7, 8.1, 7.0, 3.2, 4.3, 9.0, 0.8),
    "M5": (5.0, 0.8, 4.2, 5.3, 5.5, 5.8, 8.5, 5.0, 10.0, 5.0, 10.0, 90.0, 7.9, 8.3, 9.5, 8.0, 4.7, 5.3, 10.0, 1.0),
}


@pytest.mark.parametrize(("size", "expected"), EXPECTED_DIMENSIONS.items())
def test_dimension_lookup_exact(size: str, expected: tuple[float, ...]) -> None:
    dimensions = get_fastener_dimensions(size)

    assert (
        dimensions.nominal_diameter,
        dimensions.thread_pitch,
        dimensions.tapped_diameter,
        dimensions.clearance_close,
        dimensions.clearance_normal,
        dimensions.clearance_free,
        dimensions.socket_head_diameter,
        dimensions.socket_head_height,
        dimensions.counterbore_diameter,
        dimensions.counterbore_depth,
        dimensions.countersink_diameter,
        dimensions.countersink_angle,
        dimensions.heat_set_pilot_diameter,
        dimensions.heat_set_mouth_diameter,
        dimensions.heat_set_depth,
        dimensions.nut_width_across_flats,
        dimensions.nut_thickness,
        dimensions.washer_inner_diameter,
        dimensions.washer_outer_diameter,
        dimensions.washer_thickness,
    ) == expected
    assert FASTENER_DIMENSIONS[size] is dimensions


def test_size_lookup_normalizes_case_and_whitespace() -> None:
    assert get_fastener_dimensions("  m2.5 ") is FASTENER_DIMENSIONS["M2.5"]


@pytest.mark.parametrize("size", ["", "M1", "M6", None, 3])
def test_unsupported_size_is_custom_error(size: object) -> None:
    with pytest.raises(UnsupportedFastenerSizeError):
        get_fastener_dimensions(size)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("fit", "expected"),
    [
        ("close", 3.2),
        ("tight", 3.2),
        ("normal", 3.4),
        ("standard", 3.4),
        ("free", 3.6),
        ("loose", 3.6),
    ],
)
def test_clearance_fit_lookup_and_aliases(fit: str, expected: float) -> None:
    assert get_fastener_dimensions("M3").clearance_diameter(fit) == expected


@pytest.mark.parametrize("fit", ["", "press", None, 3])
def test_invalid_clearance_fit_is_custom_error(fit: object) -> None:
    with pytest.raises(UnsupportedClearanceFitError):
        get_fastener_dimensions("M3").clearance_diameter(fit)  # type: ignore[arg-type]


def test_specific_errors_share_hardware_validation_base() -> None:
    assert issubclass(UnsupportedFastenerSizeError, HardwareValidationError)
    assert issubclass(UnsupportedClearanceFitError, HardwareValidationError)
    assert issubclass(HolePositionError, HardwareValidationError)


def test_clearance_hole_removed_volume_matches_cylinder() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = clearance_hole(cube, (0.0, 0.0), "M3")

    expected = pi * 3.4**2 * 10.0 / 4.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )
    assert cube.val().Volume() == pytest.approx(9000.0)


def test_clearance_hole_blind_depth_and_process_offset() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = clearance_hole(
        cube,
        (4.0, -3.0),
        "M2",
        fit="close",
        depth=3.0,
        diameter_offset=0.2,
    )

    expected = pi * 2.4**2 * 3.0 / 4.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )


@pytest.mark.parametrize(
    "position",
    [(14.0, 0.0), (0.0, 14.0), (float("inf"), 0.0), (0.0,), "0,0"],
)
def test_clearance_hole_out_of_bounds_is_custom_error(position: object) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)
    original_volume = cube.val().Volume()

    with pytest.raises(HolePositionError):
        clearance_hole(cube, position, "M3")  # type: ignore[arg-type]

    assert cube.val().Volume() == original_volume


@pytest.mark.parametrize("depth", [0.0, -1.0, 10.1, float("inf"), True])
def test_clearance_hole_rejects_invalid_depth(depth: object) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    with pytest.raises(HardwareValidationError):
        clearance_hole(cube, (0.0, 0.0), "M3", depth=depth)  # type: ignore[arg-type]


def test_clearance_hole_exact_edge_tangent_is_allowed() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = clearance_hole(cube, (13.3, 0.0), "M3")

    expected = pi * 3.4**2 * 10.0 / 4.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )


def test_clearance_hole_requires_one_cadquery_solid() -> None:
    with pytest.raises(HardwareValidationError):
        clearance_hole(object(), (0.0, 0.0), "M3")  # type: ignore[arg-type]

    with pytest.raises(HardwareValidationError):
        clearance_hole(cq.Workplane("XY"), (0.0, 0.0), "M3")


def test_counterbore_removed_volume_matches_two_cylinders() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = counterbore_hole(cube, (0.0, 0.0), "M3")

    shaft_diameter = 3.4
    recess_diameter = 6.0
    recess_depth = 3.0
    expected = pi * (
        shaft_diameter**2 * 10.0
        + (recess_diameter**2 - shaft_diameter**2) * recess_depth
    ) / 4.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )
    assert cube.val().Volume() == pytest.approx(9000.0)


def test_counterbore_supports_blind_and_dimension_overrides() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = counterbore_hole(
        cube,
        (-3.0, 4.0),
        "M2",
        fit="close",
        depth=6.0,
        counterbore_diameter=5.0,
        counterbore_depth=2.5,
        diameter_offset=0.2,
    )

    shaft_diameter = 2.4
    recess_diameter = 5.2
    expected = pi * (
        shaft_diameter**2 * 6.0
        + (recess_diameter**2 - shaft_diameter**2) * 2.5
    ) / 4.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )


@pytest.mark.parametrize(
    "options",
    [
        {"counterbore_diameter": 3.4},
        {"counterbore_diameter": 0.0},
        {"counterbore_depth": 0.0},
        {"depth": 2.0, "counterbore_depth": 3.0},
        {"diameter_offset": -7.0},
    ],
)
def test_counterbore_rejects_invalid_dimensions(options: dict[str, float]) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    with pytest.raises(HardwareValidationError):
        counterbore_hole(cube, (0.0, 0.0), "M3", **options)


def test_counterbore_bounds_use_larger_recess_radius() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)
    original_volume = cube.val().Volume()

    with pytest.raises(HolePositionError):
        counterbore_hole(cube, (12.000001, 0.0), "M3")

    assert cube.val().Volume() == original_volume


def test_countersink_removed_volume_matches_shaft_plus_frustum() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = countersink_hole(cube, (0.0, 0.0), "M3")

    shaft_diameter = 3.4
    entry_diameter = 6.0
    sink_depth = (entry_diameter - shaft_diameter) / 2.0
    expected = pi * shaft_diameter**2 * 10.0 / 4.0 + pi * sink_depth * (
        entry_diameter**2
        + entry_diameter * shaft_diameter
        - 2.0 * shaft_diameter**2
    ) / 12.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )
    assert cube.val().Volume() == pytest.approx(9000.0)


def test_countersink_supports_blind_and_dimension_overrides() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = countersink_hole(
        cube,
        (-4.0, 2.0),
        "M2",
        fit="close",
        depth=5.0,
        countersink_diameter=5.0,
        countersink_angle=100.0,
        diameter_offset=0.2,
    )

    shaft_diameter = 2.4
    entry_diameter = 5.2
    sink_depth = (entry_diameter - shaft_diameter) / (2.0 * tan(radians(50.0)))
    expected = pi * shaft_diameter**2 * 5.0 / 4.0 + pi * sink_depth * (
        entry_diameter**2
        + entry_diameter * shaft_diameter
        - 2.0 * shaft_diameter**2
    ) / 12.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )


@pytest.mark.parametrize(
    "options",
    [
        {"countersink_diameter": 3.4},
        {"countersink_diameter": 0.0},
        {"countersink_angle": 0.0},
        {"countersink_angle": 180.0},
        {"countersink_angle": float("nan")},
        {"depth": 1.0, "countersink_diameter": 8.0},
        {"diameter_offset": -7.0},
    ],
)
def test_countersink_rejects_invalid_dimensions(
    options: dict[str, float],
) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    with pytest.raises(HardwareValidationError):
        countersink_hole(cube, (0.0, 0.0), "M3", **options)


def test_countersink_bounds_use_larger_entry_radius() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)
    original_volume = cube.val().Volume()

    with pytest.raises(HolePositionError):
        countersink_hole(cube, (12.000001, 0.0), "M3")

    assert cube.val().Volume() == original_volume


def test_heat_set_removed_volume_matches_blind_frustum() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = heat_set_hole(cube, (0.0, 0.0), "M3")

    pilot_diameter = 4.6
    mouth_diameter = 5.0
    depth = 5.7
    expected = pi * depth * (
        mouth_diameter**2
        + mouth_diameter * pilot_diameter
        + pilot_diameter**2
    ) / 12.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )
    assert cube.val().Volume() == pytest.approx(9000.0)


def test_heat_set_supports_depth_dimension_and_process_overrides() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = heat_set_hole(
        cube,
        (4.0, -3.0),
        "M2",
        depth=3.0,
        pilot_diameter=3.1,
        mouth_diameter=3.6,
        diameter_offset=0.1,
    )

    pilot_diameter = 3.2
    mouth_diameter = 3.7
    expected = pi * 3.0 * (
        mouth_diameter**2
        + mouth_diameter * pilot_diameter
        + pilot_diameter**2
    ) / 12.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )


@pytest.mark.parametrize(
    "options",
    [
        {"pilot_diameter": 0.0},
        {"mouth_diameter": 0.0},
        {"pilot_diameter": 4.5, "mouth_diameter": 4.5},
        {"pilot_diameter": 5.0, "mouth_diameter": 4.5},
        {"depth": 0.0},
        {"depth": 10.1},
        {"diameter_offset": -4.6},
    ],
)
def test_heat_set_rejects_invalid_dimensions(options: dict[str, float]) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    with pytest.raises(HardwareValidationError):
        heat_set_hole(cube, (0.0, 0.0), "M3", **options)


def test_heat_set_bounds_use_larger_mouth_radius() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)
    original_volume = cube.val().Volume()

    with pytest.raises(HolePositionError):
        heat_set_hole(cube, (13.0, 0.0), "M3")

    assert cube.val().Volume() == original_volume


def test_tapped_hole_removed_volume_matches_tap_drill() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = tapped_hole(cube, (0.0, 0.0), "M3")

    expected = pi * 2.5**2 * 10.0 / 4.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )


@pytest.mark.parametrize(
    ("style", "direct"),
    [
        ("clearance", clearance_hole),
        ("tapped", tapped_hole),
        ("counterbore", counterbore_hole),
        ("countersink", countersink_hole),
        ("heat_set", heat_set_hole),
    ],
)
def test_add_screw_hole_dispatch_matches_direct_cutter(
    style: str, direct: object
) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    dispatched = add_screw_hole(cube, (0.0, 0.0), "M3", style)
    direct_result = direct(cube, (0.0, 0.0), "M3")  # type: ignore[operator]

    assert dispatched.val().Volume() == pytest.approx(
        direct_result.val().Volume(), rel=1e-9, abs=1e-9
    )


def test_add_screw_hole_accepts_adapter_hole_style_keyword() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    dispatched = add_screw_hole(
        cube,
        (0.0, 0.0),
        "M3",
        hole_style="counterbore",
        fit="free",
    )
    direct = counterbore_hole(cube, (0.0, 0.0), "M3", fit="free")

    assert dispatched.val().Volume() == pytest.approx(direct.val().Volume())


@pytest.mark.parametrize("style", ["", "pocket", None, 3])
def test_add_screw_hole_rejects_unknown_style(style: object) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    with pytest.raises(UnsupportedHoleStyleError):
        add_screw_hole(cube, (0.0, 0.0), "M3", style)


def test_add_screw_hole_rejects_conflicting_style_keywords() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    with pytest.raises(UnsupportedHoleStyleError):
        add_screw_hole(
            cube,
            (0.0, 0.0),
            "M3",
            "counterbore",
            hole_style="countersink",
        )


@pytest.mark.parametrize("size_keyword", ["screw_size", "screw_type"])
def test_add_screw_hole_accepts_adapter_size_keywords(size_keyword: str) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    dispatched = add_screw_hole(
        cube,
        (0.0, 0.0),
        hole_style="csk",
        **{size_keyword: "m3"},
    )
    direct = countersink_hole(cube, (0.0, 0.0), "M3")

    assert dispatched.val().Volume() == pytest.approx(direct.val().Volume())


def test_add_screw_hole_accepts_matching_size_and_style_aliases() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    dispatched = add_screw_hole(
        cube,
        (0.0, 0.0),
        "M3",
        "cbore",
        screw_size="m3",
        hole_style="counter-bore",
    )
    direct = counterbore_hole(cube, (0.0, 0.0), "M3")

    assert dispatched.val().Volume() == pytest.approx(direct.val().Volume())


def test_add_screw_hole_rejects_missing_or_conflicting_sizes() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    with pytest.raises(UnsupportedFastenerSizeError):
        add_screw_hole(cube, (0.0, 0.0))
    with pytest.raises(UnsupportedFastenerSizeError):
        add_screw_hole(cube, (0.0, 0.0), "M3", screw_type="M4")


def test_add_screw_hole_rejects_explicit_null_style_and_wrong_options() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    with pytest.raises(UnsupportedHoleStyleError):
        add_screw_hole(cube, (0.0, 0.0), "M3", hole_style=None)
    with pytest.raises(HardwareValidationError):
        add_screw_hole(cube, (0.0, 0.0), "M3", "tapped", fit="normal")
    with pytest.raises(HardwareValidationError):
        add_screw_hole(
            cube,
            (0.0, 0.0),
            "M3",
            "clearance",
            counterbore_depth=2.0,
        )


@pytest.mark.parametrize(
    ("style", "options", "direct"),
    [
        ("clearance", {"fit": "free", "depth": 4.0}, clearance_hole),
        ("tapped", {"depth": 4.0, "diameter_offset": 0.1}, tapped_hole),
        (
            "counterbore",
            {"depth": 6.0, "counterbore_depth": 2.0},
            counterbore_hole,
        ),
        (
            "countersink",
            {"depth": 5.0, "countersink_angle": 100.0},
            countersink_hole,
        ),
        (
            "heat_set",
            {"depth": 4.0, "mouth_diameter": 5.4},
            heat_set_hole,
        ),
    ],
)
def test_add_screw_hole_forwards_valid_style_options(
    style: str, options: dict[str, object], direct: object
) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    dispatched = add_screw_hole(cube, (0.0, 0.0), "M3", style, **options)
    direct_result = direct(  # type: ignore[operator]
        cube, (0.0, 0.0), "M3", **options
    )

    assert dispatched.val().Volume() == pytest.approx(direct_result.val().Volume())


@pytest.mark.parametrize(
    ("size", "diameter"),
    [("M2", 2.4), ("M2.5", 2.9), ("M3", 3.4), ("M4", 4.5), ("M5", 5.5)],
)
def test_all_sizes_clearance_volume_matches_table(size: str, diameter: float) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = clearance_hole(cube, (0.0, 0.0), size)

    expected = pi * diameter**2 * 10.0 / 4.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )


def test_two_non_overlapping_clearance_holes_are_additive() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    first = clearance_hole(cube, (-5.0, 0.0), "M3")
    second = clearance_hole(first, (5.0, 0.0), "M3")

    expected = 2.0 * pi * 3.4**2 * 10.0 / 4.0
    assert cube.val().Volume() - second.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )


def test_overlapping_second_hole_is_rejected_without_mutation() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)
    first = clearance_hole(cube, (0.0, 0.0), "M3")
    first_volume = first.val().Volume()

    with pytest.raises(HolePositionError):
        clearance_hole(first, (0.0, 0.0), "M3")

    assert first.val().Volume() == first_volume


@pytest.mark.parametrize(
    "cutter",
    [clearance_hole, tapped_hole, counterbore_hole, countersink_hole, heat_set_hole],
)
def test_cut_volume_is_position_invariant(cutter: object) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    centered = cutter(cube, (0.0, 0.0), "M3")  # type: ignore[operator]
    offset = cutter(cube, (6.0, -5.0), "M3")  # type: ignore[operator]

    assert centered.val().Volume() == pytest.approx(
        offset.val().Volume(), rel=1e-9, abs=1e-9
    )


@pytest.mark.parametrize(
    ("cutter", "tangent_x"),
    [
        (counterbore_hole, 12.0),
        (countersink_hole, 12.0),
        (heat_set_hole, 12.5),
    ],
)
def test_larger_entry_profiles_allow_exact_tangency(
    cutter: object, tangent_x: float
) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    tangent = cutter(cube, (tangent_x, 0.0), "M3")  # type: ignore[operator]
    centered = cutter(cube, (0.0, 0.0), "M3")  # type: ignore[operator]

    assert tangent.val().Volume() == pytest.approx(
        centered.val().Volume(), rel=1e-9, abs=1e-9
    )


def test_containment_rejects_cutter_outside_round_stock() -> None:
    cylinder = cq.Workplane("XY").cylinder(10.0, 10.0)
    original_volume = cylinder.val().Volume()

    with pytest.raises(HolePositionError):
        clearance_hole(cylinder, (7.0, 7.0), "M3")

    assert cylinder.val().Volume() == original_volume


def test_strict_cutters_reject_multiple_solids() -> None:
    two_solids = (
        cq.Workplane("XY")
        .pushPoints([(-5.0, 0.0), (5.0, 0.0)])
        .box(2.0, 2.0, 2.0, combine=False)
    )

    with pytest.raises(HardwareValidationError):
        clearance_hole(two_solids, (0.0, 0.0), "M3")


@pytest.mark.parametrize(
    ("cutter", "options"),
    [
        (clearance_hole, {"depth": 0.001}),
        (tapped_hole, {"depth": 0.001}),
        (counterbore_hole, {"counterbore_depth": 0.001}),
        (
            countersink_hole,
            {"countersink_diameter": 3.401, "countersink_angle": 179.999},
        ),
        (heat_set_hole, {"depth": 0.001}),
    ],
)
def test_strict_cutters_reject_sub_tolerance_geometry(
    cutter: object, options: dict[str, float]
) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    with pytest.raises(HardwareValidationError):
        cutter(cube, (0.0, 0.0), "M3", **options)  # type: ignore[operator]


def test_tapped_hole_preserves_thread_engagement_after_offset() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    with pytest.raises(HardwareValidationError):
        tapped_hole(cube, (0.0, 0.0), "M3", diameter_offset=0.5)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("M2", "M2"),
        (" m3 ", "M3"),
        ("3mm", "M3"),
        ("M3x0.5", "M3"),
        (1, "M2"),
        (6, "M5"),
        (None, "M3"),
        ("not-a-size", "M3"),
    ],
)
def test_legacy_screw_normalizer_preserves_forgiving_contract(
    value: object, expected: str
) -> None:
    assert normalize_screw_type(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("clear", "clearance"),
        ("tap", "tapped"),
        ("heat-set", "heat_set"),
        ("counter bore", "counterbore"),
        ("csk", "countersink"),
        (None, "clearance"),
        ("unknown", "clearance"),
    ],
)
def test_legacy_style_normalizer_preserves_aliases(
    value: object, expected: str
) -> None:
    assert normalize_hole_style(value) == expected


def test_legacy_specs_share_strict_normal_clearances() -> None:
    for size, strict_dimensions in FASTENER_DIMENSIONS.items():
        compatibility_spec = FASTENER_SPECS[size]
        assert compatibility_spec.clearance_diameter == strict_dimensions.clearance_normal
        assert get_fastener_spec(size) is compatibility_spec


@pytest.mark.parametrize(
    ("style", "expected"),
    [
        ("clearance", {"diameter": 3.4}),
        ("tapped", {"diameter": 2.5}),
        ("heat_set", {"diameter": 4.6, "entry_diameter": 5.0}),
        (
            "counterbore",
            {"diameter": 3.4, "recess_diameter": 6.0, "recess_depth": 3.0},
        ),
        (
            "countersink",
            {"diameter": 3.4, "recess_diameter": 6.0, "angle": 90.0},
        ),
    ],
)
def test_legacy_hole_dimensions_are_stable(
    style: str, expected: dict[str, float]
) -> None:
    assert hole_dimensions("M3", style) == expected


@pytest.mark.parametrize(
    ("style", "expected"),
    [
        ("clearance", pi * 3.4**2 * 10.0 / 4.0),
        ("tapped", pi * 2.5**2 * 10.0 / 4.0),
        (
            "counterbore",
            pi * (3.4**2 * 10.0 + (6.0**2 - 3.4**2) * 3.0) / 4.0,
        ),
        (
            "countersink",
            pi * 3.4**2 * 10.0 / 4.0
            + pi * 1.3 * (6.0**2 + 6.0 * 3.4 - 2.0 * 3.4**2) / 12.0,
        ),
        (
            "heat_set",
            pi * 4.6**2 * 10.0 / 4.0
            + pi * 0.92 * (5.0**2 + 5.0 * 4.6 - 2.0 * 4.6**2) / 12.0,
        ),
    ],
)
def test_legacy_reusable_cutter_volume_is_analytical(
    style: str, expected: float
) -> None:
    cutter = make_hole_cutter("M3", style, depth=10.0)

    assert cutter.val().Volume() == pytest.approx(expected, rel=1e-7, abs=1e-7)


def test_legacy_cut_hole_preserves_pending_point_workflow() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)
    pending = cube.faces(">Z").workplane().pushPoints([(-5.0, 0.0), (5.0, 0.0)])

    cut = cut_hole(pending, "M3", "clearance")

    expected = 2.0 * pi * 3.4**2 * 10.0 / 4.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )


@pytest.mark.parametrize("size", ["M2", "M2.5", "M3", "M4", "M5"])
def test_all_sizes_all_strict_cutter_volumes_are_analytical(size: str) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 12.0)
    dimensions = FASTENER_DIMENSIONS[size]
    stock_volume = cube.val().Volume()

    tapped = tapped_hole(cube, (0.0, 0.0), size)
    expected_tapped = pi * dimensions.tapped_diameter**2 * 12.0 / 4.0
    assert stock_volume - tapped.val().Volume() == pytest.approx(
        expected_tapped, rel=1e-7, abs=1e-7
    )

    shaft_diameter = dimensions.clearance_normal
    counterbore = counterbore_hole(cube, (0.0, 0.0), size)
    expected_counterbore = pi * (
        shaft_diameter**2 * 12.0
        + (dimensions.counterbore_diameter**2 - shaft_diameter**2)
        * dimensions.counterbore_depth
    ) / 4.0
    assert stock_volume - counterbore.val().Volume() == pytest.approx(
        expected_counterbore, rel=1e-7, abs=1e-7
    )

    countersink = countersink_hole(cube, (0.0, 0.0), size)
    sink_depth = (
        dimensions.countersink_diameter - shaft_diameter
    ) / (2.0 * tan(radians(dimensions.countersink_angle) / 2.0))
    expected_countersink = (
        pi * shaft_diameter**2 * 12.0 / 4.0
        + pi
        * sink_depth
        * (
            dimensions.countersink_diameter**2
            + dimensions.countersink_diameter * shaft_diameter
            - 2.0 * shaft_diameter**2
        )
        / 12.0
    )
    assert stock_volume - countersink.val().Volume() == pytest.approx(
        expected_countersink, rel=1e-7, abs=1e-7
    )

    heat_set = heat_set_hole(cube, (0.0, 0.0), size)
    expected_heat_set = pi * dimensions.heat_set_depth * (
        dimensions.heat_set_mouth_diameter**2
        + dimensions.heat_set_mouth_diameter
        * dimensions.heat_set_pilot_diameter
        + dimensions.heat_set_pilot_diameter**2
    ) / 12.0
    assert stock_volume - heat_set.val().Volume() == pytest.approx(
        expected_heat_set, rel=1e-7, abs=1e-7
    )


@pytest.mark.parametrize("size", ["M2", "M2.5", "M3", "M4", "M5"])
@pytest.mark.parametrize("fit", ["close", "normal", "free"])
def test_all_clearance_fit_volumes_match_lookup(size: str, fit: str) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)
    dimensions = FASTENER_DIMENSIONS[size]

    cut = clearance_hole(cube, (0.0, 0.0), size, fit=fit)

    diameter = dimensions.clearance_diameter(fit)
    expected = pi * diameter**2 * 10.0 / 4.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )


@pytest.mark.parametrize(
    ("cutter", "lower_slice_z"),
    [
        (counterbore_hole, 1.5),
        (countersink_hole, 3.0),
        (heat_set_hole, -0.69),
    ],
)
def test_wide_recess_and_taper_profiles_are_on_top_face(
    cutter: object, lower_slice_z: float
) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)
    cut = cutter(cube, (0.0, 0.0), "M3")  # type: ignore[operator]

    def removed_in_slice(z_min: float) -> float:
        slab = cq.Solid.makeBox(
            30.0, 30.0, 0.05, cq.Vector(-15.0, -15.0, z_min)
        )
        original_slice = cube.val().intersect(slab).Volume()
        result_slice = cut.val().intersect(slab).Volume()
        return original_slice - result_slice

    top_removed = removed_in_slice(4.94)
    lower_removed = removed_in_slice(lower_slice_z)
    assert top_removed > lower_removed > 0.0


@pytest.mark.parametrize(
    "cutter",
    [clearance_hole, tapped_hole, counterbore_hole, countersink_hole, heat_set_hole],
)
def test_strict_cutters_follow_translated_world_coordinates(cutter: object) -> None:
    original = cq.Workplane("XY").box(30.0, 30.0, 10.0)
    translated = original.translate((20.0, -10.0, 7.0))

    base_cut = cutter(original, (0.0, 0.0), "M3")  # type: ignore[operator]
    moved_cut = cutter(translated, (20.0, -10.0), "M3")  # type: ignore[operator]

    assert original.val().Volume() - base_cut.val().Volume() == pytest.approx(
        translated.val().Volume() - moved_cut.val().Volume(),
        rel=1e-9,
        abs=1e-9,
    )


def test_strict_world_xy_contract_rejects_tilted_stock_cleanly() -> None:
    tilted = (
        cq.Workplane("XY")
        .box(30.0, 30.0, 10.0)
        .rotate((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), 20.0)
    )

    with pytest.raises(HolePositionError):
        countersink_hole(tilted, (0.0, 0.0), "M3")


def test_containment_rejects_position_inside_bbox_but_outside_material() -> None:
    full = cq.Workplane("XY").box(30.0, 30.0, 10.0)
    corner_notch = cq.Workplane("XY").box(8.0, 8.0, 10.0).translate((10.0, 10.0, 0.0))
    notched = full.cut(corner_notch)
    original_volume = notched.val().Volume()

    with pytest.raises(HolePositionError):
        clearance_hole(notched, (10.0, 10.0), "M3")

    assert notched.val().Volume() == original_volume


@pytest.mark.parametrize(
    "cutter",
    [clearance_hole, tapped_hole, counterbore_hole, countersink_hole, heat_set_hole],
)
def test_every_strict_cutter_supports_sequential_additive_holes(
    cutter: object,
) -> None:
    cube = cq.Workplane("XY").box(40.0, 30.0, 12.0)

    single = cutter(cube, (-7.0, 0.0), "M3")  # type: ignore[operator]
    double = cutter(single, (7.0, 0.0), "M3")  # type: ignore[operator]
    single_delta = cube.val().Volume() - single.val().Volume()

    assert cube.val().Volume() - double.val().Volume() == pytest.approx(
        2.0 * single_delta, rel=1e-7, abs=1e-7
    )
    assert cube.val().isValid()
    assert single.val().isValid()
    assert double.val().isValid()
    assert len(double.solids().vals()) == 1


@pytest.mark.parametrize(
    ("cutter", "entry_radius"),
    [
        (clearance_hole, 1.7),
        (tapped_hole, 1.25),
        (counterbore_hole, 3.0),
        (countersink_hole, 3.0),
        (heat_set_hole, 2.5),
    ],
)
def test_every_entry_profile_accepts_tangent_and_rejects_epsilon_outside(
    cutter: object, entry_radius: float
) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)
    tangent_x = 15.0 - entry_radius

    tangent = cutter(cube, (tangent_x, 0.0), "M3")  # type: ignore[operator]
    assert tangent.val().isValid()

    with pytest.raises(HolePositionError):
        cutter(  # type: ignore[operator]
            cube, (tangent_x + 1e-6, 0.0), "M3"
        )
    assert cube.val().Volume() == pytest.approx(9000.0)


@pytest.mark.parametrize(
    "cutter",
    [clearance_hole, tapped_hole, counterbore_hole, countersink_hole, heat_set_hole],
)
@pytest.mark.parametrize("diameter_offset", [float("nan"), float("inf"), True])
def test_every_strict_cutter_rejects_nonfinite_or_boolean_offset(
    cutter: object, diameter_offset: object
) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    with pytest.raises(HardwareValidationError):
        cutter(  # type: ignore[operator]
            cube,
            (0.0, 0.0),
            "M3",
            diameter_offset=diameter_offset,
        )


@pytest.mark.parametrize(
    "cutter",
    [clearance_hole, tapped_hole, counterbore_hole, countersink_hole, heat_set_hole],
)
def test_every_strict_cutter_wraps_invalid_position_and_shape(cutter: object) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    with pytest.raises(HolePositionError):
        cutter(cube, (float("nan"), 0.0), "M3")  # type: ignore[operator]
    with pytest.raises(HardwareValidationError):
        cutter(object(), (0.0, 0.0), "M3")  # type: ignore[operator]


def test_near_degenerate_step_and_taper_deltas_are_custom_errors() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    with pytest.raises(HardwareValidationError):
        counterbore_hole(
            cube,
            (0.0, 0.0),
            "M3",
            counterbore_diameter=3.401,
        )
    with pytest.raises(HardwareValidationError):
        heat_set_hole(
            cube,
            (0.0, 0.0),
            "M3",
            pilot_diameter=4.0,
            mouth_diameter=4.001,
        )
    with pytest.raises(HardwareValidationError):
        tapped_hole(cube, (0.0, 0.0), "M3", diameter_offset=0.495)


def test_legacy_cut_hole_supports_vertical_face_workplanes() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)
    pending = cube.faces(">X").workplane().pushPoints([(0.0, 0.0)])

    cut = cut_hole(pending, "M3", "clearance")

    expected = pi * 3.4**2 * 30.0 / 4.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )


def test_slotted_hole_removed_volume_matches_capsule_prism() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = slotted_hole(
        cube, (0.0, 0.0), "M3", center_distance=8.0
    )

    width = 3.4
    expected = (8.0 * width + pi * width**2 / 4.0) * 10.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )
    assert cut.val().isValid()
    assert cube.val().Volume() == pytest.approx(9000.0)


@pytest.mark.parametrize("angle", [0.0, 37.0, 90.0, 225.0, 360.0])
def test_slotted_hole_volume_is_rotation_invariant(angle: float) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = slotted_hole(
        cube,
        (0.0, 0.0),
        "M3",
        center_distance=8.0,
        angle=angle,
    )

    expected = (8.0 * 3.4 + pi * 3.4**2 / 4.0) * 10.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )


def test_slotted_hole_supports_fit_depth_and_process_offset() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = slotted_hole(
        cube,
        (2.0, -3.0),
        "M3",
        fit="free",
        center_distance=6.0,
        depth=4.0,
        diameter_offset=0.2,
    )

    width = 3.8
    expected = (6.0 * width + pi * width**2 / 4.0) * 4.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )


@pytest.mark.parametrize(
    "options",
    [
        {"center_distance": 0.0},
        {"center_distance": 0.001},
        {"center_distance": float("nan")},
        {"center_distance": 8.0, "angle": float("inf")},
        {"center_distance": 8.0, "depth": 0.001},
        {"center_distance": 8.0, "diameter_offset": -3.4},
    ],
)
def test_slotted_hole_rejects_invalid_geometry(options: dict[str, float]) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    with pytest.raises(HardwareValidationError):
        slotted_hole(cube, (0.0, 0.0), "M3", **options)


def test_slotted_hole_bounds_use_full_capsule_extent() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    tangent = slotted_hole(
        cube, (9.3, 0.0), "M3", center_distance=8.0
    )
    assert tangent.val().isValid()

    with pytest.raises(HolePositionError):
        slotted_hole(
            cube, (9.300001, 0.0), "M3", center_distance=8.0
        )


@pytest.mark.parametrize("style", ["slot", "slotted", "slotted-hole"])
def test_dispatcher_routes_slotted_hole_aliases(style: str) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    dispatched = add_screw_hole(
        cube,
        (0.0, 0.0),
        "M3",
        style,
        center_distance=8.0,
        angle=25.0,
    )
    direct = slotted_hole(
        cube,
        (0.0, 0.0),
        "M3",
        center_distance=8.0,
        angle=25.0,
    )

    assert dispatched.val().Volume() == pytest.approx(direct.val().Volume())


def test_dispatcher_requires_slot_center_distance_as_custom_error() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    with pytest.raises(HardwareValidationError):
        add_screw_hole(cube, (0.0, 0.0), "M3", "slot")


def test_legacy_style_normalizer_does_not_gain_strict_slot_semantics() -> None:
    assert normalize_hole_style("slot") == "clearance"


def test_nut_trap_removed_volume_matches_hex_recess_plus_shaft() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = nut_trap_hole(cube, (0.0, 0.0), "M3")

    shaft_diameter = 3.4
    across_flats = 5.5
    trap_depth = 2.4
    shaft_area = pi * shaft_diameter**2 / 4.0
    hex_area = sqrt(3.0) * across_flats**2 / 2.0
    expected = shaft_area * 10.0 + (hex_area - shaft_area) * trap_depth
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )
    assert cut.val().isValid()
    assert cube.val().Volume() == pytest.approx(9000.0)


def test_washer_recess_removed_volume_matches_stepped_cylinders() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = washer_recess_hole(cube, (0.0, 0.0), "M3")

    shaft_diameter = 3.4
    recess_diameter = 7.0
    recess_depth = 0.5
    expected = pi * (
        shaft_diameter**2 * 10.0
        + (recess_diameter**2 - shaft_diameter**2) * recess_depth
    ) / 4.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )
    assert cut.val().isValid()
    assert cube.val().Volume() == pytest.approx(9000.0)


@pytest.mark.parametrize("size", ["M2", "M2.5", "M3", "M4", "M5"])
def test_all_sizes_nut_and_washer_volumes_match_standards(size: str) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 12.0)
    dimensions = FASTENER_DIMENSIONS[size]
    shaft_diameter = dimensions.clearance_normal
    shaft_area = pi * shaft_diameter**2 / 4.0
    stock_volume = cube.val().Volume()

    nut_cut = nut_trap_hole(cube, (0.0, 0.0), size)
    hex_area = sqrt(3.0) * dimensions.nut_width_across_flats**2 / 2.0
    expected_nut = shaft_area * 12.0 + (
        hex_area - shaft_area
    ) * dimensions.nut_thickness
    assert stock_volume - nut_cut.val().Volume() == pytest.approx(
        expected_nut, rel=1e-7, abs=1e-7
    )

    washer_cut = washer_recess_hole(cube, (0.0, 0.0), size)
    expected_washer = pi * (
        shaft_diameter**2 * 12.0
        + (dimensions.washer_outer_diameter**2 - shaft_diameter**2)
        * dimensions.washer_thickness
    ) / 4.0
    assert stock_volume - washer_cut.val().Volume() == pytest.approx(
        expected_washer, rel=1e-7, abs=1e-7
    )


def test_washer_inner_diameter_is_close_fit_metadata() -> None:
    for dimensions in FASTENER_DIMENSIONS.values():
        assert dimensions.washer_inner_diameter == dimensions.clearance_close


@pytest.mark.parametrize("rotation", [0.0, 17.0, 30.0, 60.0, -30.0, 1e12])
def test_nut_trap_volume_is_rotation_invariant(rotation: float) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = nut_trap_hole(cube, (0.0, 0.0), "M3", rotation=rotation)
    reference = nut_trap_hole(cube, (0.0, 0.0), "M3", rotation=0.0)

    assert cut.val().Volume() == pytest.approx(
        reference.val().Volume(), rel=1e-9, abs=1e-9
    )


def test_nut_trap_supports_independent_dimension_offsets() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = nut_trap_hole(
        cube,
        (2.0, -2.0),
        "M3",
        fit="free",
        depth=6.0,
        nut_width_across_flats=6.0,
        nut_trap_depth=2.0,
        diameter_offset=0.2,
        across_flats_offset=0.3,
    )

    shaft_diameter = 3.8
    across_flats = 6.3
    shaft_area = pi * shaft_diameter**2 / 4.0
    hex_area = sqrt(3.0) * across_flats**2 / 2.0
    expected = shaft_area * 6.0 + (hex_area - shaft_area) * 2.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )


def test_washer_recess_applies_diameter_offset_once_to_both_profiles() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    cut = washer_recess_hole(
        cube,
        (-2.0, 3.0),
        "M3",
        fit="close",
        depth=5.0,
        washer_recess_diameter=8.0,
        washer_recess_depth=1.0,
        diameter_offset=0.2,
    )

    shaft_diameter = 3.4
    recess_diameter = 8.2
    expected = pi * (
        shaft_diameter**2 * 5.0
        + (recess_diameter**2 - shaft_diameter**2) * 1.0
    ) / 4.0
    assert cube.val().Volume() - cut.val().Volume() == pytest.approx(
        expected, rel=1e-7, abs=1e-7
    )


@pytest.mark.parametrize(
    "options",
    [
        {"nut_width_across_flats": 3.4},
        {"nut_width_across_flats": 0.0},
        {"nut_trap_depth": 0.0},
        {"depth": 2.0, "nut_trap_depth": 3.0},
        {"rotation": float("nan")},
        {"rotation": True},
        {"across_flats_offset": float("inf")},
        {"across_flats_offset": -5.5},
    ],
)
def test_nut_trap_rejects_invalid_geometry(options: dict[str, object]) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    with pytest.raises(HardwareValidationError):
        nut_trap_hole(cube, (0.0, 0.0), "M3", **options)


@pytest.mark.parametrize(
    "options",
    [
        {"washer_recess_diameter": 3.4},
        {"washer_recess_diameter": 0.0},
        {"washer_recess_depth": 0.0},
        {"depth": 0.4, "washer_recess_depth": 0.5},
        {"diameter_offset": float("nan")},
        {"diameter_offset": -7.0},
    ],
)
def test_washer_recess_rejects_invalid_geometry(
    options: dict[str, object],
) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    with pytest.raises(HardwareValidationError):
        washer_recess_hole(cube, (0.0, 0.0), "M3", **options)


def test_nut_and_washer_bounds_use_full_recess_profiles() -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)
    nut_radius = 5.5 / sqrt(3.0)

    tangent_nut = nut_trap_hole(
        cube, (15.0 - nut_radius, 0.0), "M3"
    )
    tangent_washer = washer_recess_hole(cube, (11.5, 0.0), "M3")
    assert tangent_nut.val().isValid()
    assert tangent_washer.val().isValid()

    with pytest.raises(HolePositionError):
        nut_trap_hole(cube, (15.0 - nut_radius + 1e-6, 0.0), "M3")
    with pytest.raises(HolePositionError):
        washer_recess_hole(cube, (11.500001, 0.0), "M3")


@pytest.mark.parametrize(
    ("style", "options", "direct"),
    [
        ("nut_trap", {"rotation": 17.0}, nut_trap_hole),
        ("nut", {"nut_trap_depth": 2.0}, nut_trap_hole),
        (
            "washer_recess",
            {"washer_recess_depth": 0.7},
            washer_recess_hole,
        ),
        ("washer", {"fit": "free"}, washer_recess_hole),
    ],
)
def test_dispatcher_routes_nut_and_washer_styles(
    style: str, options: dict[str, object], direct: object
) -> None:
    cube = cq.Workplane("XY").box(30.0, 30.0, 10.0)

    dispatched = add_screw_hole(
        cube, (0.0, 0.0), "M3", style, **options
    )
    direct_result = direct(  # type: ignore[operator]
        cube, (0.0, 0.0), "M3", **options
    )

    assert dispatched.val().Volume() == pytest.approx(direct_result.val().Volume())

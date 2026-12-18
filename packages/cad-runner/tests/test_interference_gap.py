"""Interference measures overlap. A fit can be wrong without overlapping."""

import cadquery as cq

from cad_runner.interference import _minimum_distance


def _shaft(diameter: float):
    return cq.Workplane("XY").circle(diameter / 2).extrude(50).val()


def _ring(outer: float, bore: float):
    return cq.Workplane("XY").circle(outer / 2).circle(bore / 2).extrude(20).val()


def test_a_loose_fit_has_a_gap_interference_cannot_see():
    """35 mm bore on a 30 mm shaft shares NO volume, so overlap reports nothing.

    Measured on a real gearbox run: four gear bores were invented independently of
    the shafts they mount on. An overlap-only check called every one of those
    assemblies correct.
    """

    gap = _minimum_distance([_shaft(30.0)], [_ring(60.0, 35.0)])
    assert gap is not None
    assert 2.4 < gap < 2.6, f"expected ~2.5 mm radial clearance, got {gap}"


def test_contact_is_zero_and_is_legitimate():
    """Parts in contact are a normal assembled state, not an error."""

    assert _minimum_distance([_shaft(30.0)], [_ring(60.0, 30.0)]) == 0.0


def test_an_unmeasurable_gap_is_ABSENT_not_zero():
    """None means "not measured". Zero means "touching". Conflating them invents
    evidence: an unmeasured pair would read as a perfect fit."""

    assert _minimum_distance([_shaft(30.0)], [None]) is None
    assert _minimum_distance([], []) is None


def test_distance_failure_cannot_suppress_the_volume_verdict():
    """The added measurement must never take down the deciding one.

    `common_volume_mm3` decides interference, and that verdict only started firing
    at 23c9367. A distance solver that could raise out of `_measure` would silently
    un-fire it -- a weakening dressed as an addition.
    """

    import inspect

    from cad_runner import interference

    source = inspect.getsource(interference._measure)
    assert "_minimum_distance(" in source
    # volume first, gap second: the deciding measurement is already recorded.
    assert source.index("_union_common_volume") < source.index("_minimum_distance(")
    assert "except Exception" in inspect.getsource(interference._minimum_distance)

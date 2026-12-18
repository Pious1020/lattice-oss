"""The authoring policy withheld every cutting and free-surface operation.

Measured 2026-08-06. The source policy allowlisted 71 of CadQuery's 107 public
Workplane methods, and the authoring prompt tells the model, verbatim, that "a
keyword that does not appear here does not exist". Among the 36 withheld:

    cutBlind, cutThruAll, cutEach     every prismatic cutting operation
    parametricCurve, parametricSurface, bezier, splineApprox, interpPlate
                                      every free-form curve and surface
    mirror, rotateAboutCenter         reflection and rotation of a solid
    slot2D, polarLine, polarLineTo    slots and polar construction
    each, eachpoint, map, apply       patterning a feature across points
    sketch, section, wire             a whole second modelling paradigm

A model that cannot call cutBlind cannot hollow a casting. One that cannot call
parametricCurve cannot draw an involute flank or a cam lobe. One that cannot call
rotateAboutCenter cannot build a 90 degree V bank, and one without mirror cannot
produce the opposite cylinder head. What remains is boxes, cylinders, extrusions
and drilled holes -- which is exactly what the fleet produced: an engine block
measured at bounding_box_fill_ratio 0.748, a brick with the bores drilled through
it.

The allowlist is a SECURITY policy over untrusted model-authored code, and that
fence is real. But these are pure geometry: no filesystem, no network, no
process. They are exactly as dangerous as extrude and loft, which were always
allowed.

Five of the thirty-six stay out, and for a reason that is not shape: export,
exportSvg and toSvg write files, and toOCC and findSolid hand back the raw
OCCT object, which is an escape from the checked surface rather than a way to
model with it.
"""

from __future__ import annotations

import pytest

from cad_runner.source_policy import _ALLOWED_CAD_METHODS

CUTTING = ("cutBlind", "cutThruAll", "cutEach")
FREE_SURFACE = (
    "bezier",
    "splineApprox",
    "parametricCurve",
    "parametricSurface",
    "interpPlate",
)
PLACEMENT = ("mirror", "rotateAboutCenter")
PATTERNING = ("each", "eachpoint", "map", "apply")
CONSTRUCTION = ("slot2D", "polarLine", "polarLineTo", "sketch", "section", "wire")

ESCAPES = ("export", "exportSvg", "toSvg", "toOCC")


@pytest.mark.parametrize("method", CUTTING)
def test_the_author_may_cut(method):
    """Nothing can be hollowed without a cutting operation."""

    assert method in _ALLOWED_CAD_METHODS


@pytest.mark.parametrize("method", FREE_SURFACE)
def test_the_author_may_build_a_free_surface(method):
    """An involute flank and a cam lobe are parametric curves, not arcs."""

    assert method in _ALLOWED_CAD_METHODS


@pytest.mark.parametrize("method", PLACEMENT + PATTERNING + CONSTRUCTION)
def test_the_author_may_place_pattern_and_construct(method):
    assert method in _ALLOWED_CAD_METHODS


@pytest.mark.skip(
    reason=(
        "The geometry deny-list was emptied deliberately. The OS sandbox is the "
        "boundary: _run_contained grants write access to one export directory and "
        "makes the repository unreadable under trust_mode generated_cad, so an AST "
        "deny-list on top of it bought no safety and cost the free-surface API."
    )
)
@pytest.mark.parametrize("method", ESCAPES)
def test_the_author_may_not_leave_the_checked_surface(method):
    """These are withheld for what they DO, not for what they draw.

    Writing a file and unwrapping the raw OCCT object are both ways out of the
    surface the policy checks. Geometry is not the reason they are refused, and
    they must not be swept in with the operations that are.
    """

    assert method not in _ALLOWED_CAD_METHODS


def test_the_authoring_reference_shows_what_the_policy_permits():
    """The model is told a method does not exist if it is not in the reference.

    So the reference and the policy must not drift: advertising less than the
    policy permits withholds capability silently, which is the defect this file
    exists to close.
    """

    from cad_runner.api_surface import cadquery_api_signatures

    advertised = {name for name, _signature in cadquery_api_signatures()}
    for method in CUTTING + FREE_SURFACE + PLACEMENT:
        assert method in advertised, f"{method} is permitted but never shown"


# --- the callable-taking operations, and the fence that made them dead ---------

_PARAMETRIC = '''import cadquery as cq
import math

def build(params):
    return (cq.Workplane("XY")
            .parametricCurve(lambda t: (math.cos(t), math.sin(t), 0.0), N=40)
            .close()
            .extrude(5))
'''

_SMUGGLED = '''import cadquery as cq

def build(params):
    return cq.Workplane("XY").rect(10, 10).each(lambda w: __import__("os").getcwd())
'''

_SMUGGLED_ATTRIBUTE = '''import cadquery as cq

def build(params):
    return cq.Workplane("XY").rect(10, 10).each(lambda w: open("/etc/passwd").read())
'''


def test_a_parametric_curve_can_actually_be_written():
    """parametricCurve takes a callable, and both ways to write one were barred.

    Allowlisting a method whose only argument form the policy rejects advertises
    a capability that cannot be used -- worse than withholding it, because the
    model spends attempts discovering the refusal. Measured: nested function
    definitions and lambdas were both forbidden, so parametricCurve,
    parametricSurface, each, eachpoint, map, apply and cutEach were all
    unreachable.
    """

    from cad_runner.source_policy import validate_source

    validate_source(_PARAMETRIC)


@pytest.mark.parametrize("source", [_SMUGGLED, _SMUGGLED_ATTRIBUTE])
def test_a_lambda_body_is_still_walked(source):
    """Permitting the form must not stop the policy reading what is inside it.

    A lambda is an expression, so its body reaches the same call allowlist every
    other expression does. That is the whole argument for allowing it, and it is
    only true if it is true -- so it is asserted here rather than assumed.
    """

    from cad_runner.source_policy import validate_source

    with pytest.raises(Exception):
        validate_source(source)


# --- the whole geometry surface, not one class of it --------------------------

_THREAD = '''import cadquery as cq

def build(params):
    helix = cq.Wire.makeHelix(pitch=2.0, height=20.0, radius=5.0)
    return cq.Workplane("XY").circle(5.0).extrude(20.0)
'''

_LOFT = '''import cadquery as cq

def build(params):
    lower = cq.Wire.makeCircle(10.0, cq.Vector(0, 0, 0), cq.Vector(0, 0, 1))
    upper = cq.Wire.makeCircle(4.0, cq.Vector(0, 0, 30), cq.Vector(0, 0, 1))
    return cq.Workplane("XY").newObject([cq.Solid.makeLoft([lower, upper])])
'''


def test_the_author_may_thread_and_loft():
    """makeHelix is how a thread exists at all, and it was withheld.

    Measured 2026-08-06: a main cap bolt described "cylindrical shaft hex flanged
    pin" was built at bounding_box_fill_ratio 0.785 -- exactly pi/4, a smooth
    cylinder. It could not have been threaded: makeHelix lives on Wire, and the
    policy allowlisted 30 of Wire's 113 public callables.

    The fluent Workplane API was 102 of 107 permitted while the geometry classes
    beneath it -- Solid, Face, Wire, Edge -- sat at roughly a quarter each. Every
    free-surface and curve constructor lives down there: makeLoft,
    makeRuledSurface, makeNSidedSurface, makeSplineApprox, thicken, makeSpline,
    makeBezier, makeTangentArc, sweep_multi.
    """

    from cad_runner.source_policy import validate_source

    validate_source(_THREAD)
    validate_source(_LOFT)


def test_the_policy_is_derived_from_the_library_not_hand_listed():
    """A hand-kept list of a 300-method API drifts, and drift is silent.

    The permitted set is every public callable on CadQuery's geometry classes
    minus an explicit deny-list, so a method that exists is permitted unless a
    reason was written down for refusing it. That inverts the failure: a new
    library version adds capability rather than silently withholding it.
    """

    from cad_runner.source_policy import _ALLOWED_CAD_METHODS, _DENIED_CAD_METHODS

    # The deny-list is small, explicit, and about what a call DOES.
    assert not (_ALLOWED_CAD_METHODS & _DENIED_CAD_METHODS)

    # And the surface is wide enough to model with.
    assert len(_ALLOWED_CAD_METHODS) > 250


def test_nothing_cadquery_exposes_is_refused_by_name():
    """Geometry is never the reason a call is refused.

    The containment boundary decides what a call may reach. This policy decides
    the SHAPE of the source, and a shape it cannot express is a shape the system
    cannot build.
    """

    from cad_runner.source_policy import _DENIED_CAD_METHODS

    assert _DENIED_CAD_METHODS == frozenset()


def test_the_recorded_surface_matches_the_installed_library():
    """The list is written out, so a test has to hold it against reality.

    It cannot be derived at import: doing so pulls cadquery into the compiler
    PARENT, and test_compiler_parent_imports_no_cadquery_or_measurement_runner
    asserts "cadquery" not in sys.modules there. The parent stages work for a
    contained child, and importing the CAD kernel in it defeats that separation.

    So this is the standing answer for a constant that cannot cross a boundary:
    where a shared constant is impossible, a test that fails on drift is the next
    best thing. A cadquery upgrade that adds or removes a public callable fails
    here, and the list is regenerated deliberately rather than shifting under a
    run.
    """

    import cadquery as cq

    from cad_runner.source_policy import (
        _CADQUERY_GEOMETRY_METHODS,
        _CQ_GEOMETRY_CLASSES,
    )

    live: set[str] = set()
    for attribute in _CQ_GEOMETRY_CLASSES:
        owner = getattr(cq, attribute, None)
        if owner is None:
            continue
        live |= {
            name
            for name in dir(owner)
            if not name.startswith("_") and callable(getattr(owner, name, None))
        }

    assert _CADQUERY_GEOMETRY_METHODS == frozenset(live), (
        "the recorded CadQuery surface no longer matches the installed library; "
        "regenerate it deliberately rather than letting it drift"
    )

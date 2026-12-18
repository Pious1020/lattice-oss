"""The API reference must be READ from the library, never described from memory."""

from cad_runner.api_surface import (
    cadquery_api_reference,
    cadquery_api_signatures,
    cadquery_keyword_arguments,
)


def test_the_signature_that_a_real_bench_part_died_on():
    """`extrude` has no `centered`; `box` does. Both facts, from the real library.

    Measured 2026-07-31, a bench part failed with
        Workplane.extrude() got an unexpected keyword argument 'centered'
    while the authoring guidance already prohibited that keyword IN PROSE and
    demonstrated `.box(..., centered=(True, True, False))` a hundred lines earlier.
    Generalising from one to the other is the natural inference; only the real
    signatures distinguish them.
    """

    keywords = {name: (accepted, arbitrary) for name, accepted, arbitrary in cadquery_keyword_arguments()}
    assert "extrude" in keywords, "extrude must resolve or the reference is useless"
    extrude_accepted, extrude_arbitrary = keywords["extrude"]
    assert "centered" not in extrude_accepted
    # Only meaningful because extrude takes no **kwargs -- otherwise absence would
    # prove nothing at all.
    assert extrude_arbitrary is False
    box_accepted, _ = keywords["box"]
    assert "centered" in box_accepted


def test_every_advertised_method_is_one_the_policy_permits():
    """The reference must not advertise a call the source policy would reject."""

    from cad_runner.source_policy import _ALLOWED_CAD_METHODS

    advertised = {name for name, _ in cadquery_api_signatures()}
    assert advertised, "no signatures resolved"
    assert advertised <= set(_ALLOWED_CAD_METHODS)


def test_signatures_are_read_not_guessed():
    """A name that cannot be resolved is ABSENT, never approximated.

    An approximate reference is worse than none: it would license a call that does
    not exist, which is the exact failure this module was built to prevent.
    """

    import inspect

    import cadquery as cq

    for name, rendered in cadquery_api_signatures():
        owner = getattr(cq.Workplane, name, None)
        if owner is None or not callable(owner):
            continue
        real = str(inspect.signature(owner))
        # `self` is stripped for readability; every other parameter must survive.
        for parameter in inspect.signature(owner).parameters:
            if parameter == "self":
                continue
            assert parameter in rendered, f"{name} lost parameter {parameter}"
        assert real.count("=") == rendered.count("="), f"{name} lost a default"


def test_the_reference_states_that_absence_means_nonexistence():
    """The block has to tell the author how to read it, or it is just noise."""

    reference = cadquery_api_reference()
    assert "does not exist" in reference
    assert "box" in reference and "extrude" in reference


def test_a_missing_library_degrades_quietly():
    """No cadquery must mean no reference, not a crash in the authoring path."""

    assert isinstance(cadquery_api_reference(), str)

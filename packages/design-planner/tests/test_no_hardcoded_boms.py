"""The planner must contain no hardcoded, domain-specific bill of materials.

Two regexes used to match "four-stroke engine" and turbojets and return a
pre-written BOM. They capped the product at two families and, worse, MASKED model
failures: when graph authoring failed the regex silently substituted an 11-part
BOM and the run looked successful. A measurement scored 1/4 for decomposition on
that basis.

These tests keep them out, and keep the retired list available as a coverage
floor rather than as an answer.
"""

from __future__ import annotations

import inspect
import re

from design_planner import universal_planner


def _planner_source() -> str:
    """Planner source with comments stripped.

    The removal is documented in prose that necessarily names the symbols it
    removed, so a raw substring search matches its own explanation.
    """

    return "\n".join(
        line.split("#", 1)[0] for line in inspect.getsource(universal_planner).splitlines()
    )


def test_no_engine_family_regexes_remain():
    source = _planner_source()
    for symbol in (
        "_FOUR_STROKE_ENGINE",
        "_TURBINE_ENGINE",
        "_four_stroke_bom",
        "_turbojet_bom",
        "_engine_bom",
        "_bom_proposal",
    ):
        assert symbol not in source, (
            f"{symbol} is back in the planner. A hardcoded BOM substitutes a "
            "plausible answer when the model fails, which hides the failure and "
            "corrupts any measurement taken through this path."
        )


def test_planner_names_no_engine_parts():
    """No part noun may appear in the planner.

    A planner that knows what a piston is cannot be shown to work on a request
    nobody anticipated, which is the entire claim.
    """

    code = _planner_source()
    for noun in (
        "poppet",
        "crankshaft",
        "camshaft",
        "flywheel",
        "crankcase",
        "turbojet",
        "compressor",
        "impeller",
    ):
        assert not re.search(noun, code, re.IGNORECASE), (
            f"the planner mentions {noun!r} outside a comment"
        )


def test_deterministic_fallback_is_domain_free():
    """Offline, every brief gets the same shape regardless of subject.

    The fallback is honest only if it does not pretend to know a domain. It
    returns one unnamed part, which is a visible admission rather than a
    fabricated BOM.
    """

    from design_planner.universal_planner import _deterministic_proposal

    engine = _deterministic_proposal("a single-cylinder four-stroke engine")
    turbine = _deterministic_proposal("a two-stage axial turbojet")
    desk = _deterministic_proposal("a desk")
    for proposal in (engine, turbine, desk):
        parts = [n for n in proposal.nodes if n.node_type == "part"]
        assert len(parts) == 1, "the offline fallback must not synthesise a BOM"
        assert parts[0].name == "Custom component"


def test_retired_boms_remain_available_as_a_coverage_floor():
    """The retired list is kept so the model can be held to it.

    If the model ever produces less than a regex could, that is a regression and
    a test should say so. This asserts the floor is still loadable and still
    describes the engine it always did.
    """

    from design_planner._retired_engine_boms import _four_stroke_bom

    bom = _four_stroke_bom()
    names = {component.name for component in bom.components}
    assert len(bom.components) == 11
    assert {"Piston", "Crankshaft", "Camshaft", "Flywheel"} <= names
    # And it demonstrably lacks what the model now produces, which is the point.
    assert not {"Top compression ring", "Wrist pin", "Connecting rod cap"} & names

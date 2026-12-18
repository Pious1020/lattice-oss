"""An assembly whose parts interpenetrate must not report success.

Measured 2026-08-05 on a retained run,
`bench-fleet-20260803/robot-arm/a-two-axis-robot-arm-with-20260802-171909/assembly.json:5-20`:

    part_nodes                 9
    parts_published            9
    parts_not_published        0
    publication_status_counts  {verified_for_stated_requirements: 9}
    verification_status_counts {pass: 9}
    assembly_verification       verified_wrong
    reason  "1 of 36 measured pairs share solid volume (worst 92858.4 mm^3)"

Every part published. The assembly is wrong. The run reports success.

The verdict is computed and then read by nobody. A search for `assembly_verification` outside
`make_assembly.py` returns 27 matches, all inside `make_assembly.py` itself: it is measured,
printed and serialised, and no caller consumes it. The CLI returns
`0 if outcome.authored == outcome.part_count and outcome.part_count else 1`, which asks only
whether every part was authored.

This is not a metrology gap. The interference measurement is exact -- `interference.py:280-301`
unions BREP common volumes from hash-frozen STEP bodies in a contained subprocess. The number is
right and nothing acts on it.

WHY THIS IS A STRENGTHENING, NOT A REGRESSION
---------------------------------------------
The run prompt names raising a publication count by weakening a check as the way to fake
progress. This moves the count the other way: a result that passes today will refuse tomorrow,
and it refuses for a stated, measured reason. A part that refuses with a named missing
measurement is worth more than one that publishes on a guess, and the same holds for an
assembly.

The three verdicts stay distinct, because they mean different things to whoever reads them:

    verified_correct   every pair measured, none share volume        -> success
    verified_wrong     a pair was measured and they DO interfere     -> NOT success
    not_attempted      something upstream was missing                -> NOT success

`not_attempted` is deliberately not a soft pass. Reporting "no interference found" when no
interference test ran is the exact false green this layer exists to prevent.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]


def _load():
    if "make_assembly" in sys.modules:
        return sys.modules["make_assembly"]
    spec = importlib.util.spec_from_file_location("make_assembly", _ROOT / "make_assembly.py")
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    sys.modules["make_assembly"] = module
    spec.loader.exec_module(module)
    return module


make_assembly = pytest.importorskip("cadquery") and _load()


def _outcome(verdict: str | None, *, authored: int = 9, part_count: int = 9):
    """`authored` is a computed property -- the count of parts whose `ok` is true -- so the
    fixture supplies real PartOutcome entries rather than trying to set it."""

    outcome = make_assembly.AssemblyOutcome(request="a two-axis robot arm", part_count=part_count)
    outcome.parts = [
        make_assembly.PartOutcome(
            key=f"node-{index}",
            name=f"Link {index}",
            brief="a link",
            ok=index < authored,
        )
        for index in range(part_count)
    ]
    if verdict is not None:
        outcome.assembly_verdict = {
            "assembly_verification": verdict,
            "assembly_verification_reason": (
                "1 of 36 measured pairs share solid volume (worst 92858.4 mm^3)"
                if verdict == "verified_wrong"
                else "all 36 pairs measured in one frame; none share any volume"
            ),
            "assemblability_verification": (
                "verified_correct" if verdict == "verified_correct" else "not_verifiable"
            ),
        }
    return outcome


def test_every_part_published_and_the_assembly_wrong_is_not_success() -> None:
    """The retained robot-arm case, exactly."""

    assert not make_assembly._assembly_succeeded(_outcome("verified_wrong")), (
        "an assembly with 9 of 9 parts published and one pair sharing 92858.4 mm^3 of solid "
        "volume reported success; the interference verdict is measured and then ignored"
    )


def test_a_clean_assembly_is_still_a_success() -> None:
    """THE NARROWNESS GUARD. If this breaks, the change refuses correct work."""

    assert make_assembly._assembly_succeeded(_outcome("verified_correct"))


def test_an_unattempted_verdict_is_not_a_soft_pass() -> None:
    """Reporting no interference when no test ran is the false green this layer prevents."""

    assert not make_assembly._assembly_succeeded(_outcome("not_attempted"))


def test_a_missing_verdict_is_not_a_success() -> None:
    """Absence of a verdict is absence of evidence, not evidence of correctness."""

    assert not make_assembly._assembly_succeeded(_outcome(None))


def test_an_unauthored_part_still_fails_regardless_of_the_verdict() -> None:
    """The pre-existing rule must survive: a partial set is a partial result."""

    assert not make_assembly._assembly_succeeded(
        _outcome("verified_correct", authored=8, part_count=9)
    )
    assert not make_assembly._assembly_succeeded(
        _outcome("verified_correct", authored=0, part_count=0)
    )


def test_a_single_part_assembly_needs_no_interference_verdict() -> None:
    """One part cannot interfere with anything, and `verify_assembly` is only invoked at two
    or more geometry-verified parts, so demanding a verdict here would refuse correct work for
    a reason that cannot exist."""

    assert make_assembly._assembly_succeeded(_outcome(None, authored=1, part_count=1))

"""Standing canaries at the claim-compiler boundary.

WHY THIS FILE EXISTS
The coverage classifier decides whether a part may claim full verification. On
2026-08-02 it was measured refusing every part in the system's history over three
numbers the host had written into its own brief and the verifier had already
measured and passed. That defect was invisible for the life of the project because
nothing asserted the classifier's behaviour on a brief the production allocator
actually emits.

These tests are the omission detector. They do not test a fix; they assert two
properties that must hold forever, in both directions:

  1. A brief carrying a HARD clause with no observer must NEVER classify clean.
     If it ever does, the claim compiler dropped an obligation, and the alarm fires
     here rather than in a published artifact.

  2. A brief carrying only clauses the host can settle must classify clean.
     If it ever stops doing so, some host-authored text has again become an
     obligation nothing can pay, and every part stops publishing.

Property 1 is the one that matters. A verifier that refuses everything is merely
useless; a verifier that quietly certifies an unmeasured claim is the failure this
whole system exists to prevent. Property 2 without property 1 is a rubber stamp.

The canary is deliberately independent of the component it guards: it calls the
classifier directly on literal strings, so a refactor of the allocator, the planner
or the publication gate cannot silently satisfy it.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from agent_orchestrator.cad_verification import (  # noqa: E402
    _unverified_artifact_quantitative_classes as coverage_classes,
)

# The exact shape `part_brief_with_envelope` emits. Kept as a literal rather than
# generated, so a change to the allocator shows up here as a failing canary instead
# of being absorbed silently.
_HOST_AUTHORED_BRIEF = (
    "rectangular block flat faces; material: 6061-T6 aluminium; machined; "
    "overall 50 x 50 x 715 mm."
)

# Each of these states a quantity the host cannot settle from geometry alone. Every
# one MUST raise a coverage class.
_UNSUPPORTED_HARD_CLAUSES = pytest.mark.parametrize(
    ("label", "brief"),
    [
        (
            "user-stated bore",
            "cylindrical ring bore; bore diameter 25 mm; material: 4140 steel; "
            "machined; overall 30 x 120 x 120 mm.",
        ),
        (
            "feature count",
            "cylindrical profile flat face; 32 teeth; material: 4140 steel; "
            "machined; overall 35 x 35 x 25 mm.",
        ),
        # The bare form above passes even when adjective support is removed entirely,
        # so on its own it is not a canary for the real failure. Adversarial review
        # 2026-08-02 demonstrated a false green that this file missed and only the
        # mutation matrix caught. These carry the burden here.
        (
            "feature count with an adjective",
            "cylindrical profile flat face; 32 involute teeth; material: 4140 steel; "
            "machined; overall 35 x 35 x 25 mm.",
        ),
        (
            "feature count with several adjectives",
            "cylindrical profile flat face; 32 hardened precision-ground full-depth "
            "involute teeth; material: 4140 steel; machined; overall 35 x 35 x 25 mm.",
        ),
        (
            "feature count with punctuation in its adjective",
            "rectangular plate flat faces; 8 counterbored/countersunk holes; "
            "material: 6061-T6 aluminium; milled; overall 80 x 40 x 6 mm.",
        ),
        (
            "worded quantity before a unit",
            "rectangular plate flat faces; cable length ten linear feet; material: "
            "6061-T6 aluminium; milled; overall 80 x 40 x 6 mm.",
        ),
        (
            "fastener size",
            "rectangular plate flat faces; M6 clearance holes; material: "
            "6061-T6 aluminium; milled; overall 80 x 40 x 6 mm.",
        ),
        (
            "worded quantity",
            "rectangular plate flat faces; eleven mounting holes; material: "
            "6061-T6 aluminium; milled; overall 80 x 40 x 6 mm.",
        ),
        (
            "angular quantity",
            "cylindrical profile flat face; 20 degrees pressure angle; material: "
            "4140 steel; machined; overall 35 x 35 x 25 mm.",
        ),
    ],
)


@_UNSUPPORTED_HARD_CLAUSES
def test_an_unsupported_hard_clause_never_classifies_clean(label: str, brief: str) -> None:
    """THE canary. A dropped obligation shows up here, not in a published part."""

    classes = coverage_classes(brief)
    assert classes, (
        f"{label}: this brief states a quantity no observer can settle, and the "
        f"classifier returned no coverage class. An obligation was dropped. "
        f"brief={brief!r}"
    )


def test_the_host_authored_brief_classifies_clean() -> None:
    """The other direction. Its failure means nothing publishes, ever.

    Every number in this brief is settled by the `overall_envelope` check. If this
    starts returning a class, some host-authored text has again become an obligation
    the host cannot pay -- which is exactly the defect measured on 2026-08-02, when
    the envelope was stated twice and the second copy went uncredited.
    """

    assert coverage_classes(_HOST_AUTHORED_BRIEF) == ()


def test_a_second_copy_of_the_envelope_is_still_caught() -> None:
    """Pin the specific historical defect so it cannot silently return.

    The classifier masks only the `overall A x B x C mm` span. A brief that also
    states the same envelope in the `A mm by B mm by C mm` form leaves three numbers
    unmasked. That is correct classifier behaviour -- the fix belongs in the brief,
    not here -- so this asserts the classifier still SEES it.

    If this ever passes clean, the masking widened, and widening it lets unrelated
    numbers mask each other. That is a silent false green.
    """

    duplicated = (
        "rectangular block flat faces, 50 mm by 50 mm by 715 mm; material: "
        "6061-T6 aluminium; machined; overall 50 x 50 x 715 mm."
    )
    assert coverage_classes(duplicated) == ("unit-bearing-scalar",)


def test_the_canary_can_fail() -> None:
    """A gate must be proven able to refuse.

    Three delivery criteria in this repo could not fail; one of them accepted
    '9999 failed, 1 passed'. This asserts the classifier distinguishes the two
    populations above rather than returning a constant, which is the only way the
    other tests in this file mean anything.
    """

    clean = coverage_classes(_HOST_AUTHORED_BRIEF)
    dirty = coverage_classes(
        "cylindrical ring bore; bore diameter 25 mm; material: 4140 steel; "
        "machined; overall 30 x 120 x 120 mm."
    )
    assert clean != dirty, (
        "the classifier returned the same verdict for a settleable brief and an "
        "unsettleable one; it is not discriminating and every other assertion here "
        "is vacuous"
    )

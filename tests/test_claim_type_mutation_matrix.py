"""Mutation matrix, tier 0: one row per CLAIM TYPE the compiler can emit.

WHY A MATRIX AND NOT A LIST OF CASES
Nine anti-cheat blocks in this repo's history prove the gate resists being talked
into a pass. Nothing proved it NOTICES a claim it cannot settle. Those are different
properties, and only the second one was ever missing: on 2026-08-02 a stated count
with a single adjective in front of its noun -- "32 involute teeth", "8 clearance
holes", "exactly eleven full-length main blades" -- raised no obligation at all, so
the host would have certified an unmeasured count as fully verified.

The rows are keyed to CLAIM TYPES rather than to part types on purpose. A part-typed
suite grows without bound and still leaves holes; a claim-typed one is closed against
what the compiler can actually emit.

CLOSURE RULE, and the point of the file: no claim type may enter production without a
row here. If a new coverage class is added to the classifier and no row exercises it,
`test_every_coverage_class_has_a_row` fails.

TIER 0 vs TIER 1
This is the claim-compiler tier: does a stated obligation get RAISED. It is
deterministic, fast, and belongs in the per-change lane.

Tier 1 -- mutate the construction program, rebuild, and require the METROLOGY to
refuse the mutant -- is the other half and is not here. It needs a part that
publishes end to end, which has never happened. Build it when the positive control
(P0.5) passes, not before: a geometry mutation test written against a gate that
refuses everything cannot distinguish a working gate from a broken one.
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

_SETTLED = (
    "rectangular block flat faces; material: 6061-T6 aluminium; machined; "
    "overall 50 x 50 x 715 mm."
)


def _with(clause: str) -> str:
    """Insert one clause into an otherwise fully settled brief.

    Holding the rest of the brief constant is what makes the verdict attributable:
    any class raised is raised BY the inserted clause and by nothing else.
    """

    head, _, tail = _SETTLED.partition("; ")
    return f"{head}; {clause}; {tail}"


# (claim type, clause, the coverage class it must raise)
_MUTATIONS = [
    ("scalar-dimension", "bore diameter 25 mm", "unit-bearing-scalar"),
    ("scalar-dimension-decimal", "web thickness 2.5 mm", "unit-bearing-scalar"),
    ("angular-quantity", "20 degrees pressure angle", "unit-bearing-scalar"),
    ("feature-count-bare", "32 teeth", "feature-or-body-count"),
    ("feature-count-adjective", "32 involute teeth", "feature-or-body-count"),
    ("feature-count-two-adjectives", "8 hardened clearance holes", "feature-or-body-count"),
    ("body-count", "3 solids", "feature-or-body-count"),
    ("metric-fastener", "M6 fasteners", "metric-fastener-size"),
    ("worded-count-bare", "eleven holes", "worded-quantity"),
    ("worded-count-adjective", "eleven mounting holes", "worded-quantity"),
    ("worded-count-hyphenated", "eleven full-length main blades", "worded-quantity"),
    # Added 2026-08-02 after adversarial review found each of these classifying clean
    # against the first adjective-span fix. Real briefs are written this way.
    (
        "count-four-adjectives",
        "32 hardened precision-ground full-depth involute teeth",
        "feature-or-body-count",
    ),
    ("count-slashed-adjective", "8 counterbored/countersunk holes", "feature-or-body-count"),
    ("count-apostrophe-adjective", "8 pilot's clearance holes", "feature-or-body-count"),
    ("count-fractional-adjective", "8 1/4-inch holes", "feature-or-body-count"),
    # The word-quantity branch bound units tightly while the countable-noun branch did
    # not. That asymmetry was itself a false green.
    ("worded-unit-adjective", "cable length ten linear feet", "worded-quantity"),
    ("worded-unit-adjective-inches", "travel six linear inches", "worded-quantity"),
]


@pytest.mark.parametrize(("claim_type", "clause", "expected_class"), _MUTATIONS)
def test_a_stated_claim_raises_its_class(
    claim_type: str, clause: str, expected_class: str
) -> None:
    """FALSE-ACCEPTANCE direction. A claim nothing can settle must be seen."""

    classes = coverage_classes(_with(clause))
    assert expected_class in classes, (
        f"{claim_type}: {clause!r} states a quantity no observer settles, and the "
        f"classifier raised {classes!r}. An unmeasured claim that raises nothing is "
        f"certified as verified -- a false green."
    )


@pytest.mark.parametrize(("claim_type", "clause", "expected_class"), _MUTATIONS)
def test_the_class_does_not_depend_on_the_magnitude(
    claim_type: str, clause: str, expected_class: str
) -> None:
    """A class is about KIND, not size. Changing the number must not change it.

    Guards a specific way this could rot: a threshold quietly appearing so that small
    counts stop raising an obligation while large ones still do.
    """

    # Rewrite the FIRST magnitude in the clause, whatever form it takes. An earlier
    # version searched for `" 32"` and `" 8"` with a leading space, but every clause
    # begins with its number, so no branch ever matched and the whole test returned
    # without asserting anything. Found by adversarial review 2026-08-02 -- a test
    # that silently asserts nothing is worse than no test, because it reads as
    # coverage. `_assert_ran` makes that failure mode impossible to repeat.
    substitutions = (
        ("eleven", "two"),
        ("M6", "M2"),
        ("32", "3"),
        ("25", "7"),
        ("2.5", "9.5"),
        ("20", "4"),
        ("8", "2"),
        ("3", "5"),
        ("six", "two"),
        ("ten", "two"),
    )
    _assert_ran = False
    for original, replacement in substitutions:
        if original not in clause:
            continue
        mutated = clause.replace(original, replacement, 1)
        assert expected_class in coverage_classes(_with(mutated)), (
            f"{claim_type}: {mutated!r} lost its obligation when only the magnitude "
            f"changed; a class is about kind, not size"
        )
        _assert_ran = True
        break
    assert _assert_ran, (
        f"{claim_type}: no magnitude substitution matched {clause!r}, so this test "
        f"asserted nothing. Add a substitution rather than leaving it silent."
    )


def test_the_settled_brief_raises_nothing() -> None:
    """FALSE-REJECTION direction. Without it the matrix passes trivially.

    A classifier that returns every class for every input satisfies every assertion
    above and is worthless.
    """

    assert coverage_classes(_SETTLED) == ()


def test_every_coverage_class_has_a_row() -> None:
    """THE CLOSURE RULE. A new class with no row is an untested obligation.

    Read from the classifier itself rather than restated here, so adding a class
    cannot silently skip its coverage. Two copies of this list is the bug class this
    repo keeps rediscovering.
    """

    import inspect
    import re

    from agent_orchestrator import cad_verification

    source = inspect.getsource(cad_verification._unverified_artifact_quantitative_classes)
    # Match any quoted label paired with a pattern, across single or double quotes and
    # across line breaks. An earlier version required a same-line, double-quoted tuple
    # starting `("` and containing `", _ARTIFACT`; a class reformatted onto two lines
    # or written with single quotes would silently vanish from `declared` while it
    # stayed non-empty, so the closure rule would pass while covering less. Found by
    # adversarial review 2026-08-02.
    declared = set(
        re.findall(r"""["']([a-z][a-z-]+)["']\s*,\s*_ARTIFACT_""", source, re.DOTALL)
    )
    assert len(declared) >= 4, (
        f"expected at least the four known coverage classes, parsed {sorted(declared)}. "
        f"If the classifier was reformatted, fix this parse rather than the assertion "
        f"-- a parse that silently reads fewer classes makes this rule vacuous."
    )

    covered = {expected for _label, _clause, expected in _MUTATIONS}
    missing = declared - covered
    assert not missing, (
        f"coverage classes with no mutation row: {sorted(missing)}. No claim type "
        f"may enter production without one -- otherwise the gate is untested for it."
    )

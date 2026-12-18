"""Two parts meant to meet, and two parts driven through each other, are different defects.

`verify_assembly` already says so in its own docstring:

    A colliding pair that shares a planned interface was SUPPOSED to meet, so an overlap
    means the two parts cannot meet cleanly as dimensioned; a colliding pair with no
    interface was never meant to touch, so an overlap means the poses put them through
    each other. Those point at different stages, and the list needed to tell them apart
    was being handed to this function and dropped.

The list is no longer dropped -- `planned_interface_pairs` is recorded on every verdict. It is
still not READ. A search outside tests finds only the builder at `make_assembly.py:386`, that
docstring, and the writer at `:439`. No consumer.

So the verdict states one number for two different problems. Measured on the retained bolted
flange joint, `asm3-20260805`:

    planned interfaces  6
    pairs measured     28
    overlaps           14   of which 3 are on a PLANNED interface and 11 are not
    reason             "14 of 28 measured pairs share solid volume (worst 11309.7 mm^3)"

Eleven pairs driven through each other and three that cannot meet as dimensioned, reported as
one figure. Those need different work: the eleven are a placement problem, the three are a
dimension or fit problem.

WHAT THIS DOES NOT DO
---------------------
It does not excuse a planned overlap. Two solids sharing volume is wrong whether or not they
were meant to touch: meeting means zero distance, not shared volume, and an intentional
interference fit would need a fit specification that this path does not have. The verdict stays
`verified_wrong` and the total stays the total. Only the reason gains the split, and the counts
are emitted as fields so a reader does not have to parse prose.

Emitted only when there ARE overlaps. Content addressing is load-bearing and an always-present
key would re-identify every stored assembly artifact.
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

_PLANNED = [["node-a", "node-b"], ["node-c", "node-d"]]


def _colliding(*pairs):
    return [
        {"pair": list(pair), "common_volume_mm3": 100.0 * (index + 1)}
        for index, pair in enumerate(pairs)
    ]


def test_it_counts_the_planned_and_the_accidental_apart() -> None:
    """The flange shape: some overlaps were meant to meet, most were not."""

    split = make_assembly._overlap_split(
        _colliding(("node-a", "node-b"), ("node-x", "node-y"), ("node-p", "node-q")),
        _PLANNED,
    )
    assert split == (1, 2), f"expected 1 planned and 2 accidental, got {split}"


def test_the_component_prefix_does_not_hide_a_planned_pair() -> None:
    """Measured pair ids carry a `cmp-` prefix that the planned list does not.

    A join that misses this reports every planned overlap as accidental, which is the
    silent-wrong-answer version of this defect rather than the missing-answer version.
    """

    split = make_assembly._overlap_split(
        _colliding(("cmp-node-a", "cmp-node-b")), _PLANNED
    )
    assert split == (1, 0), f"the cmp- prefix defeated the join, got {split}"


def test_order_within_a_pair_does_not_matter() -> None:
    """A planned pair is unordered; measuring b-then-a is the same interface."""

    assert make_assembly._overlap_split(_colliding(("node-b", "node-a")), _PLANNED) == (1, 0)


def test_no_planned_interfaces_makes_everything_accidental() -> None:
    assert make_assembly._overlap_split(_colliding(("node-a", "node-b")), []) == (0, 1)


def test_the_reason_names_both_numbers() -> None:
    """A reader must not have to join two lists by hand to learn which problem this is."""

    verdict = make_assembly._collision_verdict(
        _colliding(("node-a", "node-b"), ("node-x", "node-y")),
        pairs=10,
        planned=_PLANNED,
    )
    reason = verdict["assembly_verification_reason"]
    assert "2 of 10" in reason, reason
    assert "1" in reason and "planned" in reason.lower(), (
        f"the reason does not separate the planned overlap from the accidental one: {reason}"
    )
    assert verdict["interfering_pairs_planned"] == 1
    assert verdict["interfering_pairs_unplanned"] == 1


def test_a_clean_assembly_gains_no_extra_keys() -> None:
    """NARROWNESS. An always-present key re-identifies every stored artifact."""

    verdict = make_assembly._collision_verdict([], pairs=10, planned=_PLANNED)
    assert verdict["assembly_verification"] == "verified_correct"
    assert "interfering_pairs_planned" not in verdict
    assert "interfering_pairs_unplanned" not in verdict


def test_a_planned_overlap_is_still_wrong() -> None:
    """It is named, not excused. Meeting means zero distance, not shared volume."""

    verdict = make_assembly._collision_verdict(
        _colliding(("node-a", "node-b")), pairs=10, planned=_PLANNED
    )
    assert verdict["assembly_verification"] == "verified_wrong", (
        "a planned interface was treated as permission to interpenetrate"
    )

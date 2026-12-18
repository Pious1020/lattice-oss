"""The declared interfaces must survive into the artifact, not just their count.

Measured 2026-08-06 on a completed 207-piece V8. The retained assembly carries

    interface_nodes: 10
    part_nodes: 207

and zero interface records. The COUNT is kept; the joints are not. Searching the whole
artifact for anything shaped like one -- an `a`, a `b` and a relationship -- returns
nothing.

WHY THIS BLOCKS THE NEXT STEP. `solve_assembly` derives a pose by chaining transforms
through a mate graph and RAISES on a disconnected graph, so whether a run's joints form a
connected tree decides whether derivation is possible at all. With 10 declared joints over
31 designs it almost certainly does not -- but "almost certainly" is a guess, and the
artifact cannot settle it because the edges were dropped.

It was already proven that a mate derives correctly from measured geometry: eight cylinder
liners into eight block bores, 8 of 8 distinct, no model call. What is missing is knowing
WHICH parts are joined, and the run knows -- it just does not write it down.

Bounded on purpose. A large assembly can declare many joints and an unbounded list is an
unbounded artifact, so it is capped and says so, exactly as the interference pair list
already does.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from make_assembly import _declared_interface_record  # noqa: E402

INTERFACES = [
    {"name": "liner in block", "a": "block", "b": "liner-1", "relationship": "press_fit"},
    {"name": "cap to block", "a": "block", "b": "cap-1", "relationship": "bolted"},
    {"name": "rod on crank", "a": "crank", "b": "rod-1", "relationship": "journal"},
]


def test_each_declared_joint_survives_with_both_ends():
    """An edge without both endpoints is not an edge."""

    record = _declared_interface_record(INTERFACES)

    assert record["interface_count"] == 3
    joints = record["declared_interfaces"]
    assert len(joints) == 3
    assert {j["a"] for j in joints} == {"block", "crank"}
    assert {j["b"] for j in joints} == {"liner-1", "cap-1", "rod-1"}


def test_the_relationship_is_kept():
    """A press fit and a bolted joint are different mates, and the solver needs to know."""

    joints = _declared_interface_record(INTERFACES)["declared_interfaces"]

    assert {j["relationship"] for j in joints} == {"press_fit", "bolted", "journal"}


def test_a_run_with_no_declared_joint_says_so_rather_than_omitting_it():
    """Zero joints is the measurement that explains an unassemblable run.

    Silence here would read as "not recorded" when it means "nothing was declared", and
    those lead to opposite conclusions about why an assembly could not be derived.
    """

    record = _declared_interface_record([])

    assert record["interface_count"] == 0
    assert record["declared_interfaces"] == []


def test_the_list_is_bounded_and_announces_what_it_dropped():
    """An unbounded artifact is the reason the interference list is capped too."""

    many = [
        {"name": f"joint {i}", "a": f"part-{i}", "b": f"part-{i + 1}", "relationship": "bolted"}
        for i in range(400)
    ]

    record = _declared_interface_record(many)

    assert record["interface_count"] == 400
    assert 0 < len(record["declared_interfaces"]) <= 128
    assert record["declared_interfaces_truncated"] is True


@pytest.mark.parametrize(
    "bad",
    [
        [{"a": "only-one-end"}],
        [{"b": "only-one-end"}],
        ["not a mapping"],
        [{}],
    ],
)
def test_a_malformed_declaration_is_skipped_not_raised(bad):
    """This runs while writing the artifact, where raising loses a finished run."""

    record = _declared_interface_record(bad)

    assert record["declared_interfaces"] == []
    assert record["interface_count"] == len(bad)

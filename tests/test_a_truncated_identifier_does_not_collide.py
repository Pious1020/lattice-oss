"""Two different parts must not become one body.

Measured 2026-08-06, the enclosure run that finally reached the interference stage:

    placing parts in a common frame and measuring interference...
      not_attempted: AmbiguousInterferenceBody: body
      'body:pcb-mounting-boss-threaded-inser' has conflicting geometry, frame, or pose

    assembly verification: not_attempted

Read the id. It ends mid-word, at 32 characters, because `make_assembly` builds every
component identity by truncating:

    "id_a":            f"cmp-{_slug(left)[:32]}"
    "body_id_a":       f"body:{_slug(left)[:32]}"
    "source_frame_id_a": f"frm-part-{_slug(left)[:24]}"

`pcb-mounting-boss-threaded-inserts-1` through `-4` all truncate to
`pcb-mounting-boss-threaded-inser`. Four distinct occurrences, one body id, so the
runner was handed four different solids and poses under a single identity and
correctly refused it as ambiguous.

The truncation is not wrong on its own -- the runner requires bounded identifiers --
but a bounded identifier still has to be an IDENTIFIER. Cutting a name to a prefix
throws away exactly the part that distinguishes an occurrence, because the index is
at the end.

This costs the whole assembly, not one part: 17 of 17 solids verified, 12 published,
and the verdict was `not_attempted`. It also gets MORE likely as decomposition
improves, since occurrence suffixes are what quantity produces.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from make_assembly import _component_id, _body_id, _source_frame_id  # noqa: E402

COLLIDING = [
    "PCB Mounting Boss Threaded Inserts 1",
    "PCB Mounting Boss Threaded Inserts 2",
    "PCB Mounting Boss Threaded Inserts 3",
    "PCB Mounting Boss Threaded Inserts 4",
]


@pytest.mark.parametrize(
    "make", [_component_id, _body_id, _source_frame_id], ids=["cmp", "body", "frame"]
)
def test_occurrences_of_one_long_named_design_stay_distinct(make):
    """The measured case: four inserts that became one body."""

    ids = [make(name) for name in COLLIDING]

    assert len(set(ids)) == len(COLLIDING), (
        f"{len(COLLIDING)} parts produced {len(set(ids))} identities: {sorted(set(ids))}"
    )


@pytest.mark.parametrize(
    "make", [_component_id, _body_id, _source_frame_id], ids=["cmp", "body", "frame"]
)
def test_the_identifier_stays_bounded(make):
    """The runner rejects an unbounded id, so the fix cannot be 'stop truncating'."""

    longest = make("A" * 400)

    assert len(longest) <= 64
    assert longest.strip() == longest


@pytest.mark.parametrize(
    "make", [_component_id, _body_id, _source_frame_id], ids=["cmp", "body", "frame"]
)
def test_the_same_part_always_gets_the_same_identifier(make):
    """Ids are matched across pair lists and verdicts, so they must be stable."""

    assert make("Main Bearing Cap 3") == make("Main Bearing Cap 3")


def test_the_three_identifier_kinds_stay_in_their_own_namespaces():
    """`_planned_interface_declarations` strips a `cmp-` prefix to compare pairs, so a
    body id colliding with a component id would silently match the wrong thing."""

    name = "Main Bearing Cap 3"

    assert _component_id(name).startswith("cmp-")
    assert _body_id(name).startswith("body:")
    assert _source_frame_id(name).startswith("frm-part-")
    assert len({_component_id(name), _body_id(name), _source_frame_id(name)}) == 3


def test_short_names_are_left_readable():
    """A digest on every id would make every runner error unreadable.

    The ids appear verbatim in failures like the one that prompted this file, so a
    name that already fits must survive intact.
    """

    assert _body_id("Piston Body 4") == "body:piston-body-4"
    assert _component_id("Piston Body 4") == "cmp-piston-body-4"

"""Every interface naming a part built more than once was dropped, silently.

Measured 2026-08-07 on the unrestricted V8 engine run
`a-complete-v8-engine-built-to-20260807-014607`:

    200 part records, 37 distinct design nodes, 197/200 geometry verified
    interface_nodes:          22      <- the planner emitted these
    planned_interface_pairs:   3      <- this is what survived
    distinct part keys named in those 3 pairs: 4, all bare `node-XXXX` ids

The assembly verdict that run produced, `verified_correct`, is sound and nearly empty: the
parts do not intersect largely because almost nothing was declared to touch.

WHY 22 BECAME 3, and it has nothing to do with the model. A design node stating a quantity
is expanded by `_expanded_part_occurrences`, which gives EVERY occurrence a suffixed id --
`node-XXXX-01`, `node-XXXX-02` -- so no piece keeps the bare `node-XXXX`. Copies are then
re-keyed again by `_author_once_per_definition` to a slug of their name, e.g.
`main-bearing-shell-2`, which contains no node id at all.

Interfaces are declared at plan time against the BARE design-node id, and
`_interface_pairs` keeps a pair only when both endpoints are in the caller's key set --
which at `make_assembly.py:3225` is the set of PIECE keys. For any part built more than
once, no piece key can ever equal the bare node id, so the membership test fails and the
interface is dropped. Only interfaces between two singleton nodes survive. That is exactly
the 3 surviving pairs among 4 bare ids.

In a V8 almost every part is multi-instance -- eight pistons, sixteen valves, dozens of
bolts -- so almost every joint in the object vanished. The 17-part Geneva indexer kept 14
pairs because almost nothing there was duplicated.

The piece-to-design-node link already exists and nothing new needs recording: a singleton's
key IS the node id, a first occurrence's key is the node id plus a two-digit suffix, and a
copy carries `authored_from` pointing at that first occurrence.
"""

from __future__ import annotations

import make_assembly


class _Piece:
    def __init__(self, key: str, authored_from: str | None = None) -> None:
        self.key = key
        self.authored_from = authored_from


def _v8_like():
    """One singleton block, one crank, and a rod built four times."""

    return [
        _Piece("node-block"),
        _Piece("node-crank"),
        _Piece("node-rod-01"),
        _Piece("connecting-rod-2", authored_from="node-rod-01"),
        _Piece("connecting-rod-3", authored_from="node-rod-01"),
        _Piece("connecting-rod-4", authored_from="node-rod-01"),
    ]


def test_a_multi_instance_node_resolves_to_every_piece():
    """The defect: no piece key equals the bare node id, so the interface was dropped."""

    by_node = make_assembly._piece_keys_by_design_node(_v8_like())

    assert by_node["node-rod"] == [
        "node-rod-01",
        "connecting-rod-2",
        "connecting-rod-3",
        "connecting-rod-4",
    ]


def test_a_singleton_resolves_to_itself():
    """A part built once keeps the bare node id as its key and must not be rewritten."""

    by_node = make_assembly._piece_keys_by_design_node(_v8_like())

    assert by_node["node-block"] == ["node-block"]


def test_an_interface_to_a_repeated_part_becomes_one_pair_per_piece():
    """Four rods really do each touch the crank. Dropping all four is the bug."""

    pairs = make_assembly._expand_interface_to_pieces(
        {"name": "rod-journal", "a": "node-crank", "b": "node-rod", "relationship": "bearing"},
        make_assembly._piece_keys_by_design_node(_v8_like()),
    )

    assert [(item["a"], item["b"]) for item in pairs] == [
        ("node-crank", "node-rod-01"),
        ("node-crank", "connecting-rod-2"),
        ("node-crank", "connecting-rod-3"),
        ("node-crank", "connecting-rod-4"),
    ]


def test_the_relationship_and_name_survive_the_expansion():
    """`relationship` reached the model as 'unspecified' once already. Not again."""

    pairs = make_assembly._expand_interface_to_pieces(
        {"name": "rod-journal", "a": "node-crank", "b": "node-rod", "relationship": "bearing"},
        make_assembly._piece_keys_by_design_node(_v8_like()),
    )

    assert {item["relationship"] for item in pairs} == {"bearing"}
    assert {item["name"] for item in pairs} == {"rod-journal"}


def test_an_endpoint_with_no_piece_yields_nothing():
    """A relation to a part that was never built cannot constrain a placement."""

    pairs = make_assembly._expand_interface_to_pieces(
        {"name": "x", "a": "node-block", "b": "node-missing", "relationship": ""},
        make_assembly._piece_keys_by_design_node(_v8_like()),
    )

    assert pairs == []


def test_a_piece_is_never_paired_with_itself():
    """A self-pair is refused downstream and costs the whole batch its verdict."""

    pairs = make_assembly._expand_interface_to_pieces(
        {"name": "x", "a": "node-rod", "b": "node-rod", "relationship": ""},
        make_assembly._piece_keys_by_design_node(_v8_like()),
    )

    assert all(item["a"] != item["b"] for item in pairs)

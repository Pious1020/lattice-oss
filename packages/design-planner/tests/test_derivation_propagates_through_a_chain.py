"""A pose derived from geometry must be able to anchor the next one.

Measured 2026-08-06 on the unseen Geneva indexer, run 10, which was the first run where
every part carried a declared joint:

    parts 17, declared pairs 14
    connected components: 7   sizes [11, 1, 1, 1, 1, 1, 1]

So the mate graph is NOT a tree over the assembly. `assembly_graph.solve_assembly` requires
one -- it raises "unplaceable components (no mate chain to root)" -- and would refuse this
input entirely. Deriving every pose is therefore not available, and saying otherwise was
wrong when I said it.

WHAT IS AVAILABLE is the eleven-part component. Inside it a chain exists: shaft anchors hub,
hub anchors disc, disc anchors the next thing. `_apply_derived_mates` walks the mate list
ONCE, so whether that chain propagates depends on the order `derive_mates` happened to
return -- a mate whose anchor is derived LATER in the same pass is skipped as "anchor has no
pose" and never revisited.

A fixed-point loop removes the ordering dependency: keep passing over the unapplied mates
until a pass places nothing new. Same first-mate-wins rule, same checks on extras, same
refusal to move a body twice. Only the reachability changes, and it changes from "whatever
the sort produced" to "everything the declared joints actually connect".

THE MODEL STILL PLACES THE ROOTS. Seven components need seven anchors and nothing in the
geometry says where a component belongs relative to another. The proposal keeps that job,
which is the part it can do; the chain inside a component is arithmetic, which is the part it
cannot.
"""

from __future__ import annotations

import make_assembly

POSE = {"translation_mm": [0.0, 0.0, 0.0], "rotation_quat": [1.0, 0.0, 0.0, 0.0]}


def _part(key, diameter, centre=(0.0, 0.0, 0.0)):
    return {
        "key": key,
        "mating_features": [
            {
                "kind": "bore",
                "axis": [0.0, 0.0, 1.0],
                "center_mm": list(centre),
                "diameter_mm": float(diameter),
            }
        ],
    }


def _chain_needing_two_passes():
    """a -> b -> c, with the mates ordered so a single pass cannot reach c.

    Only `a` is posed. The b->c mate is listed FIRST, so a one-pass walk sees b unposed,
    skips it, then places b from a and never returns.
    """

    parts = [
        _part("a", 15.0),
        _part("b", 15.0, centre=(0.0, 0.0, 5.0)),
        _part("c", 15.0, centre=(0.0, 0.0, 9.0)),
    ]
    interfaces = [{"a": "b", "b": "c"}, {"a": "a", "b": "b"}]
    return {"a": dict(POSE)}, parts, interfaces


def test_a_pose_derived_this_pass_anchors_the_next():
    """The defect: reachability depended on the order the mates were returned in."""

    _poses, derived, _skipped = make_assembly._apply_derived_mates(
        *_chain_needing_two_passes()
    )

    assert set(derived) == {"b", "c"}, derived


def test_the_chained_pose_is_actually_written():
    """A key in `derived` that is not in the poses would be a lie about the placement."""

    poses, _derived, _skipped = make_assembly._apply_derived_mates(
        *_chain_needing_two_passes()
    )

    assert "c" in poses


def test_a_body_is_still_placed_only_once():
    """First-mate-wins must survive the extra passes, or the loop reintroduces overwrites."""

    parts = [_part("shaft", 15.0), _part("pin", 15.0), _part("hub", 15.0)]
    interfaces = [{"a": "shaft", "b": "hub"}, {"a": "pin", "b": "hub"}]
    poses = {"shaft": dict(POSE), "pin": dict(POSE)}

    _updated, derived, _skipped = make_assembly._apply_derived_mates(
        poses, parts, interfaces
    )

    assert derived == ["hub"]


def test_an_unreachable_component_is_left_alone():
    """Six of run 10's components were single parts with no chain to anything."""

    parts = [_part("a", 15.0), _part("b", 15.0), _part("lonely", 8.0)]
    poses = {"a": dict(POSE)}

    _updated, derived, _skipped = make_assembly._apply_derived_mates(
        poses, parts, [{"a": "a", "b": "b"}]
    )

    assert "lonely" not in derived


def test_it_terminates_on_a_cycle():
    """A declared cycle must not spin: a -> b, b -> a."""

    parts = [_part("a", 15.0), _part("b", 15.0, centre=(0.0, 0.0, 4.0))]
    poses = {"a": dict(POSE)}

    _updated, derived, _skipped = make_assembly._apply_derived_mates(
        poses, parts, [{"a": "a", "b": "b"}, {"a": "b", "b": "a"}]
    )

    assert derived == ["b"]

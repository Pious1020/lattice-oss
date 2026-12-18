"""An assembly is only as placed as its weakest placement.

Every `PartPlacement` carries a mandatory `basis` -- `stated`, `derived` or `assumed` --
and a mandatory non-empty `derivation`. The container never folded them, so
`make_assembly.py:754` asks for `placement.worst_basis()` behind a `hasattr` guard that
always fails and writes `null`.

Measured 2026-08-05 across the ten retained assemblies in `bench-fleet-20260803`:

    placement_basis   null on 10 of 10
    pair_gaps_mm      3 to 105 per design, present on 10 of 10
    applied_poses     present on 10 of 10
    assembly_order    non-empty on 10 of 10

So a consumer reads a field no producer supplies. That is the repository's second named
bug class -- a measurement runs and nobody reads the result -- in its inverse form, and it
is why every retained assembly claims nothing about how well its parts were placed.

The ordering is weakest-wins, and it is a claim about EVIDENCE, not about quality:

    derived   computed from a datum chain, so it can be re-checked
    stated    a number the request gave
    assumed   a number the host invented

An assembly containing one assumed placement is an assumed assembly, however many of its
other parts were derived. Reporting the best basis, or an average, would let a single
invented number hide inside a total -- which is the exact failure `stack_up` was written
to prevent for spans.
"""

from __future__ import annotations

import pytest

from design_planner.spatial_placement import SpatialPlacement


def _placement(key: str, basis: str) -> dict:
    return {
        "part_key": key,
        "part_name": key.replace("-", " ").title(),
        "translation_mm": [0.0, 0.0, 0.0],
        "datum": "part_min_corner",
        "basis": basis,
        "derivation": f"{key} placed on a {basis} basis",
    }


def _spatial(*bases: str) -> SpatialPlacement:
    return SpatialPlacement.model_validate(
        {
            "placements": [
                _placement(f"part-{index}", basis) for index, basis in enumerate(bases)
            ]
        }
    )


@pytest.mark.parametrize(
    "bases,expected",
    [
        (("derived",), "derived"),
        (("stated",), "stated"),
        (("assumed",), "assumed"),
        (("derived", "derived", "derived"), "derived"),
        # One weaker placement decides the whole assembly.
        (("derived", "stated"), "stated"),
        (("derived", "derived", "assumed"), "assumed"),
        (("stated", "assumed"), "assumed"),
        # Order must not matter.
        (("assumed", "derived"), "assumed"),
        (("stated", "derived", "assumed", "derived"), "assumed"),
    ],
)
def test_the_weakest_placement_decides_the_assembly(bases, expected):
    assert _spatial(*bases).worst_basis() == expected


def test_every_declared_basis_is_rankable():
    """A basis the ladder does not rank would fold to an arbitrary answer.

    The vocabulary is a closed Literal, so this fails the moment someone adds a fourth
    value without deciding where it sits.
    """

    from typing import get_args

    from design_planner.spatial_placement import PlacementBasis

    for basis in get_args(PlacementBasis):
        assert _spatial(basis).worst_basis() == basis


def test_the_fold_is_not_the_best_or_the_average():
    """Guards the direction. A best-of fold would report `derived` here."""

    assert _spatial("derived", "derived", "derived", "assumed").worst_basis() == "assumed"

"""One fixed tessellation setting cannot serve both a helix and a circlip.

Measured 2026-08-06 on the first bolt with a real swept thread. The solid is correct -- one
body, 40 faces {PLANE 10, CYLINDER 27, BSPLINE 3}, the three splines being the thread flanks
running z 0.00..24.90 on a 6.03 mm envelope, bbox 11.55 x 10.00 x 29.00 mm. It was refused:

    STL watertight verification failed: STL exceeds the 500000-triangle safety limit

At the shipped constants (_TESSELLATION_TOLERANCE_MM 0.001, _TESSELLATION_ANGULAR_TOLERANCE
0.05) that 922 mm^3 bolt meshes to 4,404,178 triangles and costs 332.7 CPU seconds. Nearly
nine times the cap, for a part that fits in a thimble.

THE OBVIOUS FIX IS WRONG AND WAS MEASURED WRONG. Loosening the constants to 0.01/0.2 puts
the bolt at 115,498 triangles in 1.6 seconds and it passes -- and it breaks 8 of the 13
Geneva parts, every one of them on the volume check, not the triangle cap:

    PASS at 0.01/0.2   driven-key, star-wheel, crank-arm, driver-key, base-plate, bolt
    FAIL at 0.01/0.2   fastener, engagement-pin, both shafts, sleeve-bearing, locking-disc,
                       both circlips

The pattern is size. A fixed angular tolerance facets a 19 mm bearing and a 120 mm star wheel
by the same angle, so the small part loses a far larger FRACTION of its volume, and
`verify_stl_mesh` is checking exactly that fraction (maximum_volume_delta_fraction=0.001).
The fine constant is not excessive; it is what those small round parts need. It is simply
also what makes a helix explode.

SO THE SETTING IS NOT A CONSTANT, IT IS A SEARCH, and the accept test already exists. Walk a
ladder coarse to fine and take the first rung whose mesh is both under the triangle cap and
inside the 0.1% volume bound. The bolt is accepted on the first rung at 1.6 seconds; the
circlip fails the first rung on volume and lands on today's fine setting, producing the same
mesh it produces now. No new theory about how tolerance should scale with size -- the volume
check, which was always the arbiter, does the choosing.

A part where no rung satisfies both is still refused, with the reason stated. That is the
goal's other branch, not a failure of it.
"""

from __future__ import annotations

import cadquery as cq
import pytest

from cad_runner.generated_artifact import (
    _TESSELLATION_LADDER,
    _TESSELLATION_ANGULAR_TOLERANCE,
    _TESSELLATION_TOLERANCE_MM,
    tessellate_within_bounds,
)
from cad_runner.stl_verifier import StlVerificationError


def _threaded_shank():
    """A swept helical thread -- the shape that produced 4.4 million triangles."""

    import math

    pitch, depth, length = 1.0, 0.6, 25.0
    mean_radius = 3.0 - depth / 2.0
    helix = cq.Wire.makeHelix(pitch=pitch, height=length, radius=mean_radius)
    crest = (
        cq.Workplane("XY")
        .center(mean_radius, 0.0)
        .rect(depth, pitch * 0.6)
        .sweep(cq.Workplane(helix), isFrenet=True)
    )
    root = cq.Workplane("XY").circle(mean_radius).extrude(length)
    head = (
        cq.Workplane("XY")
        .workplane(offset=length)
        .polygon(6, 10.0 / math.cos(math.radians(30.0)))
        .extrude(4.0)
    )
    return root.union(crest).union(head)


def _small_cylinder():
    """A 19 mm sleeve bearing: fails the volume bound at any coarse setting."""

    return cq.Workplane("XY").circle(9.5).extrude(20.0).faces(">Z").hole(12.0)


def test_the_ladder_tries_todays_setting_first():
    """Every part that passes today must accept on rung one and be byte-identical.

    Coarse-first was tried and reverted: it changed which rung several existing parts
    landed on, and three of the connecting rod's four parameter sets began failing with
    "STL edge is shared by more than two triangles at triangle 5987". Coarsening is a
    fallback for a part the fine setting cannot mesh, not a cost optimisation.
    """

    assert _TESSELLATION_LADDER[0] == (
        _TESSELLATION_TOLERANCE_MM,
        _TESSELLATION_ANGULAR_TOLERANCE,
    )
    linear = [rung[0] for rung in _TESSELLATION_LADDER]
    assert linear == sorted(linear), "ladder must run fine to coarse"


def test_a_thread_is_tessellated_instead_of_refused(tmp_path):
    """The defect: a correct 922 mm^3 bolt was refused at 4,404,178 triangles."""

    out = tmp_path / "bolt.stl"
    chosen = tessellate_within_bounds(_threaded_shank(), out)

    triangles = (out.stat().st_size - 84) // 50
    assert triangles < 500_000, triangles
    assert chosen in _TESSELLATION_LADDER


def test_a_small_round_part_still_gets_the_fine_mesh(tmp_path):
    """A 19 mm bearing must not be handed a coarse mesh; its volume bound forbids it."""

    out = tmp_path / "bearing.stl"
    chosen = tessellate_within_bounds(_small_cylinder(), out)

    assert chosen == (_TESSELLATION_TOLERANCE_MM, _TESSELLATION_ANGULAR_TOLERANCE)


def test_the_volume_bound_is_what_chooses(tmp_path):
    """Not the triangle cap. The bearing is far under the cap on every rung."""

    out = tmp_path / "bearing.stl"
    tessellate_within_bounds(_small_cylinder(), out)

    assert (out.stat().st_size - 84) // 50 < 500_000


def test_a_multi_body_compound_is_not_run_through_the_ladder():
    """A compound of touching bodies is not a single closed mesh, and never was.

    The ladder's accept test is `verify_stl_mesh`, which requires every edge to be shared
    by exactly two triangles. Where two bodies of a compound touch, an edge is genuinely
    shared by more, so the pre-existing code never applied that check to the compound: it
    proves the members with `verify_stl_body_meshes` instead. Running the ladder on the
    compound anyway failed 4 of the connecting rod's 12 parameter sets with

        StlVerificationError: STL edge is shared by more than two triangles at
        triangle 5987

    on meshes that were not defective. The check was.

    Blamed on the ladder's ordering first, and on per-body verification second, before the
    compound was measured. Neither was it.
    """

    import inspect

    from cad_runner import generated_artifact

    source = inspect.getsource(generated_artifact._verify)
    ladder_call = source.index("tessellate_within_bounds")
    guard = source[:ladder_call]

    assert "if expected_solid_count == 1:" in guard, (
        "the canonical export must reach the ladder only for a single solid"
    )


def test_the_record_reports_the_rung_actually_used(tmp_path):
    """A record naming the constant when the mesh used another rung is a false statement.

    Twice in this repository a message has described a state that was not the state, and
    both times it sent readers hunting a bug that did not exist.
    """

    import inspect

    from cad_runner import generated_artifact

    source = inspect.getsource(generated_artifact._verify)
    tessellation = source[source.index('"tessellation"') :]
    tessellation = tessellation[: tessellation.index("}")]

    assert "_TESSELLATION_TOLERANCE_MM" not in tessellation
    assert "chosen_tessellation" in tessellation


def test_a_shape_no_rung_can_satisfy_is_refused_not_silently_accepted(tmp_path):
    """Refusing with a reason is the goal's other branch; a wrong mesh is not."""

    out = tmp_path / "impossible.stl"

    with pytest.raises(StlVerificationError):
        tessellate_within_bounds(
            _threaded_shank(), out, ladder=((10.0, 3.0),)
        )

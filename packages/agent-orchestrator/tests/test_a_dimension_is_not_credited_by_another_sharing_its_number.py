"""Two different dimensions that happen to share a number are two facts, not one.

Measured 2026-08-05 on an unseen brief, through the live production path:

    "a threaded standoff: a hexagonal bar 12 mm across flats and 30 mm long with a 5 mm
     through bore, overall 12 x 12 x 30 mm, turned from 303 stainless steel"

It published `publication_status: verified_for_stated_requirements` and `verdict: PASS`.
That claim is false. The produced solid measures, from its own `part_ir.json`:

    volume_mm3        2650.95
    bounding_box_mm   12.0 x 12.0 x 30.0
    face_count        9      planar_face_count 8      edge_count 21    vertex_count 14

Nine faces is a hexagonal prism with one cylindrical bore, so the shape is right. The
across-flats dimension is not. Reproducing the generated source's own hexagon:

    vertices (6.0, 0.0) (3.0, 6.0) (-3.0, 6.0) (-6.0, 0.0) (-3.0, -6.0) (3.0, -6.0)
    flat pair 1  10.733 mm
    flat pair 2  12.000 mm
    flat pair 3  10.733 mm

Two of the three opposite-face pairs measure 10.733 mm against a stated 12 mm. A true
12 mm across-flats regular hexagon spans 13.856 mm across corners, so it CANNOT fit a
12 x 12 envelope -- the brief's two dimensional statements are mutually unsatisfiable, and
the authoring model silently resolved the conflict by honouring the envelope and stretching
the hexagon. Nothing recorded that it had done so.

WHY THE GATE MISSED IT, measured on the coverage object directly:

    baseline residual   'a hexagonal bar    mm across flats and    mm long with a 5 mm
                         through bore,          x    x    mm, turned from 303'
      unverified_requirements -> ('unit-bearing-scalar', 'feature-or-body-count')

    with the bore proven
      unverified_requirements -> ()

The envelope is credited from structured parameters, and that credit masks EVERY
occurrence of 12 and 30 in the brief -- including the 12 that belongs to "across flats",
which the envelope does not measure. Once the bore's 5 is also proven, no digits remain,
and the residual classifier is number-driven:

    unverified_artifact_quantitative_requirement_fragment(
        "a hexagonal bar    mm across flats and    mm long with     mm") -> ()

So the words "across flats" survive in the residual naming a constraint nothing measured,
and coverage is nonetheless reported complete. Proving the bore is what cleared the
across-flats claim.

This is the repo's signature defect -- one fact used as though it were two different
facts -- inverted: two facts collapsed into one because they share a value. It is also
the worse half of the goal criterion. A missing measurement that publishes as
`preliminary` is honest. This publishes `verified_for_stated_requirements` over a
dimension that is measurably wrong.

WHAT THIS TEST DOES NOT ASSERT
------------------------------
It does not require an across-flats measurement to exist. There is none in the 35-entry
catalogue, and inventing one is a separate and larger job. The honest outcome available
today is a REFUSAL -- the claim is named as unsettled and the part publishes as
preliminary. That is what is pinned here.

It also does not touch the masking of a genuinely multi-number phrase. The comment at
`generated_cad.py:10064-10090` records that masking one axis of a stated envelope makes
its siblings resurface as loose scalars, and that a proven measurement must therefore only
ever CLEAR claims. That fence stays: `test_a_proven_measurement_only_clears` and the
intersection at `:10091` must keep passing.
"""

from __future__ import annotations

import math

import pytest

pytest.importorskip("cadquery")

from dataclasses import replace  # noqa: E402

from agent_orchestrator.cad_verification import (  # noqa: E402
    unverified_artifact_quantitative_requirement_fragment,
)
from agent_orchestrator.generated_cad import _QuantitativeClaimCoverage  # noqa: E402

STANDOFF_BRIEF = (
    "a threaded standoff: a hexagonal bar 12 mm across flats and 30 mm long with a "
    "5 mm through bore, overall 12 x 12 x 30 mm, turned from 303 stainless steel"
)


def _coverage_with_bore_proven() -> _QuantitativeClaimCoverage:
    """The state the live run reached: envelope credited, bore measured and proven."""

    coverage = _QuantitativeClaimCoverage.available_for_brief(STANDOFF_BRIEF)
    proven = (
        (
            coverage._semantic_tokens(
                "a 5 mm through bore",
                "largest_hole_diameter",
                "scalar",
                "scalar_measurements.largest_hole_diameter_mm",
            ),
            coverage._numeric_values(5.0),
            None,
        ),
    )
    return replace(coverage, proven_measurement_facts=proven)


def test_the_stated_geometry_is_actually_unsatisfiable() -> None:
    """GROUNDING. This is why the missed claim matters rather than being pedantic.

    If a 12 mm across-flats hexagon fitted a 12 x 12 envelope there would be no conflict
    to report. It does not, so honouring the envelope necessarily violates the flats.
    """

    across_corners = 12.0 * 2.0 / math.sqrt(3.0)
    assert across_corners == pytest.approx(13.856, abs=0.001)
    assert across_corners > 12.0, (
        "a 12 mm across-flats regular hexagon must not fit a 12 mm envelope, or this "
        "brief states no conflict at all"
    )


def test_proving_the_bore_does_not_clear_the_across_flats_claim() -> None:
    """THE DEFECT. Measured: this returns () today, so the part publishes as verified."""

    coverage = _coverage_with_bore_proven()
    assert coverage.unverified_requirements(STANDOFF_BRIEF), (
        "coverage reports the brief fully settled, but nothing measured 'across flats'. "
        "Proving the 5 mm bore consumed the last unmasked digit and the residual "
        "classifier reads a number-free residual as covered, so a dimension the part "
        "gets measurably wrong (10.733 mm against a stated 12 mm) publishes as "
        "verified_for_stated_requirements"
    )


def test_the_classifier_stays_number_driven() -> None:
    """NOT A DEFECT, AND DELIBERATELY NOT FIXED. Pinned so the choice is visible.

    A residual naming "across flats" with its digits masked reports nothing unverified.
    A second layer that recognised dimension PHRASES would catch that, and it is not
    being built: it needs a vocabulary of dimension words, which is the semantics this
    repo forbids, and it would be a second copy of the fact "what counts as a stated
    dimension".

    The fix instead lives where the mistake is -- the credit's scope. With the number no
    longer masked, no number-free residual of this shape is ever produced. If one is ever
    observed in a real run, THAT is the event that would justify the second layer.
    """

    residual = "a hexagonal bar    mm across flats and    mm long with     mm through bore"
    assert unverified_artifact_quantitative_requirement_fragment(residual) == ()


def test_the_envelope_credit_does_not_reach_a_different_dimension() -> None:
    """NARROWNESS, and the root cause stated on its own.

    The envelope measures the bounding box. It does not measure across-flats. Crediting
    it must not consume a digit belonging to a dimension it never measured.
    """

    coverage = _QuantitativeClaimCoverage.available_for_brief(STANDOFF_BRIEF)
    masked, _covered = coverage._masked_brief(STANDOFF_BRIEF)
    flats_clause = masked[masked.find("hexagonal") : masked.find("across flats")]
    assert any(character.isdigit() for character in flats_clause), (
        f"the across-flats number was masked by a measurement of a different "
        f"dimension; clause reads {flats_clause!r}"
    )


def test_a_brief_with_no_conflicting_dimension_still_publishes() -> None:
    """THE FENCE. A fix must not make every part preliminary.

    The pillow block states only an envelope and hole sizes -- no second dimension
    sharing a value with something unmeasured. Its residual must behave exactly as it
    does today, or the fix has bought honesty by refusing everything.
    """

    pillow = (
        "a pillow block bearing housing: a rectangular base 90 x 40 x 16 mm with a "
        "25 mm bore through a raised central boss and four 6 mm mounting holes, "
        "overall 90 x 40 x 46 mm, milled from 1045 carbon steel"
    )
    coverage = _QuantitativeClaimCoverage.available_for_brief(pillow)
    masked, _covered = coverage._masked_brief(pillow)
    assert "90" in masked or "40" in masked or "16" in masked, (
        "the pillow brief's own dimensions were wholly consumed, which would mean the "
        "envelope credit is masking every number regardless of what it measures"
    )

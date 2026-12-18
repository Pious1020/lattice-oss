"""Model-authored TYPED requirements, host-enforced by measurement.

This replaces the string-matching layer that decided what a brief was claiming.
That layer had three defects, each a consequence of doing text processing where
engineering was needed, and all three measured on 2026-07-29/30:

  1. Every WORD of every clause was routed against a closed 100-term geometry
     allowlist. `x` and `by` -- the dimension separators the mandated envelope
     format REQUIRES -- were unverifiable claims. So were `the`, `a`, `is`.
  2. `shall`, the normative verb of every ISO/IEEE requirement ever written, was
     matched as behavioural wording. The planner writes "The plate shall have a
     length of 600 mm", so EVERY requirement was behavioural and nothing published.
  3. Only the literal `overall N x M x K mm` form could be bound to a measurement.
     The planner's prose restatement of the same number could not, so the brief was
     bindable and the requirement derived from it was not.

Patching those regexes would have preserved the architecture that produced them,
and the allowlist is itself a hardcoded product family: it is why `board` and
`prismatic` fail while `impeller` and `volute` pass -- it was grown from the two
engine families the product was said to be limited to.

## The design

The MODEL states what each requirement is, in a typed form. The HOST does not
classify language at all; it binds each requirement to a real measurement and
compares. There is no vocabulary, no pattern list, and no per-domain casing:
``{kind: overall_dimension, axis: x, value: 600, unit: mm}`` binds identically on a
piston, a turbine shroud, and a humanoid hip joint.

## Why the model cannot cheat

A model could declare everything trivially verifiable. It gains nothing: the host
must actually FIND a measurement for the stated kind and compare the value. A
requirement typed `overall_dimension` is checked against the measured bounding box;
if the number disagrees the requirement is `verified_wrong`. A kind the host has no
measurement for is `not_verifiable` with the missing measurement NAMED -- which is
the same fail-closed outcome as before, but for a stated reason instead of because
a word was absent from a list.

So honesty is enforced by measurement, not by vocabulary. That is the whole point.

## What is deliberately unchanged

Materials, processes, treatments and behaviour remain unverifiable from geometry
and are recorded as declared-not-proven. That was always correct. Nothing here
lets an unproven claim count as proven.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, model_validator

# ---------------------------------------------------------------------------
# THE MEASUREMENT CATALOGUE
#
# What the host can actually measure on a produced solid, published so the MODEL
# can choose which measurement proves each requirement.
#
# This is a list of CAPABILITIES, not a vocabulary of words. The distinction is
# the whole reason the previous layer failed: a 100-term list of geometry NOUNS
# decides what language is acceptable, and it is a hardcoded product family. A list
# of measurements the host demonstrably performs decides only what the host can
# prove, and it is honest by construction -- a test asserts every entry here
# resolves against a real artifact, so the catalogue cannot claim a capability the
# code does not have.
#
# Adding a measurement is how the system grows. Nothing about a piston, a turbine
# or a robot appears here or ever needs to.
# ---------------------------------------------------------------------------


# Whether a measurement exists for EVERY part or only for parts with a particular
# feature. This is the difference between two things that look identical downstream
# and mean opposite things:
#
#   an `always` measurement that is absent  -> the host failed to measure it. BLOCK.
#   a `conditional` one whose feature is absent -> the requirement does not APPLY to
#                                                  this part. Record it; do not block.
#
# Without the distinction, every conditional measurement is a trap: nominating one for
# a part that lacks the feature creates a requirement that can never be satisfied, and
# the refusal reads as a host defect. Measured 2026-07-31: stating a minimum-wall
# requirement refused a wrist pin, two valves and a connecting rod -- solid parts, with
# no wall to measure -- and dropped publication from 6/7 to 4/10.
Availability = Literal["always", "conditional"]


class Measurement(BaseModel):
    """One thing the host can measure, and where its value comes from."""

    name: str
    path: str
    unit: Literal["mm", "mm2", "mm3", "count", "deg", "ratio", "boolean"]
    description: str
    availability: Availability = "always"
    # What must be true of a part for this measurement to exist. Required for a
    # conditional measurement and forbidden for an unconditional one, so "why is this
    # missing?" is answerable from the catalogue rather than from the metrology source.
    precondition: str = ""
    # The precondition made CHECKABLE: an always-available measurement and the minimum
    # value of it this measurement needs.
    #
    # Prose alone is not enough, and the difference matters. A part with NO holes
    # genuinely cannot have a hole diameter -- inapplicable. A part WITH holes whose
    # diameter is missing is a real gap, and calling that inapplicable would let a
    # mis-nomination pass as "does not apply". With `hole_count` in hand the host can
    # tell those apart instead of guessing.
    #
    # Left empty when nothing available can decide it, and then the prose stands alone
    # and the requirement is treated as inapplicable -- stated as a known limitation
    # rather than pretended away.
    precondition_measurement: str = ""
    precondition_minimum: float = 0.0
    # Description words this measurement SETTLES.
    #
    # A word listed here must never become a vision feature. Measured 2026-07-31: the
    # brief "rectangular block deck pocket hole" was refused with
    # `feature:requested-01-hole:fail`, and the produced part measures
    # `hole_count = 1`. The hole was THERE. Vision could not see it from the canonical
    # views and refused a correct part for a fact the kernel had already counted.
    #
    # Vision is for what only a render can show -- overall form, proportion, whether
    # the thing looks like the thing. Anything countable belongs to metrology, which
    # cannot be fooled by an unlucky viewing angle.
    settles_terms: tuple[str, ...] = ()
    # Description words this measurement settles ONLY WHEN A PART ACTUALLY
    # NOMINATES IT, and the nomination is one the publication gate will hold
    # against the artifact.
    #
    # Deliberately a SEPARATE FIELD from `settles_terms`, never merged into it.
    # `terms_settled_by_measurement()` unions `settles_terms` across the whole
    # catalogue and the vision builder reads that union unconditionally, so
    # anything added there is skipped for EVERY part -- including parts that
    # nominate nothing, where a bare adjective yields no measured check and the
    # word would end up verified by nothing at all. Keeping this field out of the
    # union is what makes the floor for non-nominating parts structurally
    # unchanged rather than merely asserted.
    #
    # A word here is only honoured when the part carries a MANDATORY requirement
    # nominating THIS measurement, with a value and a comparison, and the
    # measurement is `always` available -- i.e. exactly a requirement that will be
    # compared and can fail. A nomination NAME buys nothing: the publication hold
    # filters on `record.mandatory`, and a valueless nomination is failed for
    # having no value to compare.
    settles_when_nominated: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _precondition_matches_availability(self):
        if self.availability == "conditional" and not self.precondition.strip():
            raise ValueError(
                f"{self.name!r} is conditional and must say what a part needs for it "
                "to exist, or an absent value cannot be explained"
            )
        if self.availability == "always" and self.precondition.strip():
            raise ValueError(
                f"{self.name!r} is always produced, so a precondition would be a "
                "claim that is never true"
            )
        if self.precondition_measurement and self.availability != "conditional":
            raise ValueError(
                f"{self.name!r} is always produced and cannot have a precondition "
                "measurement"
            )
        return self


MEASUREMENT_CATALOGUE: tuple[Measurement, ...] = (
    Measurement(
        name="overall_size_x",
        path="bounding_box_mm.x_size",
        unit="mm",
        description="outside extent of the whole solid along x",
    ),
    Measurement(
        name="overall_size_y",
        path="bounding_box_mm.y_size",
        unit="mm",
        description="outside extent of the whole solid along y",
    ),
    Measurement(
        name="overall_size_z",
        path="bounding_box_mm.z_size",
        unit="mm",
        description="outside extent of the whole solid along z",
    ),
    Measurement(
        name="solid_count",
        path="solid_count",
        unit="count",
        description="number of separate solid bodies",
    ),
    Measurement(
        name="volume",
        path="volume_mm3",
        unit="mm3",
        description="total solid volume",
    ),
    Measurement(
        name="zero_area_facets",
        path="stl_mesh.zero_area_facet_count",
        unit="count",
        description="degenerate mesh facets; zero means watertight",
    ),
    Measurement(
        name="triangle_count",
        path="stl_mesh.triangle_count",
        unit="count",
        description="canonical mesh triangle count",
    ),
    # Feature censuses from the STEP measurement pass. These are always produced,
    # and ZERO IS A VALID ANSWER -- which is what makes a NEGATIVE requirement
    # ("no holes") provable instead of merely asserted. Pattern metrology below
    # cannot do that: it needs holes to exist before it can describe them.
    Measurement(
        name="hole_count",
        path="hole_count",
        unit="count",
        description=(
            "number of accessible holes measured in the solid; 0 is a valid "
            "answer and is how 'no holes' is proven"
        ),
        settles_when_nominated=("hole", "holes"),
    ),
    Measurement(
        name="cylindrical_surface_count",
        path="cylindrical_surface_count",
        unit="count",
        description=(
            "number of cylindrical surfaces in the solid; 0 is a valid answer "
            "and proves the part has no round features at all"
        ),
    ),
    # Hole-pattern metrology. Produced by `opencascade_hole_pattern_metrology`,
    # which finds coplanar parallel cylindrical faces and measures the pattern.
    #
    # THESE TWO HAVE A PRECONDITION, and it must be in the DESCRIPTION rather than
    # in this comment: the description is what `catalogue_for_prompt` shows the
    # model, and a comment it never sees cannot stop it nominating one. The routine
    # refuses with "fewer than two coplanar, parallel holes establish no pattern
    # plane" unless a repeated pattern exists, so a part with ONE bore produces no
    # `hole_pattern` namespace at all. A requirement nominating `hole_diameter` for
    # a single bore therefore cannot be settled EVER -- not because the host cannot
    # measure that bore (the census below measured it) but because it was pointed at
    # the one routine that needs a pattern. Measured 2026-07-30: that is a refusal
    # on a part whose geometry verified correct and whose bore diameter was in hand.
    Measurement(
        name="hole_diameter",
        path="hole_pattern.hole_diameter_mm",
        unit="mm",
        description=(
            "mean diameter of a REPEATED hole pattern; needs at least two "
            "coplanar parallel holes to exist, so a part with a single bore "
            "produces nothing here -- use largest_hole_diameter for one bore"
        ),
           availability="conditional",
        precondition="at least two coplanar parallel holes forming a repeated pattern",
           precondition_measurement="hole_count",
        precondition_minimum=2.0,
    ),
    Measurement(
        name="bolt_circle_diameter",
        path="hole_pattern.bolt_circle_diameter_mm",
        unit="mm",
        description=(
            "diameter of the circle through those hole centres; same "
            "precondition, a repeated pattern of at least two coplanar "
            "parallel holes must exist"
        ),
           availability="conditional",
        precondition="at least two coplanar parallel holes forming a repeated pattern",
           precondition_measurement="hole_count",
        precondition_minimum=2.0,
    ),
    # --- Scalars derived from geometry the kernel already loads. None of these is a
    # new capability: face types, areas and hole geometry are read off the same
    # objects the measurements above use. They were simply never exposed, so a
    # requirement about them could not be settled either way.
    Measurement(
        name="surface_area",
        path="scalar_measurements.surface_area_mm2",
        unit="mm2",
        description="total area of every face of the solid",
    ),
    Measurement(
        name="face_count",
        path="scalar_measurements.face_count",
        unit="count",
        description="total number of faces",
    ),
    Measurement(
        name="edge_count",
        path="scalar_measurements.edge_count",
        unit="count",
        description="total number of edges",
    ),
    Measurement(
        name="vertex_count",
        path="scalar_measurements.vertex_count",
        unit="count",
        description="total number of vertices",
    ),
    Measurement(
        name="planar_face_count",
        path="scalar_measurements.planar_face_count",
        unit="count",
        description=(
            "number of flat faces; this is how 'flat faces' is proven, and a "
            "box has exactly 6"
        ),
        settles_when_nominated=("flat", "face", "faces"),
    ),
    Measurement(
        name="cylindrical_face_count",
        path="scalar_measurements.cylindrical_face_count",
        unit="count",
        description="number of cylindrical faces; 0 proves no round features",
        settles_when_nominated=("circular", "cylinder", "cylindrical", "round"),
        # A cylindrical face does not distinguish a bore from an outside cylinder,
        # so it cannot settle the word "bore". Keep that claim on the render gate.
        # `shaft` was tried here and REMOVED before shipping. A face count proves
        # ROUNDNESS, not shaft-ness: `at_least 1` is satisfied by a plate with one
        # bore, and `at_most 0` would pass by proving the part is not round at all
        # while deleting the render gate on the word "shaft". Settling it honestly
        # needs a conjunction -- a round face AND an elongation -- which this field
        # cannot express. Left unsettled rather than settled wrongly.
    ),
    Measurement(
        name="conical_face_count",
        path="scalar_measurements.conical_face_count",
        unit="count",
        description="number of conical faces, as produced by a chamfer or a taper",
        settles_when_nominated=("chamfer", "taper", "tapered"),
    ),
    Measurement(
        name="spherical_face_count",
        path="scalar_measurements.spherical_face_count",
        unit="count",
        description="number of spherical faces",
    ),
    Measurement(
        name="toroidal_face_count",
        path="scalar_measurements.toroidal_face_count",
        unit="count",
        description="number of toroidal faces, as produced by a fillet on an edge",
        settles_when_nominated=("fillet", "rounded"),
    ),
    Measurement(
        name="freeform_face_count",
        path="scalar_measurements.freeform_face_count",
        unit="count",
        description=(
            "faces that are none of the analytic types above; this is how a "
            "'curved', 'twisted', 'contoured' or 'aerofoil' surface is proven -- "
            "nominate it with at_least 1 for any part whose shape is described as "
            "curved rather than built from flats and cylinders; 0 proves the part "
            "is built only from planes, cylinders, cones, spheres and tori, which "
            "is what a box measures"
        ),
        settles_when_nominated=("curved", "twisted"),
    ),
    Measurement(
        name="oriented_size_max",
        path="scalar_measurements.oriented_size_max_mm",
        unit="mm",
        description=(
            "longest side of the tightest oriented box; use this for a part that "
            "is not aligned to the axes, where overall_size_x would overstate it"
        ),
    ),
    Measurement(
        name="oriented_size_mid",
        path="scalar_measurements.oriented_size_mid_mm",
        unit="mm",
        description="middle side of the tightest oriented box",
    ),
    Measurement(
        name="oriented_size_min",
        path="scalar_measurements.oriented_size_min_mm",
        unit="mm",
        description=(
            "shortest side of the tightest oriented box; this is the true "
            "thickness of a plate at any orientation"
        ),
    ),
    Measurement(
        name="center_of_mass_x",
        path="scalar_measurements.center_of_mass_x_mm",
        unit="mm",
        description="centre of mass along x; proves balance and symmetry claims",
    ),
    Measurement(
        name="center_of_mass_y",
        path="scalar_measurements.center_of_mass_y_mm",
        unit="mm",
        description="centre of mass along y",
    ),
    Measurement(
        name="center_of_mass_z",
        path="scalar_measurements.center_of_mass_z_mm",
        unit="mm",
        description="centre of mass along z",
    ),
    # The hole census runs on EVERY part and needs no pattern, so these settle a
    # single bore that `hole_diameter` above cannot reach. On a part whose holes are
    # all one size, largest and smallest are that size.
    Measurement(
        name="largest_hole_diameter",
        path="scalar_measurements.largest_hole_diameter_mm",
        unit="mm",
        description=(
            "diameter of the largest measured hole; needs no pattern, so this "
            "is how a SINGLE bore, and the biggest of several, is proven"
        ),
           availability="conditional",
        precondition="at least one measured hole",
           precondition_measurement="hole_count",
        precondition_minimum=1.0,
    ),
    Measurement(
        name="smallest_hole_diameter",
        path="scalar_measurements.smallest_hole_diameter_mm",
        unit="mm",
        description=(
            "diameter of the smallest measured hole; needs no pattern, and on "
            "a part with one hole it is that hole"
        ),
           availability="conditional",
        precondition="at least one measured hole",
           precondition_measurement="hole_count",
        precondition_minimum=1.0,
    ),
    Measurement(
        name="deepest_hole",
        path="scalar_measurements.deepest_hole_mm",
        unit="mm",
        description="axial depth of the deepest measured hole",
           availability="conditional",
        precondition="at least one measured hole",
           precondition_measurement="hole_count",
        precondition_minimum=1.0,
    ),
    Measurement(
        name="distinct_hole_diameter_count",
        path="scalar_measurements.distinct_hole_diameter_count",
        unit="count",
        description=(
            "how many different hole sizes the part uses; 1 proves every hole is "
            "the same size"
        ),
           availability="conditional",
        precondition="at least one measured hole",
           precondition_measurement="hole_count",
        precondition_minimum=1.0,
    ),
    Measurement(
        name="bounding_box_fill_ratio",
        path="scalar_measurements.bounding_box_fill_ratio",
        unit="ratio",
        description=(
            "how much of its own bounding box the solid fills; 1.0 means it exactly "
            "fills it and is therefore a rectangular block. Depends on ORIENTATION "
            "and on which shape is intended, so nominate it only when you can say "
            "what the value should be; prefer convexity when you cannot"
        ),
    ),
    Measurement(
        name="convex_hull_fill_ratio",
        path="scalar_measurements.convex_hull_fill_ratio",
        unit="ratio",
        description=(
            "volume divided by the volume of its own convex hull. EVERY convex solid "
            "is 1.0 whatever its shape -- block, cylinder, sphere, cone alike -- and "
            "the value falls as concave features appear: a plate with a hole is 0.95, "
            "an L-bracket 0.53, a ring 0.36. Needs no knowledge of which shape was "
            "intended, so use it to require that a part has real features at all "
            "rather than being a smooth blob of the right size"
        ),
    ),
    Measurement(
        name="inner_boundary_count",
        path="scalar_measurements.inner_boundary_count",
        unit="count",
        description=(
            "interior boundary loops: openings of ANY shape, round or not. A through "
            "opening contributes 2 (it breaks two faces), a blind pocket 1, a solid "
            "body 0. Use this for a cutout, a slot, a window or a pocket -- "
            "hole_count only sees round holes and reports 0 for a rectangular cutout"
        ),
        # `ring`, `annular` and `annulus` all assert the same measurable thing: the
        # body is not solid through, it has an interior boundary. Measured
        # 2026-07-31, that word was the ONLY one of "cylindrical ring bore flat
        # faces" still routed to vision -- the other four are settled here or by the
        # face censuses -- and `requested-01-ring` is exactly the feature that
        # refused four gears whose bores the kernel had already measured at 20, 25,
        # 25 and 30 mm. A render was overruling a measurement on a countable
        # property, which is the inversion this table exists to prevent: "anything
        # countable belongs to metrology, which cannot be fooled by an unlucky
        # viewing angle."
        #
        # Stated honestly: an interior boundary does not PROVE ring-ness -- a blind
        # pocket has one too -- exactly as "pocket" and "slot" above are settled by
        # the same loose evidence. It proves the part is not a solid billet, which
        # is the claim the word is being used to make, and it is strictly better
        # evidence than a 256 px silhouette.
        # Only words the allocation vocabulary can actually produce belong here --
        # `test_every_settled_term_is_a_word_the_allocation_may_actually_use`
        # rejects dead entries, and it caught "annular"/"annulus" on the first
        # attempt at this. A settled term nothing can emit is a claim about nothing.
        # `ring` WAS HERE AND HAS BEEN REMOVED. Recorded because I added it and it
        # was wrong.
        #
        # The argument was that metrology had already measured the bore, so a
        # 256 px render should not overrule it. But this measurement proves an
        # INTERIOR BOUNDARY, not ring-ness: a rectangular block with a drilled hole
        # satisfies `inner_boundary_count >= 1`. The commit adding it said exactly
        # that in its own message and shipped anyway.
        #
        # Measured consequence on the same bench: a part briefed "cylindrical ring
        # bore, 40 x 30 x 40 mm" was built as SIX PLANES AND ONE CYLINDER -- a box
        # with a bore -- and PUBLISHED as a pinion gear. Vision had been refusing
        # exactly those parts on `requested-01-ring:fail`, and vision was right.
        #
        # No single measurement here proves a ring. It needs a round OUTER profile
        # AND an interior boundary; settling it on half of that is how a box
        # passes. Left unsettled rather than settled wrongly.
        # An interior boundary is direct evidence of an opening, cutout, groove,
        # pocket, slot, or hollow interior. These words are settled only when this
        # part nominates the count with a qualifying presence requirement.
        settles_when_nominated=(
            "cutout",
            "groove",
            "hollow",
            "opening",
            "pocket",
            "slot",
        ),
    ),
    Measurement(
        name="minimum_wall_thickness",
        path="scalar_measurements.minimum_wall_thickness_mm",
        unit="mm",
        description="thinnest measured wall; proves a minimum-thickness constraint",
           availability="conditional",
        precondition="a wall to measure; a fully solid part has none",
    ),
)

MEASUREMENTS_BY_NAME: dict[str, Measurement] = {
    item.name: item for item in MEASUREMENT_CATALOGUE
}
MeasurementName = Literal[
    "overall_size_x",
    "overall_size_y",
    "overall_size_z",
    "solid_count",
    "volume",
    "zero_area_facets",
    "triangle_count",
    "hole_count",
    "cylindrical_surface_count",
    "hole_diameter",
    "bolt_circle_diameter",
    "surface_area",
    "face_count",
    "edge_count",
    "vertex_count",
    "planar_face_count",
    "cylindrical_face_count",
    "conical_face_count",
    "spherical_face_count",
    "toroidal_face_count",
    "freeform_face_count",
    "oriented_size_max",
    "oriented_size_mid",
    "oriented_size_min",
    "center_of_mass_x",
    "center_of_mass_y",
    "center_of_mass_z",
    "largest_hole_diameter",
    "smallest_hole_diameter",
    "deepest_hole",
    "distinct_hole_diameter_count",
    "minimum_wall_thickness",
    "inner_boundary_count",
    "bounding_box_fill_ratio",
    "convex_hull_fill_ratio",
]


# EXTRACTION MUST ASK FOR ROOM TOO.
#
# The 32,768 default has cost three runs -- two placements and one allocation that never
# built a part -- each fixed locally while the same defect stayed loaded elsewhere. These
# two callers were the remainder.
#
# A requirement set grows with how much the brief SAYS, not with a part count, so there is
# nothing to scale against and a floor is the honest shape. 49,152 matches allocation and
# sits well clear of the value measured failing.
_EXTRACTION_OUTPUT_TOKENS = 49_152


def terms_settled_by_measurement() -> frozenset[str]:
    """Every description word some measurement can settle.

    Consulted by the vision feature builder so a countable feature is never sent to a
    render. Derived from the catalogue rather than listed separately: a second copy is
    a second thing to drift, and this codebase has been bitten repeatedly by two lists
    that had to agree and did not.
    """

    return frozenset(
        term for entry in MEASUREMENT_CATALOGUE for term in entry.settles_terms
    )

def catalogue_for_prompt() -> str:
    """Render the catalogue for a model to choose from."""

    return "\n".join(
        f"  {item.name:22} {item.unit:8} {item.description}"
        for item in MEASUREMENT_CATALOGUE
    )


# Kinds the HOST can bind to a measurement it already produces.
BindableKind = Literal[
    "overall_dimension",
    "solid_count",
    "volume",
    "watertight",
]
# Kinds that are real requirements but which geometry cannot settle. Recorded,
# never counted as proven.
DeclaredKind = Literal[
    "material",
    "process",
    "treatment",
    "behaviour",
    "feature_dimension",
    "feature_count",
    "feature_presence",
]

RequirementKind = Literal[
    "overall_dimension",
    "solid_count",
    "volume",
    "watertight",
    "material",
    "process",
    "treatment",
    "behaviour",
    "feature_dimension",
    "feature_count",
    "feature_presence",
]

Axis = Literal["x", "y", "z"]

_BINDABLE: frozenset[str] = frozenset(
    {"overall_dimension", "solid_count", "volume", "watertight"}
)
# A LEADING DIGIT IS ALLOWED. Engineering names begin with numbers constantly -- a
# 4-slot Geneva wheel, a 6-bolt flange, a 90-degree elbow, an 8-32 screw -- and
# requiring a leading LETTER refused the domain's own vocabulary. Measured
# 2026-08-06: "4-Slot Geneva Star Wheel" produced part_key
# '4-slot-geneva-star-wheel', allocation failed after 4 attempts, and because
# allocation is all-or-nothing the run authored NOTHING: 0/10 parts, $0.00.
#
# What the rule is for is unchanged: lowercase, digits and hyphens only, no spaces,
# no case to normalise, no punctuation to escape, bounded, non-empty, and never
# starting with a hyphen. A leading digit breaks none of that. It matters only for a
# language needing valid variable names, and nothing here uses these as variables.
_IDENTIFIER = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")

# Default comparison tolerance. Tight, because an authored solid should hit a
# stated dimension exactly; a real tolerance travels on the requirement.
_DEFAULT_TOLERANCE_MM = 0.05


class TypedRequirement(BaseModel):
    """One requirement, typed by the model and checkable by the host."""

    requirement_id: str
    # The exact span of the brief this came from. Provenance: a requirement with no
    # source in the request is one the planner invented.
    source_text: str = Field(min_length=1, max_length=400)
    kind: RequirementKind
    # WHICH measurement proves this, chosen by the model from the host's published
    # catalogue. `None` means the model judged that nothing the host measures can
    # settle it -- a material, a process, a behaviour.
    #
    # This is the seam that replaces word classification. The host does not decide
    # what a requirement is about; it checks the measurement the model nominated and
    # compares the number. A wrong nomination produces `verified_wrong`, not a pass.
    measurement: MeasurementName | None = None
    # Retained for readability of an overall_dimension; the measurement is
    # authoritative.
    axis: Axis | None = None
    # The stated value, in the unit implied by `kind`: mm for a dimension, mm^3 for
    # volume, a count for solid_count.
    value: float | None = None
    tolerance_mm: float | None = Field(default=None, ge=0.0, le=1000.0)
    # A BOUND is not a target. "every wall at least 1 mm thick" is satisfied by 2 mm
    # and violated by 0.05 mm; comparing it for equality-within-tolerance fails a
    # correct part. Measured 2026-07-30: adding a minimum-wall clause to part briefs
    # refused SEVEN parts with `measured 2 against 1`, `measured 8 against 1`,
    # `measured 35 against 1` -- every one of them comfortably satisfying the bound
    # it was being failed for.
    #
    # Defaults to `equals`, so every requirement typed before this existed keeps the
    # comparison it already had.
    comparison: Comparison = "equals"
    # Free text for the kinds the host cannot bind, e.g. which material.
    declared: str = Field(default="", max_length=200)
    # WHAT the declared value is. `kind` describes the MEASUREMENT this record nominates,
    # so on a record that both measures and declares -- "Machined block from 6061-T6
    # aluminium with overall dimensions 90 x 25 x 12 mm" -- `kind` is `overall_dimension`
    # and says nothing about the alloy sitting in `declared`. Both consumers of a
    # declaration require its kind, so without this the declaration on such a record is
    # carried and then ignored.
    #
    # Optional and defaulted: a record whose `kind` is already material, process or
    # treatment needs nothing new, and every requirement typed before this field existed
    # keeps validating unchanged.
    declared_kind: Literal["material", "process", "treatment"] | None = None
    # The model's own account of why this kind. Auditable, and the thing a reviewer
    # reads when a binding is disputed.
    rationale: str = Field(min_length=1, max_length=400)

    @model_validator(mode="after")
    def _typed_consistently(self):
        if not _IDENTIFIER.fullmatch(self.requirement_id):
            raise ValueError(
                f"requirement_id must be a lowercase-hyphen identifier; "
                f"got {self.requirement_id!r}"
            )
        # A nominated measurement must come with a value to compare against, or
        # there is nothing to check. `watertight` is the exception: its target is
        # structural (zero degenerate facets), not a stated number.
        if self.measurement is not None and self.kind != "watertight":
            if self.value is None or not math.isfinite(self.value):
                raise ValueError(
                    f"{self.requirement_id}: nominating measurement "
                    f"{self.measurement!r} requires a value to compare against"
                )
            unit = MEASUREMENTS_BY_NAME[self.measurement].unit
            if unit == "count":
                if self.value != int(self.value):
                    raise ValueError(
                        f"{self.measurement!r} is a count, so its value must be whole"
                    )
                # ZERO IS A VALID COUNT. "no holes" is a real requirement and it
                # means hole_count == 0. Requiring a positive value made the most
                # common negative requirement in mechanical design inexpressible,
                # and the model was rejected for stating it correctly.
                if self.value < 0:
                    raise ValueError("a count cannot be negative")
            elif self.value <= 0:
                # A zero length, volume or angle is not a requirement anyone means.
                raise ValueError(
                    f"{self.measurement!r} is measured in {unit}, so its value must "
                    "be positive"
                )
        if self.kind in {"material", "process", "treatment"} and not self.declared.strip():
            raise ValueError(f"{self.kind} requires the declared value")
        # These kinds assert something no measurement settles. Nominating one would
        # be a mis-type, and it is caught here rather than producing a bogus pass.
        if self.kind in {"material", "process", "treatment", "behaviour"} and (
            self.measurement is not None
        ):
            raise ValueError(
                f"{self.kind} cannot be proven by measurement "
                f"{self.measurement!r}; leave it unset and record the declaration"
            )
        return self

    @property
    def is_bindable(self) -> bool:
        """Bindable when the model nominated a measurement, not by kind.

        Kind used to imply the measurement, which meant a bore diameter was
        unprovable purely because no branch existed for it. Now the model says which
        measurement proves the claim, so any catalogue entry is reachable from any
        requirement it genuinely settles.
        """

        return self.measurement is not None

    def tolerance(self) -> float:
        return _DEFAULT_TOLERANCE_MM if self.tolerance_mm is None else self.tolerance_mm


class RequirementSet(BaseModel):
    requirements: list[TypedRequirement] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _ids_are_unique(self):
        ids = [item.requirement_id for item in self.requirements]
        if len(ids) != len(set(ids)):
            raise ValueError("requirement ids must be unique")
        return self

    def bindable(self) -> list[TypedRequirement]:
        return [item for item in self.requirements if item.is_bindable]

    def declared_only(self) -> list[TypedRequirement]:
        return [item for item in self.requirements if not item.is_bindable]


Verdict = Literal[
    "verified_correct",
    "verified_wrong",
    "not_verifiable",
    # The measurement is CONDITIONAL and this part does not have the feature it needs.
    # Distinct from `not_verifiable`, which means the host owed a number and did not
    # produce one. Nobody did anything wrong here and nothing was proven -- the claim
    # simply does not apply, and it is recorded rather than credited.
    "not_applicable",
]

# How a measured value is held against the stated one. `at_least` and `at_most` are
# BOUNDS: any value on the satisfying side passes, and tolerance does not apply --
# widening a bound by a tolerance would accept values that violate it.
Comparison = Literal["equals", "at_least", "at_most"]

# The resolution of the instrument, NOT a design allowance.
#
# One nanometre. A measured value is a float out of a BREP kernel and never lands
# exactly on a derived envelope; a bound compared with no slack at all fails on the
# kernel's own last digits. Measured on the retained turbine run, rotor blade:
# `oriented_size_max_mm` = 59.0000002 against a stated maximum of 59, an excess of
# 2.0e-07 mm -- two hundred PICOmetres, which is atomic scale and unmistakably noise.
#
# Deliberately absurd in size relative to anything manufacturable -- four orders of
# magnitude below the finest tolerance any process here can name -- so that it can
# never launder a design miss. A wall measured 0.95 mm against a stated minimum of
# 1 mm is still refused, and so is one out by a single micron. If this number ever
# grows to where a real process could hold the difference, it has stopped being a
# measurement floor and become a silent allowance.
_KERNEL_NOISE_MM = 1e-6


def bound_is_satisfied(
    measured: float,
    stated: float,
    comparison: str,
    *,
    unit: str,
    tolerance_mm: float = 0.0,
) -> bool:
    """Does this measured value satisfy this stated bound?

    ONE DERIVATION, TWO READERS. The typed binder below and the publication gate in
    `agent_orchestrator.generated_cad._nominated_measurement_verdicts` both hold a
    measured number against a stated bound, and they must reach the same verdict or a
    part passes one layer and fails the other depending on which looked.

    They did not. The gate compared bare while the binder allowed `_KERNEL_NOISE_MM`,
    so a part landing on its envelope was credited by one and refused by the other.
    Measured 2026-08-05 on a fresh run of a fixed quadcopter configuration,
    `frame-standoff-set` carries `oriented_size_max_mm = 100.00000020000002` and the run
    refused a part with "measured 40 against a maximum of 40". That is a second copy of
    one rule, drifted, which is the defect class this repository has found most often.

    A bound carries NO design tolerance: widening "at least 1 mm" by a tolerance would
    accept 0.95 mm, the very value the bound exists to reject. `_KERNEL_NOISE_MM` is a
    different thing and is documented where it is defined -- it is the resolution of the
    instrument reading the other side of the comparison, four orders of magnitude below
    the finest tolerance any process here can name, so it cannot launder a design miss.
    """

    if comparison == "at_least":
        return measured >= stated - _KERNEL_NOISE_MM
    if comparison == "at_most":
        return measured <= stated + _KERNEL_NOISE_MM
    if unit == "count":
        # A count is exact, and `tolerance_mm` is a LENGTH: applying it here would let a
        # 5 mm tolerance accept three holes where four were required. `_KERNEL_NOISE_MM`
        # is a length too, and is excluded for the same reason -- a count has no
        # instrument noise, and four holes are not three holes.
        return measured == stated
    # Equality gets the same instrument floor the bounds above get. The reasoning in
    # the paragraph above does not stop at bounds: a value measured to within the
    # instrument's resolution has not been shown to DISAGREE with the stated one, it
    # has been shown equal to the limit of what the instrument can resolve.
    #
    # It matters because a nomination may legitimately carry no design tolerance. The
    # publication gate forces such a nomination to 0.0, and an allocated feature builds
    # its threshold with no tolerance key at all -- measured on a retained fleet run,
    # `largest_hole_diameter` with comparison `equals`, unit `mm`, tolerance absent.
    # Without this floor that asks for exact float equality against a BREP measurement,
    # and kernel output is not exactly nominal: the same fleet measured an envelope at
    # 70.00000000005952 against a stated 70.
    return abs(measured - stated) <= max(tolerance_mm, _KERNEL_NOISE_MM)


def _bound_detail(bound_name: str, measured: float, stated: float) -> str:
    """Say what was measured against what, with enough digits to tell them apart.

    `%g` renders 59.0000002 and 59 identically, so the refusal read "measured 59
    against a maximum of 59" -- a message describing a state that is not the state,
    which sent two sessions hunting a comparison bug that did not exist. When the two
    sides collapse to the same short form, print the difference instead.
    """

    short_measured = f"{measured:g}"
    short_stated = f"{stated:g}"
    if short_measured != short_stated:
        return f"measured {short_measured} against a {bound_name} of {short_stated}"
    return (
        f"measured {measured!r} against a {bound_name} of {stated!r} "
        f"(difference {measured - stated:.3g})"
    )


class Binding(BaseModel):
    """The result of holding one requirement against a real measurement."""

    requirement_id: str
    kind: RequirementKind
    verdict: Verdict
    # The measurement path actually consulted. Named so a verdict can be re-derived
    # by hand from the artifact.
    measurement_path: str | None = None
    stated_value: float | None = None
    measured_value: float | None = None
    tolerance_mm: float | None = None
    reason: str

    @property
    def proven(self) -> bool:
        return self.verdict == "verified_correct"


def _lookup(facts: Mapping[str, Any], path: str) -> Any:
    node: Any = facts
    for segment in path.split("."):
        if not isinstance(node, Mapping) or segment not in node:
            return None
        node = node[segment]
    return node


def _precondition_unmet(
    measurement: Measurement, measured_facts: Mapping[str, Any]
) -> bool:
    """Is this measurement absent BECAUSE the part lacks the feature it needs?

    Checked against a real number wherever one exists. A part with no holes genuinely
    cannot have a hole diameter; a part WITH holes whose diameter is missing is a gap,
    and calling that "does not apply" would let a mis-nomination pass as a shrug.

    When nothing available can decide it, the declared precondition stands alone and
    the answer is True. That is a known limitation, stated rather than hidden: it is
    why `minimum_wall_thickness` cannot yet distinguish a solid part from a failed wall
    probe, and why making that metrology unconditional is the real fix.
    """

    gate = measurement.precondition_measurement
    if not gate:
        return True
    entry = MEASUREMENTS_BY_NAME.get(gate)
    if entry is None:
        return True
    value = _lookup(measured_facts, entry.path)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        # The gate itself was not measured, so nothing can be concluded. Treat the
        # requirement as undecidable rather than inapplicable: claiming a feature is
        # absent needs evidence too.
        return False
    return float(value) < measurement.precondition_minimum

def bind_requirement(
    requirement: TypedRequirement,
    measured_facts: Mapping[str, Any],
) -> Binding:
    """Hold one typed requirement against the measured artifact.

    The model declared what this requirement is. This function decides whether that
    declaration survives contact with a measurement, which is why a model cannot
    profit from mis-typing one.
    """

    if not requirement.is_bindable:
        return Binding(
            requirement_id=requirement.requirement_id,
            kind=requirement.kind,
            verdict="not_verifiable",
            reason=(
                f"{requirement.kind} nominates no measurement; "
                f"declared {requirement.declared!r} and recorded unproven"
                if requirement.declared
                else (
                    f"{requirement.kind} nominates no measurement the host performs, "
                    "so it cannot be decided either way"
                )
            ),
        )

    nominated = MEASUREMENTS_BY_NAME[str(requirement.measurement)]
    path = nominated.path
    measured = _lookup(measured_facts, path)
    if measured is None or isinstance(measured, bool) or not isinstance(measured, (int, float)):
        # THE GENERAL RULE, not a special case per measurement. A conditional
        # measurement that is absent means this part lacks the feature it needs; an
        # unconditional one that is absent means the host owed a number and did not
        # produce it. They look identical here and mean opposite things.
        if nominated.availability == "conditional" and _precondition_unmet(
            nominated, measured_facts
        ):
            return Binding(
                requirement_id=requirement.requirement_id,
                kind=requirement.kind,
                verdict="not_applicable",
                measurement_path=path,
                stated_value=requirement.value,
                reason=(
                    f"{nominated.name} needs {nominated.precondition}, and this part "
                    "has none, so the requirement does not apply to it"
                ),
            )
        return Binding(
            requirement_id=requirement.requirement_id,
            kind=requirement.kind,
            verdict="not_verifiable",
            measurement_path=path,
            stated_value=requirement.value,
            reason=(
                f"no measurement was produced at {path!r}, so this requirement "
                "cannot be decided either way"
            ),
        )

    measured_value = float(measured)
    if requirement.kind == "watertight" or requirement.value is None:
        ok = measured_value == 0.0
        return Binding(
            requirement_id=requirement.requirement_id,
            kind=requirement.kind,
            verdict="verified_correct" if ok else "verified_wrong",
            measurement_path=path,
            measured_value=measured_value,
            reason=(
                "the canonical mesh has no zero-area facets"
                if ok
                else f"the canonical mesh has {measured_value:g} zero-area facets"
            ),
        )

    stated = float(requirement.value or 0.0)
    tolerance = requirement.tolerance()
    # The comparison itself lives in `bound_is_satisfied`, which the publication gate
    # also calls. See its docstring for why a bound carries no design tolerance and why
    # `_KERNEL_NOISE_MM` is a different thing from one.
    ok = bound_is_satisfied(
        measured_value,
        stated,
        requirement.comparison,
        unit=nominated.unit,
        tolerance_mm=tolerance,
    )
    if requirement.comparison == "at_least":
        detail = _bound_detail("minimum", measured_value, stated)
    elif requirement.comparison == "at_most":
        detail = _bound_detail("maximum", measured_value, stated)
    elif nominated.unit == "count":
        detail = f"measured {measured_value:g} against {stated:g}"
    else:
        detail = (
            f"measured {measured_value:g} against {stated:g} "
            f"(tolerance {tolerance:g})"
        )
    return Binding(
        requirement_id=requirement.requirement_id,
        kind=requirement.kind,
        verdict="verified_correct" if ok else "verified_wrong",
        measurement_path=path,
        stated_value=stated,
        measured_value=measured_value,
        tolerance_mm=tolerance,
        reason=detail,
    )


class RequirementReport(BaseModel):
    bindings: list[Binding]

    @property
    def proven(self) -> int:
        return sum(1 for item in self.bindings if item.verdict == "verified_correct")

    @property
    def wrong(self) -> int:
        return sum(1 for item in self.bindings if item.verdict == "verified_wrong")

    @property
    def unprovable(self) -> int:
        return sum(1 for item in self.bindings if item.verdict == "not_verifiable")

    @property
    def any_wrong(self) -> bool:
        """A single measured contradiction blocks, regardless of how many passed."""

        return self.wrong > 0

    @property
    def inapplicable(self) -> int:
        """Requirements whose measurement needs a feature this part does not have."""

        return sum(1 for item in self.bindings if item.verdict == "not_applicable")

    @property
    def blocked_nominations(self) -> list[Binding]:
        """Requirements that named a measurement and did not get one.

        This is the difference between the two honest kinds of `not_verifiable`.
        A material or process requirement nominates nothing, is recorded as
        declared-not-proven, and never claimed otherwise. But a requirement that
        NAMED a measurement and received none is a real evidence gap: the model said
        exactly how to prove it and the host did not produce the number.

        Letting that pass would recreate the false-green this layer exists to
        prevent, just in a new schema -- so it blocks.
        """

        # `not_applicable` is deliberately NOT here. The model nominated honestly and
        # the host answered honestly: the feature does not exist on this part. Nothing
        # was proven, so it is recorded as inapplicable and credited with nothing --
        # but blocking it would refuse a correct part for lacking a feature nobody
        # required it to have.
        return [
            item
            for item in self.bindings
            if item.verdict == "not_verifiable" and item.measurement_path is not None
        ]

    def as_json(self) -> dict[str, Any]:
        return {
            "schema_version": "lattice.typed-requirements/1",
            "proven": self.proven,
            "verified_wrong": self.wrong,
            "not_verifiable": self.unprovable,
            "not_applicable": self.inapplicable,
            # Stated explicitly: an unprovable requirement is NOT a pass. It is
            # recorded so a reader can see exactly which claims the artifact does
            # not support.
            "blocked_nominations": [
                item.measurement_path for item in self.blocked_nominations
            ],
            "publishable": (
                self.proven > 0
                and not self.any_wrong
                and not self.blocked_nominations
            ),
            "bindings": [item.model_dump() for item in self.bindings],
        }


# Verification-report check ids whose `actual` payload carries measurements the
# catalogue references. The check id is the host's own name for the measurement
# routine, so this maps capability to capability -- not language to language.
_CHECK_FACT_NAMESPACES: Mapping[str, str] = {
    "hole_pattern_metrology": "hole_pattern",
}


def facts_view(
    measured_facts: Mapping[str, Any],
    verification_report: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compose everything the binder can read from one run.

    Feature metrology does not live in `measured_facts`: it is produced by the
    verification adapters and lands in the report's `measured_checks` as an `actual`
    payload. Without composing the two, `hole_count` and `hole_diameter` are in the
    catalogue but unreachable in a real run -- present in a fixture and absent in
    production, which is the worst of both.

    This is a READ-SIDE view. `measured_facts` is hash-bound (`verification_sha256`
    is computed over it), so nothing here mutates it; the merged mapping exists only
    to be measured against.
    """

    view: dict[str, Any] = dict(measured_facts)
    if not isinstance(verification_report, Mapping):
        return view
    for check in verification_report.get("measured_checks") or ():
        if not isinstance(check, Mapping):
            continue
        namespace = _CHECK_FACT_NAMESPACES.get(
            str(check.get("check_id") or check.get("check_kind") or "")
        )
        if namespace is None:
            continue
        actual = check.get("actual")
        if isinstance(actual, Mapping):
            # A check that did not run leaves a reason instead of measurements;
            # merging that would make a missing measurement look present.
            if "reason" in actual and len(actual) == 1:
                continue
            view[namespace] = dict(actual)
    # `hole_count` now reads the kernel census, which is always produced. An artifact
    # measured before that census existed still has the pattern-derived count, so
    # prefer the census and fall back rather than reporting a measurement the run
    # genuinely took as missing. The fallback never invents one: it only reads a
    # count the pattern metrology actually measured.
    if "hole_count" not in view:
        pattern = view.get("hole_pattern")
        if isinstance(pattern, Mapping) and "hole_count" in pattern:
            view["hole_count"] = pattern["hole_count"]
    return view


def unproduced_measurement_reason(
    path: str,
    verification_report: Mapping[str, Any] | None,
) -> str | None:
    """Why the run produced no measurement at *path*, in the routine's own words.

    A nominated measurement that never arrived is a real evidence gap and keeps
    blocking. But "no measurement was produced" leaves the reader with no idea
    whether the routine crashed, was never asked, or declined for a reason that
    names the fix -- and the routine already said which. `hole_pattern` metrology
    refuses with "fewer than two coplanar, parallel holes establish no pattern
    plane", which tells a reader exactly why a single-bore requirement can never be
    settled through it.

    This only REPORTS. It reads the reason the adapter recorded and hands it back;
    it never turns an absent measurement into a present one.
    """

    namespace = path.split(".", 1)[0]
    check_ids = [
        check_id
        for check_id, mapped in _CHECK_FACT_NAMESPACES.items()
        if mapped == namespace
    ]
    if not check_ids or not isinstance(verification_report, Mapping):
        return None
    for check in verification_report.get("measured_checks") or ():
        if not isinstance(check, Mapping):
            continue
        if str(check.get("check_id") or check.get("check_kind") or "") not in check_ids:
            continue
        actual = check.get("actual")
        if isinstance(actual, Mapping) and isinstance(actual.get("reason"), str):
            reason = actual["reason"].strip()
            if reason:
                return reason
        message = check.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()
    return None


def evaluate(
    requirements: RequirementSet,
    measured_facts: Mapping[str, Any],
) -> RequirementReport:
    return RequirementReport(
        bindings=[bind_requirement(item, measured_facts) for item in requirements.requirements]
    )


# ONE COPY OF THE NOMINATION RULE, INTERPOLATED INTO BOTH PROMPTS.
#
# These two prompts ask a model to do the same job -- pick the measurement that
# settles a claim -- and they drifted. `EXTRACTION_PROMPT` carried the sentence about
# an outside width not being a hole; `RECORD_EXTRACTION_PROMPT`, which is the one the
# assembly pipeline actually calls through `extract_for_records`, did not.
#
# Measured 2026-07-31 on a real gearbox run: a requirement was bound to
# `largest_hole_diameter_mm` and refused with "measured 100 against 35" on a part
# that is 130 x 130 x 35 mm -- a face width typed as a bore. Two copies of a rule
# that must agree, maintained separately, and only one of them was ever fixed. So
# there is now exactly one copy and neither prompt can miss an improvement to it.
NOMINATION_ACCURACY = """Nominate accurately. The host takes the measurement you name
and compares it to your value, so nominating the wrong one produces a FAILURE, not a
pass -- and it fails a part that may be entirely correct.

An OUTSIDE dimension and an INTERNAL feature are never interchangeable. The outside
width, height or thickness of the part is proven by `overall_size_x/y/z`; the size of
a hole through it is proven by `largest_hole_diameter`. A plate 130 x 130 x 35 mm is
35 mm THICK -- that 35 is an overall dimension, and typing it as a hole diameter
refuses a correct plate. Before nominating a hole or bore measurement, satisfy
yourself the number really describes a void in the material and not the material
itself."""

EXTRACTION_PROMPT = """Convert this engineering brief into TYPED requirements.

For each distinct requirement the brief states, emit one record. Do not invent
requirements the brief does not make, and do not omit one it does.

ONE CLAIM PER RECORD. A record carries exactly ONE nomination, so it can prove exactly
ONE claim. When a single phrase of the brief asserts more than one thing that could be
measured separately, emit one record for EACH, and give them the same `source_text` --
records are required to have distinct `requirement_id`s, not distinct source spans.

  "a curved twisted blade with a flat root face"   is THREE claims: curved, twisted,
  and a flat face. One record nominating the measurement for the flat face proves the
  flat face and leaves curved and twisted unchecked -- and a part that is a plain box
  then satisfies every requirement in the list.

Ask of each record you are about to emit: if the host measures the one thing I named
and it agrees, is the whole phrase then true? If any part of the phrase could still be
false, that part is a separate claim and needs its own record.

If a claim in the phrase has no measurement in the list that settles it, still emit it
as its own record with `measurement` null. A claim recorded as unprovable is visible;
a claim silently folded into a neighbour is not.

For each requirement, NOMINATE the measurement that proves it, from exactly this
list of what the host can measure on the finished solid:

{catalogue}

Set `measurement` to that name and `value` to the number it must equal. Leave
`measurement` null ONLY when nothing in the list can settle the claim -- a material,
a process, a finish, or what the part must do in service.

{nomination_accuracy}

Some measurements state a PRECONDITION in their description. Nominating one whose
precondition this part does not meet cannot fail SAFELY -- the host produces no
number at all, and the requirement can never be settled either way. Read the
description and pick a measurement this part will actually produce: a requirement
about ONE hole is settled by the hole census, not by pattern metrology.

`kind` must be the narrowest that fits:

  overall_dimension  an outside dimension of the whole part. Needs `axis` (x, y or
                     z) and `value` in mm.
  solid_count        how many separate solid bodies. `value` is the count.
  volume             total solid volume. `value` in mm^3.
  watertight         the solid must be a closed manifold.
  feature_dimension  a dimension of a named feature (a bore, a slot, a fillet).
  feature_count      how many of a repeated feature (holes, teeth, blades).
  feature_presence   a feature must exist (a chamfer, a boss). When a part must be SHAPED at
                     all rather than a smooth block of the right size, nominate
                     `convex_hull_fill_ratio` with `at_most` and a value below 1.0:
                     every convex solid measures exactly 1.0, so this is how "it has
                     real features" becomes checkable without knowing which shape was
                     intended. Do NOT nominate it for a part that is legitimately
                     convex -- a plain shaft, a pin, a key and a ball all measure 1.0
                     and are correct. Measured 2026-07-31: every part a render refused
                     as shapeless measured exactly 1.0, and so did a correct drive
                     shaft.
  material           what it is made of. Put the material in `declared`.
  process            how it is made. Put the process in `declared`.
  treatment          a finish or coating. Put it in `declared`.
  behaviour          what it must DO or withstand in service.

Set `comparison` when the requirement states a BOUND rather than a target:

  at_least   "at least 1 mm thick", "a minimum wall of 2 mm", "no thinner than"
  at_most    "at most 50 mm tall", "no more than 6 holes", "must not exceed"
  equals     everything else -- an exact dimension, held within tolerance

A bound is satisfied by ANY value on the satisfying side: "at least 1 mm" is met by
35 mm. Typing a bound as `equals` fails a part that comfortably satisfies it.

`source_text` must be copied from the brief, so every requirement can be traced
back to the words that created it. `rationale` says why you chose that kind.

Be accurate rather than generous. Typing a behavioural claim as a dimension does not
make it pass; it makes it fail.

BRIEF:
{brief}
"""


RECORD_EXTRACTION_PROMPT = """You are typing engineering requirements so a machine
can prove or disprove each one against a measured artifact.

The host can take exactly these measurements and no others:

{catalogue}

Below is a numbered list of requirements. Type EVERY one, and return it with the
EXACT `requirement_id` it was given here. Do not invent, merge, split, or drop a
requirement: the host is holding this artifact against this list, and a missing id
means a claim nobody checked.

For each one, nominate the single measurement from the list above that would settle
it, or leave `measurement` null when nothing in the list can -- a material, a
process, a finish, or what the part must do in service.

{nomination_accuracy}

Some measurements state a PRECONDITION in their description. Nominating one whose
precondition this part does not meet cannot fail SAFELY -- the host produces no
number at all, and the requirement can never be settled either way. Read the
description and pick a measurement this part will actually produce: a requirement
about ONE hole is settled by the hole census, not by pattern metrology.

`kind` must be the narrowest that fits:

  overall_dimension  an outside dimension of the whole part. Needs `axis` and `value`.
  solid_count        how many separate solid bodies.
  volume             total solid volume, in mm^3.
  watertight         the solid must be a closed manifold.
  feature_dimension  a dimension of a named feature (a bore, a slot, a fillet).
  feature_count      how many of a repeated feature. ZERO IS VALID: "no holes" is
                     `hole_count` with value 0, and it is provable.
  feature_presence   a feature must exist. When a part must be SHAPED at
                     all rather than a smooth block of the right size, nominate
                     `convex_hull_fill_ratio` with `at_most` and a value below 1.0:
                     every convex solid measures exactly 1.0, so this is how "it has
                     real features" becomes checkable without knowing which shape was
                     intended. Do NOT nominate it for a part that is legitimately
                     convex -- a plain shaft, a pin, a key and a ball all measure 1.0
                     and are correct. Measured 2026-07-31: every part a render refused
                     as shapeless measured exactly 1.0, and so did a correct drive
                     shaft.
  material           what it is made of. Put the material in `declared`.
  process            how it is made. Put the process in `declared`.
  treatment          a finish or coating. Put it in `declared`.
  behaviour          what it must DO or withstand in service.

Set `comparison` when the requirement states a BOUND rather than a target:

  at_least   "at least 1 mm thick", "a minimum wall of 2 mm", "no thinner than"
  at_most    "at most 50 mm tall", "no more than 6 holes", "must not exceed"
  equals     everything else -- an exact dimension, held within tolerance

A bound is satisfied by ANY value on the satisfying side: "at least 1 mm" is met by
35 mm. Typing a bound as `equals` fails a part that comfortably satisfies it.

A RECORD MAY BOTH MEASURE AND DECLARE, AND MUST WHEN THE REQUIREMENT DOES.

You cannot split a requirement here -- the id list is fixed -- so a requirement that
states a measurable quantity AND a material, process or treatment must carry both.
Nominate the measurement in `measurement`, and put the material, process or treatment
in `declared` on that SAME record. `declared` is not limited to records whose `kind` is
material, process or treatment.

Set `declared_kind` to say WHAT you declared -- material, process or treatment. `kind`
describes the measurement, so on these records it does not describe the declaration.

  "Machined block from 6061-T6 aluminium with overall dimensions 90 x 25 x 12 mm"
      measurement  overall_size_x   declared "6061-T6 aluminium"   declared_kind material

  "Plain cylindrical shaft 20 mm diameter and 110 mm long, turned from 8620 alloy steel"
      measurement  overall_size_z   declared "8620 alloy steel"    declared_kind material

Leaving `declared` empty on such a record loses the material entirely: nothing else in
the run recovers it, the part cannot credit the material it was built from, and the
manufacturing obligation it raised can never be discharged. Measured 2026-08-05, that is
exactly what happened to a correct drive shaft.

`source_text` must be copied from the requirement it came from. `rationale` says why
you chose that kind.

REQUIREMENTS:
{records}
"""


class ExtractionUnavailable(RuntimeError):
    """Typed requirements could not be produced. Never partially applied."""


def extract_requirements(
    model: Any,
    brief: str,
    *,
    max_attempts: int = 2,
) -> RequirementSet:
    """Ask *model* to type the brief's requirements.

    Requires schema-constrained generation. A free-text model cannot be held to the
    kind vocabulary, and the entire value of this step is that a kind is a
    commitment the host then checks against a measurement.
    """

    if not brief.strip():
        raise ExtractionUnavailable("brief is empty")
    complete_structured: Any = getattr(model, "complete_structured", None)
    if getattr(model, "structured_output_version", None) != 1 or not callable(
        complete_structured
    ):
        raise ExtractionUnavailable(
            "typed requirement extraction needs a model with schema-constrained "
            "output; a free-text model cannot be held to the kind vocabulary"
        )
    schema = RequirementSet.model_json_schema()
    prompt = EXTRACTION_PROMPT.format(
        brief=brief.strip(),
        catalogue=catalogue_for_prompt(),
        nomination_accuracy=NOMINATION_ACCURACY,
    )
    last_error = ""
    for _attempt in range(max_attempts):
        try:
            result = complete_structured(prompt, schema, _EXTRACTION_OUTPUT_TOKENS)
            text = result[0] if isinstance(result, tuple) else result
            return RequirementSet.model_validate_json(text)
        except (ValidationError, ValueError, TypeError) as exc:
            last_error = str(exc)[:400]
            prompt = f"{prompt}\n\nREJECTED — fix exactly this: {last_error}"
    raise ExtractionUnavailable(
        f"typed requirement extraction failed after {max_attempts} attempts: {last_error}"
    )


__all__ = [
    "EXTRACTION_PROMPT",
    "facts_view",
    "Binding",
    "ExtractionUnavailable",
    "RequirementReport",
    "RequirementSet",
    "TypedRequirement",
    "bind_requirement",
    "bound_is_satisfied",
    "evaluate",
    "extract_requirements",
    "unproduced_measurement_reason",
]


def extract_for_records(
    model: Any,
    records: Sequence[tuple[str, str]],
    *,
    max_attempts: int = 2,
) -> RequirementSet:
    """Type requirements that ALREADY have ids, and return them under those ids.

    This exists so typed evidence can be matched to the host's requirement records
    WITHOUT comparing wording. Matching by text would reintroduce exactly the string
    matching this module replaces -- and it would fail silently, crediting one
    requirement with another's measurement.

    The model is given the ids and must return them. Anything else is rejected:
    an unknown id is an invention, and a missing id is a claim nobody checked.
    """

    usable = [
        (str(rid), str(text).strip())
        for rid, text in records
        if str(rid).strip() and str(text).strip()
    ]
    if not usable:
        raise ExtractionUnavailable("no requirement records to type")
    complete_structured: Any = getattr(model, "complete_structured", None)
    if getattr(model, "structured_output_version", None) != 1 or not callable(
        complete_structured
    ):
        raise ExtractionUnavailable(
            "typed requirement extraction needs a model with schema-constrained "
            "output; a free-text model cannot be held to the kind vocabulary"
        )
    expected = {rid for rid, _ in usable}
    listing = "\n".join(f"- {rid}: {text}" for rid, text in usable)
    schema = RequirementSet.model_json_schema()
    prompt = RECORD_EXTRACTION_PROMPT.format(
        catalogue=catalogue_for_prompt(),
        records=listing,
        nomination_accuracy=NOMINATION_ACCURACY,
    )
    last_error = ""
    for _attempt in range(max_attempts):
        try:
            result = complete_structured(prompt, schema, _EXTRACTION_OUTPUT_TOKENS)
            text = result[0] if isinstance(result, tuple) else result
            typed = RequirementSet.model_validate_json(text)
            returned = {item.requirement_id for item in typed.requirements}
            if returned != expected:
                invented = sorted(returned - expected)
                missing = sorted(expected - returned)
                raise ValueError(
                    "requirement ids must match the list exactly; "
                    f"invented={invented} missing={missing}"
                )
            return typed
        except (ValidationError, ValueError, TypeError) as exc:
            last_error = str(exc)[:400]
            prompt = f"{prompt}\n\nREJECTED — fix exactly this: {last_error}"
    raise ExtractionUnavailable(
        f"typed requirement extraction failed after {max_attempts} attempts: "
        f"{last_error}"
    )


def proven_by_measurement(
    typed: RequirementSet,
    facts: Mapping[str, Any],
) -> dict[str, Binding]:
    """Return the bindings that a measurement actually proved, keyed by id.

    Only `verified_correct` is returned. A requirement that was measured and found
    WRONG must keep blocking, and one that could not be decided must stay a gap --
    neither is something to hand a caller as evidence.
    """

    proved: dict[str, Binding] = {}
    for requirement in typed.requirements:
        binding = bind_requirement(requirement, facts)
        if binding.verdict == "verified_correct":
            proved[requirement.requirement_id] = binding
    return proved

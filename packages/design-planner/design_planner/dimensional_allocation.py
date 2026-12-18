"""Derive each part's envelope from the assembly's.

Decomposition produces part names and allocated requirement terms. It does not
produce per-part DIMENSIONS, and without them no part is buildable: a desk is
740 mm tall, but nobody stated the top's thickness, so the leg length is
underivable. Measured on the first 9-part run, every part failed with
"the planner identified a required user decision".

This is the step a human does between "list the parts" and "draw one": allocate
the stated envelope across the parts, and where the brief does not determine a
value, choose one EXPLICITLY and say so.

## Why every value carries a derivation

Letting the part-level planner quietly assume a thickness would produce geometry
that measures "correct" against an assumption nobody made -- unverifiable, and
indistinguishable afterwards from a dimension the brief actually specified. So
each allocated dimension records how it was obtained:

  ``stated``   -- copied from a quantity in the brief
  ``derived``  -- computed from stated values and/or other parts, with the
                  arithmetic recorded (``740 - 25 = 715``)
  ``assumed``  -- chosen by the model because the brief does not determine it.
                  Carries a rationale and is REVERSIBLE. An assumed dimension can
                  produce a valid solid but must never support a claim that the
                  part matches the brief on that dimension.

The three are kept separate all the way through, which is the same discipline the
rest of this codebase applies to measured-vs-declared facts.

## What this deliberately does NOT do

It does not check that the allocation closes: that legs plus top actually equal
740, or that the aprons fit between the legs. Consistency is checked downstream
against MEASURED geometry, not against the numbers the model proposed here.
Validating a proposal against itself would prove nothing.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, model_validator

DimensionBasis = Literal["stated", "derived", "assumed"]

# Material declarations have one additional state: `unspecified` means no material
# was named or selected. It is kept out of DimensionBasis because an unspecified
# material is not a dimension provenance category. Downstream, this state suppresses
# the material clause instead of turning an invented fact into a requirement.
MaterialBasis = Literal["stated", "assumed", "unspecified"]

# Phrasings `manufacturing.infer_manufacturing_process` recognises as EXPLICIT.
# Measured 2026-07-30: "3d printed", "laser cut from sheet" and "fabricated" all
# resolve to `unknown`, so an allocation that used them would silently produce an
# unpublishable part. Only phrasings verified to resolve are offered.
MANUFACTURING_PROCESSES: frozenset[str] = frozenset(
    {"machined", "turned", "milled", "FDM printed", "injection molded"}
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

# The host routes EVERY WORD of a brief clause against a closed 100-term geometry
# vocabulary (`cad_verification._VISIBLE_GEOMETRY_TOKENS`). A word outside it that
# is not a material, a treatment, or a quantity becomes an unmet semantic
# obligation -- and that includes ordinary English like `board`, `parallel`,
# `edges`, `prismatic`, `section`, `bar`, `end`, `long`, `wide`, `thick`, and even
# `a` and `the`.
#
# So a geometric description cannot be written in free prose. This is the usable
# subset of the host's vocabulary for describing prismatic and turned parts, taken
# from that allowlist rather than invented, so the two cannot drift.
# EXCLUDED, and why: every word here becomes a feature the vision inspector must
# CONFIRM ON A RENDER, so a word whose truth an external view cannot settle is a
# guaranteed refusal on a part that may be perfectly correct.
#
#   solid     -- a solid cylinder and a capped thick-walled tube render identically.
#                Whether a part is solid is a VOLUME question, and the typed layer
#                already settles it by measurement.
#   internal  -- an internal feature is by definition not on the outside.
#
# `hollow` is kept: an opening is visible, and that is what the word describes from
# the outside. Measured 2026-07-30: `requested-01-solid:fail` refused a wrist pin
# whose geometry verified correct, and nothing about the render could ever have
# satisfied it.
# Each description word becomes an independently gating visual feature, so this
# bounds how many ways one description can refuse a correct part.
MAX_DESCRIPTION_WORDS = 5

GEOMETRY_VOCABULARY: frozenset[str] = frozenset(
    {
        "block", "bore", "boss", "box", "chamfer", "circular", "crown", "cutout",
        "cylinder", "cylindrical", "deck", "external", "face", "faces", "fillet",
        "flange", "flanged", "flat", "groove", "hex", "hexagonal", "hole", "holes",
        "hollow", "lip", "open", "opening", "pattern", "pin", "plate",
        "pocket", "profile", "rectangular", "rib", "ring", "round", "rounded",
        "shaft", "shell", "skirt", "slot", "square", "symmetric", "taper",
        "tapered", "triangular", "wall",
        # CURVED SURFACES. Their absence made a whole class of part inexpressible:
        # every word here describes a plane, a cylinder, a cone or a box, so an
        # aerofoil, an impeller vane or a propeller blade could only be described as
        # something it is not. Measured 2026-07-31: a rotor blade published with
        # `convex_hull_fill_ratio = 1.0000` -- a perfect convex blob -- because nothing
        # in its description implied a curved surface, so no requirement asked for one.
        #
        # `contoured`, `swept`, `freeform` and `aerofoil` are deliberately NOT here:
        # the host router classifies them `not_verifiable`, and a word the host cannot
        # route is a word that blocks the part.
        "curved", "twisted",
    }
)


# Words that assert the part is not solid. A subset of GEOMETRY_VOCABULARY, so the
# rule stays a physical relationship rather than a list of things: whatever says
# "material has been taken out of this", not whatever names a kind of object.
_HOLLOW_TERMS: frozenset[str] = frozenset({"hollow", "shell"})

# The point past which "hollow" has been contradicted, not a target hollowness.
# How hollow a part should be is the design's business and this module does not
# know it. A part filling more than this much of its own bounding box has not been
# hollowed in any sense the word carries.
_HOLLOW_MAX_FILL_RATIO = 0.60

# Words asserting a hexagonal cross-section. A hexagon contributes six flat side
# faces, which is a geometric minimum true of any part in any family -- so this is
# a physical relationship and not a claim about what kind of object it is.
_HEX_TERMS: frozenset[str] = frozenset({"hex", "hexagonal"})

# The floor, not a target. Six is the fewest flats a hexagonal cross-section can
# present; a real part carries more once its ends and features are counted. Left
# loose because a hex head with heavy corner blending can lose countable flats,
# and refusing a correct part costs more than missing a wrong one.
_HEX_MIN_PLANAR_FACES = 6


def _description_words(description: str) -> frozenset[str]:
    """The vocabulary words a description actually uses, lowercased."""

    return frozenset(re.findall(r"[a-z]+", description.lower()))


def ungated_geometry_description() -> bool:
    """Whether the description may name the part instead of a primitive.

    BOTH FENCES ABOVE ARE DOWNSTREAM OF VISION, and neither is a claim about what the
    author can build -- 306 CadQuery methods are permitted and none denied. The closed
    vocabulary exists because the host routes every brief word against
    `cad_verification._VISIBLE_GEOMETRY_TOKENS`; the five-word bound exists because every
    word becomes a feature the vision inspector must confirm on a render.

    Measured 2026-08-06 on the 311-piece V8: all 30 designs reached the author titled
    "Generated engineering CAD part" and described by one primitive. A valve spring was
    briefed "hollow cylinder". Three bolts were briefed "cylindrical shaft" and came out at
    fill 0.785 -- pi/4, a cylinder inscribed in its own box. The model built what it was
    told; the part had been deleted before it arrived.

    With vision off those fences guard a gate that is not running, and the run cannot
    answer what the system builds when it is told what the part IS. This answers it.

    THE COST IS REAL AND IS THE REASON THIS IS OFF BY DEFAULT. The brief is the claim
    source: every clause becomes a mandatory requirement, so a rich description
    manufactures obligations a vision-less run cannot settle. Publication falls. The run
    measures GEOMETRY.
    """

    return os.environ.get("LATTICE_UNGATED_GEOMETRY", "").strip() == "1"


# THE SCHEMA DESCRIPTION IS A PROMPT CHANNEL. Keep it short and keep it teaching.
#
# pydantic puts __doc__ into the generated JSON schema, so every word below reaches the
# allocator as instruction. That cuts both ways, and I learned the second half the
# expensive way.
#
# 24b36248 replaced a 1,344-character docstring with a neutral 200-character one because
# it repeated bore-and-hole examples and anchored the model on hole measurements -- 42 of
# 62 nominations across 77 bench parts were hole_diameter. Measured afterwards on three
# live quadcopter runs, 11 parts each:
#     before  3 distinct measurements, 17 nominations, 11 of them hole_diameter
#     after   1 distinct measurement, 11 nominations, ALL hole_count
# The docstring was doing two jobs. It biased toward holes, AND it was the only place
# telling the model a feature can be an internal DIMENSION rather than a count. Removing
# the bias removed the behaviour, and parts began publishing having promised less.
#
# So the sentence below names the KINDS of value a feature can carry, in the catalogue's
# own terms, with no product word in it. The gear narrative that caused the bias stays
# here in the comment where a human reads it and the model does not.
#
# HISTORY: a part's whole specification used to be three envelope axes and five words of
# description, with no field in which an internal diameter could be written, so nothing
# ever wrote one and the author invented it. Measured on a real run: four parts received
# internal diameters of 20, 20, 28 and 100 mm against mating sizes of 20, 25 and 30 mm,
# one of them computing its diameter as `overall_x - 2.0` because that was the only
# number the brief contained. The host could already measure the value and could not ask
# for one.
class AllocatedFeature(BaseModel):
    """One internal value of a part, bound to a host measurement.

    A feature carries an internal DIMENSION, a COUNT, or a RATIO -- any value the
    overall envelope cannot express. Name the measurement that settles it from the list
    in the prompt, then record the value, the comparison, and the derivation.
    """

    # A short human name for the feature, so a brief reads as engineering rather
    # than as a measurement dump: "bore", "mounting holes", "web thickness".
    name: str = Field(min_length=1, max_length=60)
    # The catalogue measurement that PROVES this feature. Validated against the real
    # catalogue below, so a nomination cannot name a measurement the host lacks.
    measurement: str = Field(min_length=1, max_length=80)
    value: float = Field(ge=0, le=1_000_000)
    # A bound, not always a target. "at least 3 mounting holes" and "a 20 mm bore"
    # are different claims and comparing both for equality fails a correct part.
    comparison: Literal["equals", "at_least", "at_most"] = "equals"
    basis: DimensionBasis
    derivation: str = Field(min_length=1, max_length=400)

    @model_validator(mode="after")
    def _measurement_is_real_and_evidenced(self):
        from .typed_requirements import MEASUREMENTS_BY_NAME

        if self.measurement not in MEASUREMENTS_BY_NAME:
            raise ValueError(
                f"{self.measurement!r} is not a measurement the host can take; "
                "a feature that cannot be measured must not be stated"
            )
        text = self.derivation.strip()
        if not text:
            raise ValueError("every allocated feature must record its derivation")
        if self.basis == "derived" and not any(op in text for op in "+-*/="):
            raise ValueError(
                "a derived feature must show the arithmetic that produced it, "
                f"got {text!r}"
            )
        return self

    @property
    def unit(self) -> str:
        from .typed_requirements import MEASUREMENTS_BY_NAME

        return MEASUREMENTS_BY_NAME[self.measurement].unit


class AllocatedDimension(BaseModel):
    """One dimension of one part, with how it was obtained."""

    axis: Literal["x", "y", "z"]
    value_mm: float = Field(gt=0, le=100_000)
    basis: DimensionBasis
    # `derived` must show its arithmetic; `assumed` must give a reason. A bare
    # number with a label is not provenance.
    derivation: str = Field(min_length=1, max_length=400)

    @model_validator(mode="after")
    def _basis_is_evidenced(self):
        text = self.derivation.strip()
        if not text:
            raise ValueError("every allocated dimension must record its derivation")
        if self.basis == "derived" and not any(op in text for op in "+-*/=" ):
            raise ValueError(
                "a derived dimension must show the arithmetic that produced it, "
                f"got {text!r}"
            )
        return self


class AllocatedPart(BaseModel):
    """One part's envelope."""

    part_key: str
    part_name: str = Field(min_length=1, max_length=200)
    dimensions: list[AllocatedDimension] = Field(min_length=3, max_length=3)
    # THE INTERNAL DIMENSIONS. Three envelope axes describe a box; they cannot
    # describe a part. Everything that makes a gear a gear rather than a disc -- its
    # bore, its hole pattern, its web -- lives here, and before this field existed
    # the author had to invent all of it.
    #
    # Bounded, and default-empty. Each feature becomes a mandatory requirement, so a
    # part carrying eight of them must satisfy eight more gates; a plain shaft should
    # carry none and is not penalised for it. The cap is a deliberate ceiling on how
    # much a single allocation can commit the author to.
    features: list[AllocatedFeature] = Field(default_factory=list, max_length=32)
    # Free-text note on the part's function within the assembly. Recorded, never
    # briefed: a purpose is not measurable on a solid.
    role: str = Field(default="", max_length=300)
    # How the part LOOKS, in terms a measurement can settle. This is what gets
    # briefed to the author, instead of the part's name.
    #
    # Measured 2026-07-29: a brief naming "Desktop top panel" is refused with
    # "semantic property claims are not_verifiable from rendered geometry:
    # not_verifiable:desktop, not_verifiable:top, not_verifiable:panel" -- every
    # clause becomes a mandatory requirement and nothing about a 1400x700x25 box
    # proves it is a desktop. The same solid briefed as "a flat rectangular plate
    # with square corners and no holes" published with verdict PASS.
    geometric_description: str = Field(min_length=3, max_length=1200)
    # A part with no stated process CANNOT PUBLISH. Measured 2026-07-30 on two
    # otherwise-identical briefs: with "machined from aluminium" the part produced
    # a verified solid; without it the same geometry was refused because the
    # planner rewrote its requirements into "The component shall be ..." wording,
    # and `the`, `component`, `shall`, `be` are all unverifiable words.
    #
    # So the process is allocated like a dimension, with a basis. An ASSUMED
    # process is honest as long as it is labelled; an unlabelled one is not, and a
    # missing one blocks the part entirely.
    manufacturing_process: str
    manufacturing_process_basis: DimensionBasis = "assumed"
    manufacturing_process_derivation: str = Field(min_length=1, max_length=300)
    # A process with no material is an incomplete declaration. The host's declared
    # manufacturing evidence requires a material, a process, AND their consistency --
    # all three -- so a brief saying only "machined" can never satisfy it, and the
    # part is refused however correct its geometry. Measured 2026-07-30: the cylinder
    # head, crankcase and head gasket were all refused for exactly this, each with
    # verified-correct geometry in hand.
    #
    # This is a DECLARATION, not a measurement, and the host records it as such:
    # capturing it "verifies the declaration exists, not the physical material".
    # Free text rather than a closed list -- a material vocabulary is precisely the
    # product-family hardcoding this system is being taken away from.
    material: str = Field(min_length=2, max_length=80)
    material_basis: MaterialBasis = "assumed"
    material_derivation: str = Field(min_length=1, max_length=300)

    @model_validator(mode="after")
    def _conditional_features_state_their_gate(self):
        """A conditional measurement needs the feature that establishes it.

        `hole_diameter` is conditional on `hole_count >= 2`. Nominating it without
        allocating the holes produces a requirement nothing can settle: the precondition
        is unmet, the measurement is never taken, and C7 refuses the part for a feature
        it was never told to build.

        MEASURED on bench-e2, 10 assemblies, 77 parts: 44 of 47 conditional nominations
        arrived with no sibling satisfying their gate, and the resulting refusals were the
        dominant family -- 38 clauses, twice the next. After the prompt began naming each
        gate (48ab64b9), a four-stroke re-measure moved to 3 satisfied of 5.

        THIS GUARD WAS DELIBERATELY NOT SHIPPED AT 44 OF 47. A fail-closed check that
        rejects nearly every allocation is a wall, not a backstop -- it would have turned a
        common mistake into a total outage. At 2 of 5 the proportion inverts and it becomes
        what it should be: the thing that catches what the prompt missed.

        Both halves of the rule are read from the catalogue entry that enforces it
        downstream, so this cannot drift from `_precondition_unmet`.

        Sits on the PART rather than the feature because it needs the sibling set;
        `AllocatedFeature._measurement_is_real_and_evidenced` validates catalogue
        membership and cannot see other features.
        """

        from .typed_requirements import MEASUREMENTS_BY_NAME

        stated = {feature.measurement: feature for feature in self.features}
        for feature in self.features:
            entry = MEASUREMENTS_BY_NAME.get(feature.measurement)
            if entry is None or entry.availability != "conditional":
                continue
            gate = entry.precondition_measurement
            if not gate:
                continue
            sibling = stated.get(gate)
            if sibling is None:
                raise ValueError(
                    f"feature {feature.name!r} nominates {feature.measurement}, which the "
                    f"host can only measure when {gate} >= "
                    f"{entry.precondition_minimum:g}; state {gate} as its own feature or "
                    "drop this one"
                )
            if float(sibling.value) < entry.precondition_minimum:
                raise ValueError(
                    f"feature {feature.name!r} nominates {feature.measurement}, which "
                    f"needs {gate} >= {entry.precondition_minimum:g}, but {gate} is "
                    f"stated as {sibling.value:g}"
                )
        return self

    @model_validator(mode="after")
    def _process_is_one_that_resolves(self):
        if self.manufacturing_process not in MANUFACTURING_PROCESSES:
            raise ValueError(
                "manufacturing_process must be one of "
                f"{', '.join(sorted(MANUFACTURING_PROCESSES))}; "
                f"got {self.manufacturing_process!r} -- other phrasings resolve to "
                "`unknown` and the part then cannot publish"
            )
        return self

    @model_validator(mode="after")
    def _description_uses_only_verifiable_words(self):
        """Reject a description the host cannot check word by word.

        Caught here rather than after a ~2 minute authoring run and a publication
        refusal. The host's message names the offending token but not the rule, so
        without this the same unverifiable word recurs run after run.
        """

        words = [w for w in re.findall(r"[a-z]+", self.geometric_description.lower())]
        if ungated_geometry_description():
            # Both checks below bound how many ways a RENDER can refuse a correct part.
            # With vision off there is no render, and the whole question is what the
            # author builds when the part is named. `_HEX_TERMS` and `_HOLLOW_TERMS` still
            # read this description afterwards, and both settle on measurement rather than
            # opinion, so they keep working -- and can finally fire, because until now the
            # planner was forbidden from writing the words they look for.
            return self
        # Every word becomes a required visual feature, so a long description is a
        # long list of independent ways for a CORRECT part to be refused. Measured
        # 2026-07-30 across four engine runs: vision was the largest single refusal
        # cause, and the unconfirmable terms were generic nouns a helpful model added
        # (`boss`, `deck`, `flange`, `profile`, `rib`). Bounded here, where the cost
        # is one rejected field, rather than after a ~4 minute authoring run.
        unknown = [w for w in words if w not in GEOMETRY_VOCABULARY]
        if unknown:
            raise ValueError(
                "geometric_description may use only these words: "
                f"{', '.join(sorted(GEOMETRY_VOCABULARY))}. "
                f"Remove or replace: {', '.join(sorted(set(unknown)))}"
            )
        if not any(w in GEOMETRY_VOCABULARY for w in words):
            raise ValueError("geometric_description must name at least one shape term")
        # Length is checked LAST, after the word list. An illegal word is the more
        # specific defect and naming it is far more actionable than "too long" -- and
        # a description can easily be both.
        if len(words) > MAX_DESCRIPTION_WORDS:
            raise ValueError(
                f"geometric_description uses {len(words)} words and every word becomes "
                f"a feature vision must confirm on a render; use at most "
                f"{MAX_DESCRIPTION_WORDS} and name the shape rather than an inventory "
                f"of everything on it: {self.geometric_description!r}"
            )
        return self

    @model_validator(mode="after")
    def _one_dimension_per_axis(self):
        axes = [dimension.axis for dimension in self.dimensions]
        if sorted(axes) != ["x", "y", "z"]:
            raise ValueError(f"{self.part_key} must allocate exactly x, y and z; got {axes}")
        if not _IDENTIFIER.fullmatch(self.part_key):
            raise ValueError(
                f"part_key must be a lowercase-hyphen identifier; got {self.part_key!r}"
            )
        return self

    def envelope_mm(self) -> tuple[float, float, float]:
        by_axis = {dimension.axis: dimension.value_mm for dimension in self.dimensions}
        return by_axis["x"], by_axis["y"], by_axis["z"]

    def assumed_axes(self) -> tuple[str, ...]:
        return tuple(d.axis for d in self.dimensions if d.basis == "assumed")

    def is_fully_specified(self) -> bool:
        """True when no dimension was invented.

        A part with an assumed dimension can still be built; it simply cannot
        support a claim that it matches the brief on that axis.
        """

        return not self.assumed_axes()


class DimensionalAllocation(BaseModel):
    """The full allocation across a decomposition."""

    parts: list[AllocatedPart] = Field(min_length=1, max_length=512)
    assumptions: list[str] = Field(default_factory=list, max_length=128)

    @model_validator(mode="after")
    def _keys_are_unique(self):
        keys = [part.part_key for part in self.parts]
        if len(keys) != len(set(keys)):
            raise ValueError("allocation must not repeat a part_key")
        return self

    def by_key(self) -> dict[str, AllocatedPart]:
        return {part.part_key: part for part in self.parts}


ALLOCATION_PROMPT = """You are allocating dimensions across the parts of one design.

The decomposition below lists every part. Your task is to give each part its
overall bounding envelope in millimetres, on x, y and z, so that each part could
be drawn on its own.

For EVERY dimension state how you obtained it:

  "stated"  — the brief gives this number directly. Copy it.
  "derived" — you computed it from stated numbers or from other parts. The
              derivation MUST show the arithmetic, e.g. "740 - 25 = 715".
  "assumed" — the brief does not determine it and you chose a reasonable value.
              The derivation MUST say why, e.g. "desk tops are commonly 25 mm;
              not stated in the brief".

INTERNAL FEATURES — the numbers an envelope cannot carry.

An envelope describes a box and encodes no internal value. A part whose internal
dimensions are unstated has them INVENTED: measured, four parts received internal
diameters of 20, 20, 28 and 100 mm against mating sizes of 20, 25 and 30 mm.

State them in `features` (up to 8, or none). Each needs `name` in plain words, a
`measurement` from the list below, a `value` in that measurement's unit, a
`comparison` (equals / at_least / at_most), and `basis` + `derivation` exactly as for
a dimension. A feature you cannot name a measurement for must NOT be stated: it would
become a requirement nothing can settle and would block the part.

A part that ENCLOSES a volume has that void unstated too, and it is exactly a number
the envelope cannot carry. Measured: a cylinder block published filling 76% of its own
bounding box -- a solid brick with the bores drilled through it -- because its envelope
and its bores were both satisfied and nothing else was asked. State the void like any
other feature, with the measurement that settles how much of the box is material.

The obligation follows the VOID, never the kind of part. A part that is solid states
nothing here, and asking a solid part to be mostly empty refuses a correct one.

WHERE TWO PARTS MEET THE NUMBERS MUST BE THE SAME NUMBER. Two mating sizes are one
dimension used twice -- derive the second from the first and say so.

Read the whole measurement list before choosing. Every entry is eligible; pick by what
evidence the part needs, not by list position or familiarity.

{measurements}

Also give each part a `geometric_description` built ONLY from this word list:

{vocabulary}

Use nothing else -- no articles, no connecting words, no units, no other nouns or
adjectives. Every word is routed against the host's geometry vocabulary and any
word outside it blocks the part, including ordinary English like "board",
"parallel", "edges", "prismatic", "bar", "long", "thick", "a" and "the".

Use AT MOST 5 words, and name the BASE SHAPE only.

A part that ENCLOSES a void is not the solid it would otherwise be, and `hollow` names
that base shape rather than a feature added to it. Measured: an enclosure whose brief
asked for an internal cavity was described "rectangular block" and built filling 96% of
its own bounding box -- a solid billet where a box was wanted. Say `hollow` when the
part is not solid.

Every word here is a claim about the WHOLE part that vision must confirm on a
rendered image, so each is an independent way for a correct part to be refused and
two words naming different overall shapes cannot both be true. Measured 2026-07-30:
a connecting rod whose geometry verified correct was refused on "profile", "rib",
"round" and "boss" -- four gates from one helpful sentence.

Anything ADDED to that shape -- flats, a hex head, a slot, a rim, repeated teeth --
goes in `features` with the measurement that settles it, never here. Here it is a
word to argue about; there it is a number the host measures. Measured 2026-07-31:
"cylindrical shaft flat faces" was refused, "the overall artifact is a plain
cylinder and lacks the flat faces".

  good: "flat rectangular plate square faces"
  good: "rectangular block flat faces"
  bad:  "hollow rectangular block bore deck opening wall flange"  (7 gates)
  bad:  "cylindrical shaft flat faces"   (two overall shapes; put the flats in
                                          `features` as a planar face count)
  bad:  "a flat rectangular board with parallel edges"  (a, board, parallel, edges)
  bad:  "square-section prismatic bar"                  (section, prismatic, bar)
  bad:  "the desktop surface"                           (the, desktop, surface)

Say nothing about purpose, material, position, or quality.

Finally give each part a `manufacturing_process`, chosen from exactly:

  machined, turned, milled, FDM printed, injection molded

A part with no process cannot be verified at all, so one must be chosen. Set
`manufacturing_process_basis` to "stated" only if the request names the process;
otherwise "assumed", and say in `manufacturing_process_derivation` why that
process suits the part's shape and size.

Give each part a `material` as well -- a plain engineering material name such as
"aluminium", "6061-T6 aluminium", "grey cast iron", "304 stainless steel",
"ABS", "PTFE". If the request does not name a material and you do not choose one,
use the exact value `unspecified` and set `material_basis` to `unspecified`.
Set `material_basis` to "stated" only if the request names the material; otherwise
use "assumed" when you choose one, and say in `material_derivation` why that
material suits the part's duty, its process, and the parts it touches. An
`unspecified` material is recorded but must not be emitted as a declaration.

The material must be CONSISTENT with the process you chose: an injection molded
part is a polymer, a turned part is not a casting. Choose the material and the
process together.

Rules:
- Never label an assumption "derived" or "stated". A wrong basis is worse than an
  assumption, because it hides that a number was invented.
- Prefer deriving over assuming. If the brief says a desk is 740 mm tall and you
  assume a 25 mm top, the leg length is DERIVED as 740 - 25 = 715, not assumed.
- Dimensions are the part's own overall bounding box, not the assembly's.
- Every part in the decomposition must appear exactly once, keyed by its key.
- part_key must be lowercase letters, digits and hyphens only.

REQUEST:
{request}

PARTS (key — name):
{parts}

INTERFACES (these parts touch, so their mating dimensions must agree):
{interfaces}
"""


def build_allocation_prompt(
    request: str,
    parts: Sequence[Mapping[str, str]],
    interfaces: Sequence[Mapping[str, str]],
) -> str:
    part_lines = "\n".join(f"  {p['key']} — {p['name']}" for p in parts) or "  (none)"
    interface_lines = (
        "\n".join(
            f"  {i.get('name', '?')}: {i.get('a', '?')} <-> {i.get('b', '?')}"
            f" ({i.get('relationship', 'unspecified')})"
            for i in interfaces
        )
        or "  (none)"
    )
    if ungated_geometry_description():
        # The prompt has to be cut as well as the validator. Handing over the closed list
        # and the five-word rule and then accepting anything teaches the fence straight
        # back in: a model reads the instruction, not the validator.
        head, _, tail = ALLOCATION_PROMPT.partition(
            "Also give each part a `geometric_description` built ONLY from this word list:"
        )
        _, _, after = tail.partition("Say nothing about purpose, material, position, or quality.")
        return (head + _UNGATED_DESCRIPTION_INSTRUCTION + after).format(
            request=request.strip(),
            parts=part_lines,
            interfaces=interface_lines,
            measurements=_feature_measurements_for_prompt(),
        )
    return ALLOCATION_PROMPT.format(
        request=request.strip(),
        parts=part_lines,
        interfaces=interface_lines,
        vocabulary="  " + ", ".join(sorted(GEOMETRY_VOCABULARY)),
        measurements=_feature_measurements_for_prompt(),
    )


# Replaces the closed-vocabulary block when the fence is lifted. It asks for the OPPOSITE
# of the default instruction: name the part, name what is on it, and let the length follow
# the part rather than a gate count.
_UNGATED_DESCRIPTION_INSTRUCTION = """Also give each part a `geometric_description` that says WHAT THE PART IS and what is
on it, in plain engineering English. Name the part. Name its features: teeth, coils,
lobes, a hex head, a thread, a flange, a web, a bolt circle, a journal, a groove, a
taper, a curved face. Say how many of each where a count is known.

  good: "helical compression spring, 8 active coils, 3.2 mm wire, closed ground ends"
  good: "hex head bolt, M12 thread, 18 mm across the flats, flanged washer face"
  good: "flywheel disc with a shrunk-on ring gear and a 6-bolt crankshaft flange"
  bad:  "cylinder"        (names a primitive, not the part)
  bad:  "circular plate"  (a flywheel is not a plate)

Describe the part a machinist would recognise. Do NOT flatten it to the primitive it
most resembles -- that is the single thing this field must not do.
"""


def _feature_measurements_for_prompt() -> str:
    """The measurements a FEATURE may nominate, read from the live catalogue.

    Only measurements that describe something INSIDE the envelope. The overall-size
    entries are excluded deliberately: those are what `dimensions` already carries,
    and offering them here invites a part's own thickness to be typed as a bore --
    which is exactly the mis-nomination that refused a 130 x 130 x 35 mm gear with
    "measured 100 against 35".
    """

    from .typed_requirements import MEASUREMENT_CATALOGUE

    # NAMES AND UNITS ONLY, NOT THE FULL CATALOGUE PROSE.
    #
    # The descriptions ran to 3,103 characters and the whole feature section reached
    # 5,017 -- 55% of the allocation prompt -- which pushed the geometry-vocabulary
    # constraint 5,718 characters in. Measured immediately after: a turbine that had
    # allocated cleanly before failed vocabulary validation TWICE and produced zero
    # parts, taking the bench from 0.952 geometry to 0.789. Instructions are not free,
    # and a long one can crowd out a constraint that was already load-bearing.
    #
    # A name and a unit are enough to nominate; the model does not need each
    # measurement's rationale to pick one.
    always, conditional = [], []
    for entry in MEASUREMENT_CATALOGUE:
        # The overall/oriented entries are what `dimensions` already carries; offering
        # them here invites a part's own thickness to be typed as a bore. Everything else
        # is eligible, INCLUDING ratio-valued entries.
        #
        # Measured 2026-08-02: the old unit filter {mm, count, deg} silently dropped
        # bounding_box_fill_ratio and convex_hull_fill_ratio from the list entirely. A
        # brief saying "hollow rectangular block" then had no measurement to nominate, the
        # word went to vision, and vision cannot see hollowness from an external render --
        # four refusals on one bench assembly. The model was never shown the measurement
        # that settles it.
        if entry.name.startswith(("overall_size", "oriented_size", "bounding_box_mm")):
            continue
        if entry.unit not in {"mm", "count", "deg", "ratio", "mm2", "mm3"}:
            continue
        if entry.availability == "conditional":
            # NAME THE GATE, NOT JUST THE CONDITION.
            #
            # "only if the part HAS the feature" told the model a precondition
            # existed without saying what would establish it. Measured on bench-e2
            # across 10 assemblies: 44 of 47 conditional nominations arrived with no
            # sibling feature satisfying their gate -- six connecting-rod-shaped parts
            # nominated `hole_diameter`, which needs `hole_count >= 2`, and allocated
            # no hole count at all. Those became the dominant refusal family, 38
            # clauses, twice the next.
            #
            # The gate is read from the same catalogue entry that enforces it, so this
            # cannot drift from the rule downstream.
            # DESCRIBE THE MEASUREMENT, DO NOT ADD A TASK.
            #
            # This first read "(state hole_count >= 2 too)". Measured 2026-08-02 on the
            # quadcopter, 11 parts both runs: nominations went from
            #   11 hole_diameter, 4 bolt_circle_diameter, 2 hole_count   (3 distinct)
            # to
            #   11 hole_count                                            (1 distinct)
            # Told that a conditional measurement carries an extra obligation, the model
            # took the cheaper path -- state the gate alone and never nominate the
            # conditional at all. Rational response to the instruction as written, and the
            # opposite of the intent.
            #
            # Stating the precondition as a PROPERTY of the measurement leaves it a
            # candidate. The unsatisfiable case is rejected by the allocation validator
            # below, which is the right place for a rule: the model chooses, the host
            # enforces.
            gate = entry.precondition_measurement
            suffix = (
                f" (needs {gate} >= {entry.precondition_minimum:g})"
                if gate
                else ""
            )
            conditional.append(f"{entry.name} [{entry.unit}]{suffix}")
        else:
            always.append(f"{entry.name} [{entry.unit}]")
    lines = ["  " + ", ".join(always)]
    if conditional:
        # Deliberately terse. The docstring above records that adding 3,103 characters
        # of catalogue prose here once pushed the geometry-vocabulary constraint out of
        # reach and took the bench from 0.952 geometry to 0.789. This adds ~260.
        # Stated as a CONDITION on the measurement, not as a task for the model. The
        # earlier wording ("you must ALSO state the feature that proves it") made every
        # conditional measurement cost an extra nomination, and the model responded by
        # abandoning them: quadcopter went from 3 distinct measurements to 1, all of them
        # the gate itself. The allocation validator rejects an unsatisfied gate, so the
        # guarantee does not depend on the prompt pre-empting the choice.
        lines.append(
            "  measurable only when the part has the feature, so state that feature too: "
            + ", ".join(conditional)
        )
    return "\n".join(lines)


class AllocationUnavailable(RuntimeError):
    """The allocation could not be produced. Never partially applied.

    A half-allocated decomposition would author some parts against real numbers
    and others against nothing, and the resulting set would look like a coherent
    object while not being one.
    """


def _rejection_detail(exc: Exception) -> str:
    """Render a rejection so the retry can act on ALL of it, not the first fragment.

    The retry appends this to the prompt as "fix exactly this". Pydantic's default
    rendering inlines the offending `input_value` for every entry, so one error can
    consume the entire budget and the model is told to fix what it cannot see.

    Measured against the real model with a payload producing 40 errors: the default
    rendering is 8836 characters and its first 400 contain no complete entry, while
    `location: message` fits the same 40 in 998.

    Not hypothetical. On `bench-65-20260802-164918` a gearbox raised 10 validation
    errors and a pump 14; both were truncated after roughly one, both exhausted their
    retries, and 28 parts were never authored. The retained child output shows the cut
    landing mid-word, on `Value error, feature 'inner_r`.

    Plain exceptions pass through unchanged -- the coverage rejection in
    `allocate_dimensions` is an ordinary string and must keep working.
    """

    errors = getattr(exc, "errors", None)
    if not callable(errors):
        return str(exc)
    try:
        entries = errors()
    except TypeError:
        return str(exc)
    rendered = []
    for entry in entries:
        location = ".".join(str(part) for part in entry.get("loc", ()))
        message = str(entry.get("msg", "")).strip()
        rendered.append(f"{location}: {message}" if location else message)
    return "; ".join(rendered) or str(exc)


# THE ALLOCATOR MUST ASK FOR ROOM TO ANSWER.
#
# `complete_structured` gives 32,768 tokens to a caller that states nothing, and this one
# stated nothing. Measured 2026-08-06 on a full V8 that never built a part:
#
#     plan: 23 part designs, 228 pieces, 8 interfaces
#     GeminiTruncatedResponseError ... 217465 characters of partial output
#     (output_tokens=32753)
#
# The placement path was given a budget in 1a16b68b and corrected twice after; this caller
# was never checked.
#
# HEADROOM, NOT ARITHMETIC, and the difference is deliberate. Run 6 allocated 24 designs
# and run 9 allocated 28 inside the same default, and this run died on 23 -- so the count
# does not predict the size. The response carries a derivation string per axis per part,
# and how much prose a model spends on "740 - 25 = 715" varies far more than the part
# count does. So the floor sits well above the value that failed and the slope only adds
# to it.
_ALLOCATION_TOKENS_PER_DESIGN = 900
_ALLOCATION_MIN_OUTPUT_TOKENS = 49_152

# Above the provider ceiling the call is refused at the transport, which is not a verdict
# anyone can read. A decomposition too large to allocate must reach a stated refusal.
ALLOCATION_MAX_OUTPUT_TOKENS = 65_536


def allocation_token_budget(design_count: int) -> int:
    """Output tokens needed to allocate *design_count* designs in one answer."""

    wanted = _ALLOCATION_MIN_OUTPUT_TOKENS + max(0, design_count) * _ALLOCATION_TOKENS_PER_DESIGN
    return min(wanted, ALLOCATION_MAX_OUTPUT_TOKENS)


def allocate_dimensions(
    model: Any,
    request: str,
    parts: Sequence[Mapping[str, str]],
    interfaces: Sequence[Mapping[str, str]] = (),
    *,
    # FOUR, NOT TWO. Two attempts give the model exactly ONE correction: the first is
    # the original ask and only the second has ever seen a rejection.
    #
    # Measured on `bench-72-20260803-010505`: three of ten designs lost every part this
    # way -- 29 parts, against 20 lost to publication refusal across the other seven.
    # Bookshelf returned 1 of 6 parts; gearbox split one planned bearing into two;
    # turbine wrote prose where arithmetic was required, on one feature of one part, and
    # six parts were discarded for it. Every rejection was accurate and specific, and
    # `_rejection_detail` puts all of them in the prompt.
    #
    # Each retry carries the accumulated rejections, so a third attempt sees strictly
    # more than the second did. The cost is paid only on the failing path -- an
    # allocation call measured 3108 in / 4691 out tokens -- which is cents against a
    # design that otherwise authors nothing at all.
    #
    # NOT a claim that more attempts converge. The gearbox disagreement is semantic (one
    # bearing at each end of a shaft is correct engineering, and the contract wants the
    # planner's key verbatim) and may never resolve. It is a claim that one correction is
    # too few to find out.
    max_attempts: int = 4,
) -> DimensionalAllocation:
    """Ask *model* to allocate an envelope to every part.

    Requires a model advertising schema-constrained generation. A free-text model
    cannot be held to the basis vocabulary, and the whole value of this step is
    that "assumed" cannot be quietly relabelled.
    """

    if not parts:
        raise AllocationUnavailable("no part nodes to allocate")
    complete_structured: Any = getattr(model, "complete_structured", None)
    if getattr(model, "structured_output_version", None) != 1 or not callable(
        complete_structured
    ):
        raise AllocationUnavailable(
            "dimensional allocation requires a model with schema-constrained "
            "output; a free-text model cannot be held to the stated/derived/"
            "assumed distinction, which is the point of this step"
        )

    schema = DimensionalAllocation.model_json_schema()
    prompt = build_allocation_prompt(request, parts, interfaces)
    expected = {part["key"] for part in parts}
    budget = allocation_token_budget(len(parts))
    last_error = ""
    for _attempt in range(max_attempts):
        try:
            result = complete_structured(prompt, schema, budget)
            text = result[0] if isinstance(result, tuple) else result
            allocation = DimensionalAllocation.model_validate_json(text)
        except (ValidationError, ValueError, TypeError) as exc:
            # 4000, not 400. The budget has to hold every rejection, because the model
            # is about to be told to fix exactly this and a design dies when it cannot
            # see nine of its ten problems. `_rejection_detail` removes the input dumps
            # that made the old budget unaffordable, so this is far less text per error.
            last_error = _rejection_detail(exc)[:4000]
            prompt = f"{prompt}\n\nREJECTED — fix exactly this: {last_error}"
            continue
        produced = {part.part_key for part in allocation.parts}
        missing = expected - produced
        extra = produced - expected
        if missing or extra:
            last_error = (
                f"allocation must cover every part exactly once; "
                f"missing={sorted(missing)} unexpected={sorted(extra)}"
            )
            prompt = f"{prompt}\n\nREJECTED — fix exactly this: {last_error}"
            continue
        return allocation
    raise AllocationUnavailable(
        f"dimensional allocation failed after {max_attempts} attempts: {last_error}"
    )


def part_brief_with_envelope(
    part: AllocatedPart,
    request: str = "",
) -> str:
    """Build a buildable brief for one allocated part.

    MINIMAL BY NECESSITY. Every clause in a brief becomes a MANDATORY requirement,
    and a requirement that no measurement can settle earns no evidence, produces no
    requirement rule, and blocks publication. Two earlier versions failed on this:

    1. Inlining each dimension's derivation made "740 - 25 = 715" read as two
       further requirements.
    2. Carrying the parent request made "a single part of a desk 1400 mm wide by
       700 mm deep by 740 mm tall" a mandatory requirement of a 25 mm panel --
       unverifiable, and it injected the assembly's 740 mm into the part's own
       requirement set. The part's role ("primary work surface") failed the same
       way: true, useful, and not measurable on a solid.

    So the brief states only what a measurement can settle about THIS part: what it
    is, and how big it is. Context and provenance live in the assembly record,
    where they stay auditable without being asserted as requirements.

    C1/C2 measured at the publication seam: the host-written wall clause itself
    becomes a mandatory unmeasured quantity, and stating one envelope fact twice
    leaves the host unable to verify its own number. The live classifier returned
    ``('unit-bearing-scalar',)`` for
    ``'rectangular block flat faces, 50 mm by 50 mm by 725 mm; minimum wall
    thickness at least 1 mm; material: 6061-T6 aluminium; milled; overall 50 x 50
    x 725 mm.'``; it returned the same class when the envelope was stated once
    with the wall clause kept, and ``()`` when the wall clause was removed. This is
    the repo's named bug class -- "two copies of one fact, maintained separately" --
    landing at the publication seam.

    ``request`` is accepted and deliberately unused, so callers that pass it do not
    silently reintroduce the failure.
    """

    x, y, z = part.envelope_mm()
    # The GEOMETRIC description, not the part name. A name is an identity claim and
    # identity is not decidable from geometry, so briefing it blocks the part.
    subject = part.geometric_description.strip().rstrip(".,;")
    # The process must be present or the part cannot publish at all -- measured.
    # When selected, material uses the EXPLICIT `material: X; <process>;` form,
    # not the verb form. An unspecified material is omitted from the claim source.
    #
    # "milled from A356 aluminium" reads naturally and captures nothing: the host's
    # material extractor matches `made|machined|manufactured|printed|formed`, and
    # `milled` is not among them, so the material silently vanished while the process
    # was captured. Two vocabularies that have to agree, maintained separately -- the
    # allocation's process list and the extractor's verb list -- and they had already
    # drifted. `material:` is unambiguous and independent of both, so a new process
    # cannot break material capture again.
    #
    # `test_every_process_yields_a_complete_declaration` pins this: every process this
    # module may allocate must produce all three declared assertions.
    # THE MINIMUM WALL IS STILL MANDATORY. It moved; it did not go away.
    #
    # It is the DOMINANT authoring failure across the whole bench: 36 of 38
    # deterministic repair reasons are `design-intent-cnc-min-wall`, walls of
    # 0.05-0.97 mm against a 1 mm limit, on bearings, rings, gears and shroud rings.
    # The model builds unmanufacturable walls because nobody tells it the limit, then
    # burns three repair attempts on a constraint it was never given.
    #
    # ADDING the clause to the brief is what was measured harmful, not removing it.
    # `OVERNIGHT_PLAN.md` 07-31 ~00:40, "THE WALL CLAUSE MADE IT WORSE. MEASURED,
    # REVERTED.":
    #
    #     engine11  6/7  published (86%)   WITHOUT the clause, best rate recorded
    #     engine12  4/10 published (40%)   WITH it
    #
    # because `minimum_wall_thickness_mm` is only produced when a part HAS a wall, so
    # a solid wrist pin, valve or connecting rod nominated a measurement that could
    # never arrive -- four solid parts refused for a constraint meaningless on them.
    # The availability mechanism resolves that at the root: the measurement is
    # `conditional` with the precondition "a fully solid part has none", so a solid
    # part's nomination is `not_applicable` -- recorded, credited with nothing, and
    # NOT blocking -- while a 0.06 mm wall is still `verified_wrong`.
    #
    # What changed is the CHANNEL, not the obligation. As a brief clause the limit was
    # a number the host wrote into its own claim source and then could not settle, so
    # it downgraded every walled part to PRELIMINARY on its own. It now travels as a
    # structured `host_constraints` record in allocation provenance, where it carries
    # its measurement identity and is compared rather than parsed.
    #
    # Internal feature allocations travel the same way. Do not repeat either here:
    # this brief is reparsed into requirements, so repeating one would create a second
    # claim that can drift from its measurement identity. The canonical state consumes
    # the structured record directly.
    #
    # `;` between every clause, never `,`. The separator is not cosmetic -- the
    # requirement splitter treats `;` as a clause boundary, so a comma silently welds
    # the shape description onto the material declaration as one clause.
    # AN UNSPECIFIED MATERIAL IS OMITTED, NOT INVENTED.
    #
    # The brief IS the claim source: every clause in it becomes a mandatory
    # requirement. Writing `material: <something>` when nobody chose a material
    # manufactures an obligation about a fact the system invented, then holds the
    # part hostage to it. Nine separate attempts tried to make the VERIFIER excuse
    # that, and all nine failed, because the obligation was in the wrong lane to
    # begin with. An absent declaration is honest; an invented one is not.
    #
    # The value stays visible in `allocation_provenance` either way, so an
    # unspecified material remains auditable without being asserted.
    material_clause = (
        ""
        if part.material_basis == "unspecified"
        else f"material: {part.material.strip().rstrip('.,;')}; "
    )
    return (
        f"{subject}; "
        f"{material_clause}"
        f"{part.manufacturing_process}; "
        f"overall {x:g} x {y:g} x {z:g} mm."
    )


def _minimum_wall_policy(manufacturing_process: str) -> tuple[float, str]:
    """The wall limit AND the process name it was read under.

    Read from `PROCESS_MIN_WALL_MM` rather than restated here: a second copy of these
    thresholds is a second thing to drift, and this file has already been bitten twice
    today by two vocabularies that had to agree and did not.

    Both values come back together because the derivation string that records this
    policy has to name the process the lookup actually used. Deriving that process a
    second time at the call site is the same defect one level down -- one fact,
    computed twice, free to disagree.
    """

    from agent_orchestrator.manufacturing import infer_manufacturing_process
    from design_state.manufacturing import PROCESS_MIN_WALL_MM

    derived = infer_manufacturing_process(manufacturing_process).process
    return float(PROCESS_MIN_WALL_MM.get(derived, 0.0) or 0.0), derived


def _minimum_wall_mm(manufacturing_process: str) -> float:
    """The wall limit alone, for callers that do not need its provenance."""

    return _minimum_wall_policy(manufacturing_process)[0]


def allocation_provenance(part: AllocatedPart) -> dict[str, object]:
    """The record that the brief deliberately omits.

    Kept beside the part's result so an assumed dimension remains visible without
    being fed to the author as though it were a requirement.
    """

    # HOST POLICY, NOT USER INTENT, AND NOT A MODEL'S ASSUMPTION.
    #
    # `basis` is deliberately "policy_default" rather than any DimensionBasis value.
    # A minimum wall is neither stated by the requester nor assumed by a model: it is
    # a certified versioned rule the host will hold the part to. That distinction is
    # load-bearing downstream -- a policy default may gate publication, where an
    # assumption may not.
    minimum_wall, derived_process = _minimum_wall_policy(part.manufacturing_process)
    host_constraints: list[dict[str, object]] = []
    if minimum_wall:
        host_constraints.append(
            {
                "name": "minimum wall thickness",
                "measurement": "minimum_wall_thickness",
                "value": minimum_wall,
                "comparison": "at_least",
                "basis": "policy_default",
                "derivation": f"PROCESS_MIN_WALL_MM[{derived_process}]",
            }
        )

    # A PART DESCRIBED AS HOLLOW MUST MEASURE HOLLOW.
    #
    # Every word of `geometric_description` becomes a feature VISION confirms from a
    # render, and a prose classifier looking at a drilled brick will agree that it is
    # hollow. Measured 2026-08-06: a V8 engine block described "rectangular block
    # hollow" published with `bounding_box_fill_ratio` 0.748 -- three quarters of its
    # own bounding box solid, the cylinder bores drilled and nothing else. A real
    # block runs near 0.3.
    #
    # The same shape was already recorded above at the curved-surface vocabulary: a
    # rotor blade published with `convex_hull_fill_ratio` 1.0000, a perfect convex
    # blob, "because nothing in its description implied a curved surface, so no
    # requirement asked for one". The ratio was measured and never compared. This
    # compares it.
    #
    # The bound is loose on purpose. It is not a claim about how hollow the part
    # should be -- that is the design's business and this module does not know it.
    # It is the point past which the word has been contradicted: a part filling more
    # than 60% of its own bounding box has not been hollowed in any sense the word
    # carries. The measured brick is refused at 0.748; the cylinder liner from the
    # same run passes at 0.093, which is exactly what a 98 mm OD, 92 mm ID, 150 mm
    # sleeve computes to.
    # A PART DESCRIBED AS HEX MUST HAVE THE FLATS.
    #
    # Measured 2026-08-06: a main cap bolt described "cylindrical shaft hex flanged
    # pin" was built at bounding_box_fill_ratio 0.785 -- exactly pi/4, a plain
    # cylinder inscribed in a square box. No head, no flats, no thread, no flange.
    # Vision confirmed `hex` from a render of a smooth rod, because a prose
    # classifier agrees with words a render is merely consistent with.
    #
    # Six is the geometric minimum for a hexagonal cross-section, so a smooth
    # cylinder cannot satisfy it however it is rendered or described.
    if _HEX_TERMS & _description_words(part.geometric_description):
        host_constraints.append(
            {
                "name": "planar face count",
                "measurement": "planar_face_count",
                "value": _HEX_MIN_PLANAR_FACES,
                "comparison": "at_least",
                "basis": "policy_default",
                "derivation": (
                    "HEX_MIN_PLANAR_FACES, because the description states "
                    + ", ".join(
                        sorted(_HEX_TERMS & _description_words(part.geometric_description))
                    )
                ),
            }
        )

    if _HOLLOW_TERMS & _description_words(part.geometric_description):
        host_constraints.append(
            {
                "name": "bounding box fill ratio",
                "measurement": "bounding_box_fill_ratio",
                "value": _HOLLOW_MAX_FILL_RATIO,
                "comparison": "at_most",
                "basis": "policy_default",
                "derivation": (
                    "HOLLOW_MAX_FILL_RATIO, because the description states "
                    + ", ".join(
                        sorted(_HOLLOW_TERMS & _description_words(part.geometric_description))
                    )
                ),
            }
        )

    return {
        "part_key": part.part_key,
        "part_name": part.part_name,
        "geometric_description": part.geometric_description,
        "role": part.role,
        "manufacturing_process": part.manufacturing_process,
        "manufacturing_process_basis": part.manufacturing_process_basis,
        "manufacturing_process_derivation": part.manufacturing_process_derivation,
        "host_constraints": host_constraints,
        # Keep material provenance structured; the generated brief is untrusted text.
        "material": part.material,
        "material_basis": part.material_basis,
        "material_derivation": part.material_derivation,
        "envelope_mm": list(part.envelope_mm()),
        # Feature identity stays structured all the way to the typed verifier. It
        # must not be reconstructed from the feature's human name downstream.
        "features": [
            {
                "name": feature.name,
                "measurement": feature.measurement,
                "value": feature.value,
                "comparison": feature.comparison,
                "basis": feature.basis,
                "derivation": feature.derivation,
            }
            for feature in part.features
        ],
        "fully_specified": part.is_fully_specified(),
        "assumed_axes": list(part.assumed_axes()),
        "dimensions": [
            {
                "axis": dimension.axis,
                "value_mm": dimension.value_mm,
                "basis": dimension.basis,
                "derivation": dimension.derivation,
            }
            for dimension in sorted(part.dimensions, key=lambda d: d.axis)
        ],
    }


__all__ = [
    "ALLOCATION_PROMPT",
    "AllocatedDimension",
    "AllocatedPart",
    "AllocationUnavailable",
    "DimensionalAllocation",
    "allocate_dimensions",
    "allocation_provenance",
    "build_allocation_prompt",
    "part_brief_with_envelope",
]

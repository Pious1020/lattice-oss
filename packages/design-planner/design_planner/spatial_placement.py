"""Place each part in the assembly frame.

Decomposition gives parts. ``dimensional_allocation`` gives each part a size.
Neither gives a POSITION, and without positions there is no assembly: both
``cad_runner.assemblability.verify_assemblability`` and
``cad_runner.assembly_export.run_assembly_export`` require a final pose per part,
which is why both modules have sat unreachable from production.

This produces those poses, with the same discipline as dimensional allocation:
every placement records how it was obtained, and an invented one cannot be
relabelled as a determined one.

## A placement is a PROPOSAL, never a verification

Nothing here proves the parts fit. A placement can be perfectly self-consistent
and still drive two solids through each other. Whether an arrangement is
assemblable is decided downstream by measuring the posed geometry --
swept-volume interference, capture constraints, an insertion order -- against the
actual solids.

That separation is the point. If placement also declared the assembly valid, the
system would be checking a proposal against itself, which is how a plausible
arrangement becomes an unearned pass.

## Pose convention

Right-handed, Z up, millimetres, matching the rest of the repository. A pose is a
translation of the part's own origin plus an optional rotation about an axis
through a stated point. Parts are assumed to be authored about their own centroid
or corner as their author chose; the placement therefore also records which
reference the translation applies to, because "at z=715" is ambiguous otherwise
and an ambiguous datum is how a 25 mm error enters silently.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, model_validator

PlacementBasis = Literal["stated", "derived", "assumed"]
DatumReference = Literal["part_centroid", "part_min_corner"]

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
_MAX_COORDINATE_MM = 100_000.0


class Rotation(BaseModel):
    """One rotation about an axis through a point, in degrees."""

    axis: list[float] = Field(min_length=3, max_length=3)
    angle_deg: float = Field(ge=-360.0, le=360.0)
    origin_mm: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0])

    @model_validator(mode="after")
    def _axis_is_a_direction(self):
        norm = math.sqrt(sum(component * component for component in self.axis))
        if norm < 1e-9:
            raise ValueError("rotation axis must have non-zero length")
        self.axis = [component / norm for component in self.axis]
        if len(self.origin_mm) != 3:
            raise ValueError("rotation origin must be three coordinates")
        for value in (*self.axis, *self.origin_mm):
            if not math.isfinite(value):
                raise ValueError("rotation components must be finite")
        return self

    def as_quaternion(self) -> tuple[float, float, float, float]:
        """Return ``(w, x, y, z)``, the order both consumers expect."""

        half = math.radians(self.angle_deg) / 2.0
        sin_half = math.sin(half)
        return (
            math.cos(half),
            self.axis[0] * sin_half,
            self.axis[1] * sin_half,
            self.axis[2] * sin_half,
        )


class PartPlacement(BaseModel):
    """Where one part sits in the assembly frame, and why."""

    part_key: str
    part_name: str = Field(min_length=1, max_length=200)
    translation_mm: list[float] = Field(min_length=3, max_length=3)
    # The point on the part that `translation_mm` positions. "At z = 715" means
    # nothing without this, and guessing it is how a half-thickness error enters
    # a datum chain unnoticed.
    datum: DatumReference = "part_min_corner"
    rotation: Rotation | None = None
    basis: PlacementBasis
    derivation: str = Field(min_length=1, max_length=400)

    @model_validator(mode="after")
    def _placement_is_evidenced(self):
        if not _IDENTIFIER.fullmatch(self.part_key):
            raise ValueError(
                f"part_key must be a lowercase-hyphen identifier; got {self.part_key!r}"
            )
        for value in self.translation_mm:
            if not math.isfinite(value) or abs(value) > _MAX_COORDINATE_MM:
                raise ValueError("translation components must be finite and bounded")
        text = self.derivation.strip()
        if self.basis == "derived" and not any(op in text for op in "+-*/="):
            raise ValueError(
                "a derived placement must show the arithmetic that produced it, "
                f"got {text!r}"
            )
        return self

    def source_origin_translation_mm(
        self,
        local_bbox_min_mm: Sequence[float],
        local_bbox_size_mm: Sequence[float],
    ) -> list[float]:
        """Translation that moves the part's SOURCE ORIGIN, resolving the datum.

        WHY THIS EXISTS
        `translation_mm` says where a named point on the part goes, and `datum` names
        which point. Every consumer of a pose moves the source origin instead, so a
        placement meaning "put the minimum corner at z = 715" was applied as "move the
        origin to z = 715". Those differ by wherever the corner sits in the part's own
        coordinates, which for a part modelled about its centre is half its height. The
        field's own docstring predicted exactly this: guessing the datum is how a
        half-thickness error enters a datum chain unnoticed.

        Resolved here, once, rather than at each consumer. Two consumers taking the same
        information in different shapes is already how the same part gets placed two
        different ways in one run, and datum arithmetic repeated per consumer would be a
        third way.

        FAILS CLOSED. A datum cannot be resolved without the part's own measured box, so
        a missing or malformed box raises rather than falling back to the source origin.
        Silently assuming `part_min_corner` is the defect this method exists to remove.
        """

        minimum = [float(value) for value in local_bbox_min_mm]
        size = [float(value) for value in local_bbox_size_mm]
        if len(minimum) != 3 or len(size) != 3:
            raise ValueError(
                "resolving a placement datum requires a three-axis measured bounding box"
            )
        if any(value < 0.0 for value in size):
            raise ValueError("a measured bounding box cannot have a negative extent")

        if self.datum == "part_min_corner":
            anchor = minimum
        elif self.datum == "part_centroid":
            anchor = [minimum[axis] + size[axis] / 2.0 for axis in range(3)]
        else:  # pragma: no cover - DatumReference is a closed set
            raise ValueError(f"unsupported placement datum {self.datum!r}")

        return [
            float(self.translation_mm[axis]) - anchor[axis] for axis in range(3)
        ]

    def to_export_pose(self) -> dict[str, list[float]]:
        """Pose in ``assembly_export``'s protocol: translation + unit quaternion."""

        if self.rotation is None:
            quaternion = [1.0, 0.0, 0.0, 0.0]
        else:
            quaternion = list(self.rotation.as_quaternion())
        # Renormalise: the consumer rejects a quaternion more than 1e-6 off unit,
        # and floating-point trig will not land exactly on it.
        norm = math.sqrt(sum(component * component for component in quaternion))
        quaternion = [component / norm for component in quaternion]
        return {
            "translation_mm": list(self.translation_mm),
            "rotation_quat": quaternion,
        }

    def to_assemblability_pose(self) -> dict[str, Any]:
        """Pose in ``assemblability``'s protocol: rotations list + translation.

        The two consumers take different shapes for the same information. Emitting
        both from one source keeps them from drifting apart, which is how the same
        part ends up placed two different ways in one run.
        """

        pose: dict[str, Any] = {"translation_mm": list(self.translation_mm)}
        if self.rotation is not None:
            pose["rotations"] = [
                {
                    "axis": list(self.rotation.axis),
                    "angle_deg": self.rotation.angle_deg,
                    "origin_mm": list(self.rotation.origin_mm),
                }
            ]
        return pose


class SpatialPlacement(BaseModel):
    """Placements for every part in one assembly."""

    placements: list[PartPlacement] = Field(min_length=1, max_length=512)
    # Parts that are already in place before assembly begins -- typically the
    # structural base everything else attaches to. `assemblability` requires at
    # least a starting point, and it cannot be inferred from geometry.
    initially_installed: list[str] = Field(default_factory=list, max_length=512)
    assembly_order: list[str] = Field(default_factory=list, max_length=512)
    # Entries of `assembly_order` that named nothing placed, kept so a reader is
    # never told the model produced a clean ordering when it did not.
    dropped_order_entries: list[str] = Field(default_factory=list, max_length=512)
    # Entries of `initially_installed` that named nothing placed. Same reason as
    # above: a starting set that quietly shrinks reads as one the model got right.
    dropped_initial_entries: list[str] = Field(default_factory=list, max_length=512)
    # Part keys that appeared more than once. The first pose is kept; the repeats are
    # recorded here so a reader is never told the model placed each part exactly once.
    dropped_duplicate_entries: list[str] = Field(default_factory=list, max_length=512)

    @model_validator(mode="after")
    def _references_resolve(self):
        # A DUPLICATED KEY MUST NOT DISCARD THE ASSEMBLY.
        #
        # Measured 2026-08-06 on V8 run 8: 195 pieces authored, 192 with verified
        # geometry, and the run measured nothing -- "spatial placement failed after 2
        # attempts ... placement must not position a part twice". That is the third time
        # one malformed element in a placement response has discarded a whole run, after
        # the ordering identifier and the truncated body id.
        #
        # DROPPING THE PART IS NOT THE ANSWER. `PlacementUnavailable` records why:
        # positioning some parts and leaving others at the origin stacks every unplaced
        # solid on the next, and interference measured on that reports collisions that
        # are artifacts of the missing placement rather than properties of the design.
        #
        # So the FIRST pose is kept, deterministically, and the repeat is recorded. If the
        # kept pose is the wrong one of the two, the interference measurement says so and
        # the feedback retry corrects it -- a loop measured removing 98.7% of overlaps in
        # one pass. A verdict that can be corrected beats no verdict at all.
        seen: set[str] = set()
        unique: list[PartPlacement] = []
        duplicates: list[str] = []
        for placement in self.placements:
            if placement.part_key in seen:
                duplicates.append(placement.part_key)
                continue
            seen.add(placement.part_key)
            unique.append(placement)
        if duplicates:
            self.dropped_duplicate_entries = duplicates
            self.placements = unique
        keys = [placement.part_key for placement in self.placements]
        known = set(keys)
        # THE FENCE HERE IS REAL, AND IT IS NARROWER THAN IT WAS BUILT.
        #
        # `build_assemblability_plan` raises when the starting set is empty, because a
        # starting point cannot be inferred from geometry. That justifies refusing a
        # placement whose starting set names NOTHING real -- it does not justify
        # refusing one that names two real parts and a note, which still has a
        # perfectly good starting point in it.
        #
        # Rejecting all of them to punish the third is the same failure the
        # `assembly_order` drop below was written for, and it has the same measured
        # cost: 94 verified parts discarded over one unusable string.
        unknown_initial = [key for key in self.initially_installed if key not in known]
        if unknown_initial:
            remaining = [key for key in self.initially_installed if key in known]
            if not remaining:
                raise ValueError(
                    "initially_installed names no placed part, so the assembly has no "
                    f"starting point: {sorted(unknown_initial)}"
                )
            self.dropped_initial_entries = list(unknown_initial)
            self.initially_installed = remaining
        # AN ADVISORY LIST MUST NOT DISCARD THE WORK IT ANNOTATES.
        #
        # `assembly_order` is a HINT about sequence. `initially_installed`, checked
        # just above, is not: `build_assemblability_plan` raises when it is empty
        # because a starting point cannot be inferred from geometry. So a bad entry
        # there still refuses, and a bad entry here does not.
        #
        # Measured 2026-08-06: a V8 authored 94 parts, every one with verified
        # geometry, and the assembly produced nothing because the placement model
        # wrote a note into an identifier -- "Override Intake Valves order if needed"
        # glued onto a node id. All 94 placements were fine. Two attempts, both
        # rejected whole, `assembly_verification: not_attempted`, two hours of
        # authoring discarded by one unusable string in a hint.
        #
        # The drop is recorded rather than silent, because an order that quietly
        # shrinks reads as an order the model got right.
        unknown_order = [key for key in self.assembly_order if key not in known]
        if unknown_order:
            self.dropped_order_entries = list(unknown_order)
            self.assembly_order = [
                key for key in self.assembly_order if key in known
            ]
        if len(self.assembly_order) != len(set(self.assembly_order)):
            raise ValueError("assembly_order must not repeat a part")
        return self

    def worst_basis(self) -> PlacementBasis:
        """The weakest basis among these placements.

        An assembly is only as placed as its weakest placement. One assumed placement
        makes the whole assembly assumed, however many of the others were derived --
        reporting the best basis, or an average, would let a single invented number hide
        inside a total.

        The ladder is a claim about EVIDENCE, not about quality. `derived` was computed
        from a datum chain and can be re-checked; `stated` is a number the request gave;
        `assumed` is a number the host invented.

        `make_assembly.py` has asked for this behind a `hasattr` guard since it began
        recording `placement_basis`, and the guard has always failed, so every retained
        assembly carries `placement_basis: null` -- measured 2026-08-05, null on 10 of 10
        in `bench-fleet-20260803`. The per-placement `basis` was mandatory the whole time;
        only the fold was missing.

        NOT UNIFIED WITH `stack_up._BASIS_STRENGTH`, deliberately, and this is the note
        for whoever wires that module. It ranks `measured` above `derived` above `stated`
        and has no `assumed`; this ranks `derived` above `stated` above `assumed` and has
        no `measured`. They are different vocabularies today, not one fact written twice.
        The moment a stack-up contribution is derived from a placement they become one
        ladder, and it must be defined once at that point rather than reconciled.
        """

        strength: dict[PlacementBasis, int] = {
            "derived": 3,
            "stated": 2,
            "assumed": 1,
        }
        return min(
            (placement.basis for placement in self.placements),
            key=lambda basis: strength[basis],
        )

    def by_key(self) -> dict[str, PartPlacement]:
        return {placement.part_key: placement for placement in self.placements}

    def export_poses(self) -> dict[str, dict[str, list[float]]]:
        return {p.part_key: p.to_export_pose() for p in self.placements}

    def assemblability_poses(self) -> dict[str, dict[str, Any]]:
        return {p.part_key: p.to_assemblability_pose() for p in self.placements}

    def assumed_placements(self) -> tuple[str, ...]:
        return tuple(p.part_key for p in self.placements if p.basis == "assumed")


PLACEMENT_PROMPT = """You are positioning the parts of one design in a shared frame.

Coordinates are millimetres, right-handed, Z up. For each part give the
translation that puts it where it belongs, and say which point on the part the
translation positions:

  "part_min_corner"  the translation places the part's minimum-XYZ corner
  "part_centroid"    the translation places the part's centre

Choose whichever makes the arithmetic clearest, but be explicit: "at z = 715"
is ambiguous without it, and an ambiguous datum is how a half-thickness error
enters unnoticed.

For EVERY placement state how you obtained it:

  "stated"  — the brief gives this position directly.
  "derived" — you computed it. The derivation MUST show the arithmetic,
              e.g. "leg height 715, so the top sits at z = 715".
  "assumed" — the brief does not determine it and you chose a reasonable
              arrangement. Say why.

Also give:
  initially_installed — the part(s) already in place before assembly starts,
                        usually the structural base everything attaches to.
  assembly_order      — the order the remaining parts are installed in.

Rules:
- Parts must not overlap. Butt them against each other; do not interpenetrate.
- Use each part's OWN dimensions, given below, to compute where it goes.
- Rotate only when a part's authored orientation differs from its installed one.
- Every part listed must appear exactly once.

REQUEST:
{request}

PARTS (key — name — its own size x/y/z in mm):
{parts}

INTERFACES (these parts touch):
{interfaces}
"""


# THE PLACEMENT CALL HAS TO HOLD A POSE FOR EVERY PART, SO IT STATES ITS BUDGET.
#
# `place_parts` sends every part in one schema-constrained call and rejects any
# answer that does not cover all of them. Stating no budget inherits the 32,768
# default from `complete_structured`, and that default is what truncated a
# 185-piece allocation: "output_tokens=32753".
#
# Allocation was fixed by splitting the work per definition. Placement cannot be
# split that way -- where a part goes is a statement about where the others are,
# so half an assembly cannot be posed in isolation. The budget fits the whole
# assembly instead.
#
# 170 tokens per part, and the ratio behind it is MEASURED rather than assumed.
#
# One PartPlacement serialises to 298 bytes with a short derivation. The first
# version of this constant divided that by 3.4 bytes per token, which is a fair
# figure for prose and wrong for dense JSON -- structural characters tokenize far
# worse than words.
#
# A real truncation reports both numbers and settles it: "the completion stopped on
# its token limit after 43301 characters of partial output (output_tokens=21898)",
# which is 1.977 bytes per token. So a record costs about 151 tokens, not 88, and
# every estimate built on 3.4 was 1.7x too small.
#
# That error had a cost. A 163-piece V8 was given 4096 + 163*110 = 22,026 tokens and
# died at output_tokens=21898 -- it ran out at exactly the number this constant
# handed it, after authoring all 163 parts, and the assembly verdict was lost.
#
# 170 keeps headroom above 151, because a `derived` placement must show its
# arithmetic and real derivations run longer than the sampled one.
_PLACEMENT_TOKENS_PER_PART = 170

# Flat cost that does not scale with the part count: the assembly order, the
# initially-installed list, and thinking. `complete_structured` documents that
# "thinking tokens are charged against the same budget".
#
# THIS WAS 4,096, SIZED FROM THE SMALLEST THINKING SPEND EVER SEEN. The measurement
# behind it -- 1,145 thinking tokens before any answer -- was taken on a small call, and
# a flat term has to be sized from the largest spend rather than the smallest.
#
# The 311-piece V8 of 2026-08-06 is what says so. It asked for 4096 + 311*170 = 56,966
# and truncated "after 65994 characters of partial output (output_tokens=25551)". Two
# figures come straight out of that line: 65,994 characters against 25,551 tokens is 2.58
# bytes per token, and 25,551 tokens across 311 parts is 82 tokens a record -- half the
# slope this file allows. The answer was never what ran out. 56,966 - 25,551 = 31,415
# tokens went somewhere else, and thinking is the only other charge against this budget.
#
# That last step is INFERRED. `_result` sums the thinking count into the figure it
# reports, so a provider that omits it from a truncated response reports the answer
# alone, and the message did not print the budget it had asked for. It does now, so the
# next truncation separates this from a budget that never arrived.
#
# 290 parts were built and measured in that run and no assembly verdict came out of it.
_PLACEMENT_BUDGET_BASE_TOKENS = 32_768

# The provider refuses a budget above its own output ceiling, so an assembly too
# large to pose has to reach a stated refusal rather than fail at the transport.
PLACEMENT_MAX_OUTPUT_TOKENS = 65_536


# THE BUDGET ONLY EVER GROWS.
#
# `complete_structured` gives 32,768 to a caller that states none, and stating a
# budget replaced that rather than raising it. Measured 2026-08-06: a 9-piece
# enclosure asked for 4096 + 9*110 = 5,086 and the call died -- "Gemini output was
# truncated ... (output_tokens=5067)" -- where the same stage had placed 9 parts
# without trouble on the inherited default.
#
# Scaling with the part count is right for 341 pieces and wrong for 9, because the
# cost that does NOT scale dominates a small answer: thinking is charged against the
# same budget, and a high-thinking call was measured at 1,145 tokens before emitting
# anything. This fix exists to raise a ceiling, so it must never lower one.
_PLACEMENT_MIN_OUTPUT_TOKENS = 32_768


def placement_token_budget(part_count: int) -> int:
    """Output tokens needed to pose *part_count* parts in one answer."""

    wanted = _PLACEMENT_BUDGET_BASE_TOKENS + part_count * _PLACEMENT_TOKENS_PER_PART
    return min(
        max(wanted, _PLACEMENT_MIN_OUTPUT_TOKENS), PLACEMENT_MAX_OUTPUT_TOKENS
    )


_MAX_MATING_FEATURES_PER_PART = 16


def _mating_feature_suffix(features: Any) -> str:
    """The measured axes a part mates on, appended to its line.

    A BOUNDING BOX CANNOT SAY WHICH WAY A PART FACES, and until this the placer got
    nothing else. Measured 2026-08-06 on V8 run 7: after the feedback retry removed
    98.7% of overlaps, every one of the four survivors was a wrist pin driven through
    a connecting rod. The retained geometry of the two parts says why --

        connecting rod   bore axis [0,1,0]  centre [0,0,140]  dia 25.0
        wrist pin        cylinder axis [0,0,1]

    -- the bore runs along Y and the pin along Z, so a pose that does not rotate the
    pin crosses the rod at ninety degrees. Interference feedback cannot correct that:
    the fix is "align these two axes", which is a constraint rather than a nudge, and
    the retry loop converged with all four still overlapping.

    The axes were already measured and retained the whole time. This is the same shape
    as the hollow defect -- the host knew the fact and never gave it to the channel
    that needed it.

    EVERY FIELD IS OPTIONAL AND A BAD ONE IS SKIPPED. Placement failing costs the whole
    assembly: one unusable identifier discarded 94 verified parts tonight, and a
    KeyError on `size` cost an eight-minute run. An enrichment must never be able to
    refuse the placement it exists to help.
    """

    if not isinstance(features, (list, tuple)):
        return ""
    rendered: list[str] = []
    for feature in features[:_MAX_MATING_FEATURES_PER_PART]:
        if not isinstance(feature, Mapping):
            continue
        axis = feature.get("axis")
        if not isinstance(axis, (list, tuple)) or len(axis) != 3:
            continue
        try:
            direction = [float(value) for value in axis]
            diameter = float(feature.get("diameter_mm") or 0.0)
        except (TypeError, ValueError):
            continue
        if not all(math.isfinite(value) for value in (*direction, diameter)):
            continue
        kind = str(feature.get("kind") or "feature").strip() or "feature"
        text = (
            f"{kind} ⌀{diameter:g} on axis "
            f"[{direction[0]:g}, {direction[1]:g}, {direction[2]:g}]"
        )
        centre = feature.get("center_mm")
        if isinstance(centre, (list, tuple)) and len(centre) == 3:
            try:
                point = [float(value) for value in centre]
            except (TypeError, ValueError):
                point = None
            if point and all(math.isfinite(value) for value in point):
                text += f" at [{point[0]:g}, {point[1]:g}, {point[2]:g}]"
        rendered.append(text)
    if not rendered:
        return ""
    return "; mates on " + ", ".join(rendered)


def _part_line(part: Mapping[str, Any]) -> str:
    size = part["size"]
    return (
        f"  {part['key']} — {part['name']} — "
        f"{size[0]:g} x {size[1]:g} x {size[2]:g} mm"
    )


# Measured 2026-08-06 off the 311-piece truncation, both figures from one line:
# "after 65994 characters of partial output (output_tokens=25551)".
#   65,994 bytes / 25,551 tokens = 2.58 bytes per token
#   25,551 tokens / 311 parts    = 82 tokens per placement record
_MEASURED_TOKENS_PER_RECORD = 82

# What thinking took out of that same budget: 56,966 asked, 25,551 answered. At MEDIUM.
_MEASURED_THINKING_TOKENS = 31_415

# Every tier moved to HIGH thinking on 2026-08-06 and nothing has measured what high costs
# on a layout this size. This allows half again the medium figure. It is a margin, stated
# as one, and the truncation message now prints the real split -- so the first high-thinking
# truncation replaces this multiplier with a measurement.
_HIGH_THINKING_MARGIN = 1.5


def placement_batch_size() -> int:
    """How many parts one placement answer can carry, with room left for thinking.

    The provider ceiling is 65,536 output tokens and thinking is charged against it, so
    this is not a budget that can be raised -- it is the arithmetic of what fits.
    """

    reserved = int(_MEASURED_THINKING_TOKENS * _HIGH_THINKING_MARGIN)
    for_the_answer = PLACEMENT_MAX_OUTPUT_TOKENS - reserved
    return max(1, for_the_answer // _MEASURED_TOKENS_PER_RECORD)


def build_placement_prompt(
    request: str,
    parts: Sequence[Mapping[str, Any]],
    interfaces: Sequence[Mapping[str, str]],
    fixed: Sequence[tuple[Mapping[str, Any], "PartPlacement"]] = (),
) -> str:
    """Ask for poses for *parts*, against *fixed* parts already placed.

    `fixed` is what makes a batched placement legitimate rather than "half an assembly
    posed in isolation": a later batch is posed against an assembly that is partly built,
    with those poses stated and not up for revision. Empty for a single-call placement,
    which is unchanged.
    """

    part_lines = "\n".join(_part_line(p) for p in parts) or "  (none)"
    if fixed:
        already = "\n".join(
            f"{_part_line(part)} — ALREADY AT "
            f"[{placement.translation_mm[0]:g}, {placement.translation_mm[1]:g}, "
            f"{placement.translation_mm[2]:g}]"
            for part, placement in fixed
        )
        part_lines = (
            f"{part_lines}\n\nALREADY PLACED — these poses are FIXED. Do not repeat them "
            f"in your answer and do not move them. Place the parts above around them.\n"
            f"{already}"
        )
    interface_lines = (
        "\n".join(
            f"  {i.get('name', '?')}: {i.get('a', '?')} <-> {i.get('b', '?')}"
            f" ({i.get('relationship', 'unspecified')})"
            for i in interfaces
        )
        or "  (none)"
    )
    return PLACEMENT_PROMPT.format(
        request=request.strip(), parts=part_lines, interfaces=interface_lines
    )


class PlacementUnavailable(RuntimeError):
    """No placement could be produced. Never partially applied.

    Positioning some parts and leaving others at the origin would stack every
    unplaced solid on top of the next, and an interference check on that reports a
    collision that is an artifact of the missing placement rather than a property
    of the design.
    """


def place_parts(
    model: Any,
    request: str,
    parts: Sequence[Mapping[str, Any]],
    interfaces: Sequence[Mapping[str, str]] = (),
    *,
    max_attempts: int = 2,
    feedback: str = "",
) -> SpatialPlacement:
    """Ask *model* to place every part, and validate what comes back.

    `feedback` carries MEASURED evidence from a previous placement of these same parts --
    which pairs were found to share solid volume, and how much. Without it a re-place is the
    identical question that produced the overlap, so it produces the overlap again.

    Measured 2026-08-05: a bolted flange joint placed 8 parts and 14 of 28 pairs shared solid
    volume, 11 of them pairs never planned to touch, while only one axis in the assembly was
    assumed. The poses were wrong and nothing told the placer.
    """

    if not parts:
        raise PlacementUnavailable("no parts to place")
    complete_structured: Any = getattr(model, "complete_structured", None)
    if getattr(model, "structured_output_version", None) != 1 or not callable(
        complete_structured
    ):
        raise PlacementUnavailable(
            "spatial placement requires a model with schema-constrained output; "
            "a free-text model cannot be held to the basis vocabulary"
        )

    schema = SpatialPlacement.model_json_schema()
    prompt = build_placement_prompt(request, parts, interfaces)
    if feedback.strip():
        prompt = f"{prompt}\n\n{feedback.strip()}"
    expected = {part["key"] for part in parts}
    budget = placement_token_budget(len(parts))
    last_error = ""
    for _attempt in range(max_attempts):
        try:
            result = complete_structured(prompt, schema, budget)
            text = result[0] if isinstance(result, tuple) else result
            placement = SpatialPlacement.model_validate_json(text)
        except (ValidationError, ValueError, TypeError) as exc:
            last_error = str(exc)[:400]
            prompt = f"{prompt}\n\nREJECTED — fix exactly this: {last_error}"
            continue
        produced = {p.part_key for p in placement.placements}
        missing = expected - produced
        extra = produced - expected
        if missing or extra:
            last_error = (
                f"placement must cover every part exactly once; "
                f"missing={sorted(missing)} unexpected={sorted(extra)}"
            )
            prompt = f"{prompt}\n\nREJECTED — fix exactly this: {last_error}"
            continue
        return placement
    if _looks_truncated(last_error) and len(parts) > placement_batch_size():
        # THE ANSWER DID NOT FIT, WHICH IS NOT THE SAME AS THE ASSEMBLY BEING UNPLACEABLE.
        # Twice now a run has built and measured every part and produced no verdict here.
        return _place_in_batches(
            model, request, parts, interfaces, max_attempts=max_attempts, feedback=feedback
        )
    raise PlacementUnavailable(
        f"spatial placement failed after {max_attempts} attempts: {last_error}"
    )


def _looks_truncated(error: str) -> bool:
    """Whether a failure was the answer running out of room, rather than being wrong.

    Matched on the message because the truncation is raised inside the provider client and
    reaches this module through the caller's own exception translation, so the type is not
    reliably in scope here.
    """

    return "truncated" in error.lower() or "token limit" in error.lower()


def _place_in_batches(
    model: Any,
    request: str,
    parts: Sequence[Mapping[str, Any]],
    interfaces: Sequence[Mapping[str, str]],
    *,
    max_attempts: int,
    feedback: str,
) -> SpatialPlacement:
    """Pose a large assembly in successive batches, each against the poses already fixed.

    `spatial_placement` says a placement cannot be split per definition, because "where a
    part goes is a statement about where the others are, so half an assembly cannot be
    posed in isolation". That objection is answered rather than ignored: every batch after
    the first is given the previous poses as fixed, so nothing is posed in isolation.

    A batch that truncates ON ITS OWN raises. Never turn a real failure into a partial
    assembly: poses for some parts with the rest left at the origin stacks every unplaced
    part into one heap and reports it as an arrangement.
    """

    schema = SpatialPlacement.model_json_schema()
    complete_structured = model.complete_structured
    size = placement_batch_size()
    fixed: list[tuple[Mapping[str, Any], PartPlacement]] = []
    order: list[str] = []
    installed: list[str] = []
    for start in range(0, len(parts), size):
        batch = list(parts[start : start + size])
        expected = {part["key"] for part in batch}
        prompt = build_placement_prompt(request, batch, interfaces, fixed)
        if feedback.strip():
            prompt = f"{prompt}\n\n{feedback.strip()}"
        budget = placement_token_budget(len(batch))
        last_error = ""
        placement = None
        for _attempt in range(max_attempts):
            try:
                result = complete_structured(prompt, schema, budget)
                text = result[0] if isinstance(result, tuple) else result
                candidate = SpatialPlacement.model_validate_json(text)
            except (ValidationError, ValueError, TypeError) as exc:
                last_error = str(exc)[:400]
                if _looks_truncated(last_error):
                    raise PlacementUnavailable(
                        f"spatial placement truncated on a batch of {len(batch)} parts, "
                        f"which is already the largest an answer can carry: {last_error}"
                    ) from exc
                prompt = f"{prompt}\n\nREJECTED — fix exactly this: {last_error}"
                continue
            produced = {p.part_key for p in candidate.placements}
            if produced != expected:
                last_error = (
                    f"placement must cover every part in this batch exactly once; "
                    f"missing={sorted(expected - produced)} "
                    f"unexpected={sorted(produced - expected)}"
                )
                prompt = f"{prompt}\n\nREJECTED — fix exactly this: {last_error}"
                continue
            placement = candidate
            break
        if placement is None:
            raise PlacementUnavailable(
                f"spatial placement failed on the batch starting at part {start}: "
                f"{last_error}"
            )
        by_key = {part["key"]: part for part in batch}
        for posed in placement.placements:
            fixed.append((by_key[posed.part_key], posed))
        order.extend(placement.assembly_order)
        installed.extend(placement.initially_installed)
    return SpatialPlacement(
        placements=[posed for _part, posed in fixed],
        assembly_order=order,
        initially_installed=installed,
    )


def axis_aligned_overlap_mm3(
    a_origin: Sequence[float],
    a_size: Sequence[float],
    b_origin: Sequence[float],
    b_size: Sequence[float],
) -> float:
    """Overlap volume of two axis-aligned boxes, in mm^3.

    A cheap pre-check on the PROPOSAL, before any geometry is loaded. It is not a
    substitute for the real interference test: it ignores rotation and treats every
    part as its bounding box, so it can only ever say "these boxes definitely
    overlap", never "these parts definitely do not collide". Used to reject an
    obviously broken arrangement without paying for a BREP sweep.
    """

    volume = 1.0
    for axis in range(3):
        a_lo = float(a_origin[axis])
        a_hi = a_lo + float(a_size[axis])
        b_lo = float(b_origin[axis])
        b_hi = b_lo + float(b_size[axis])
        span = min(a_hi, b_hi) - max(a_lo, b_lo)
        if span <= 0.0:
            return 0.0
        volume *= span
    return volume


__all__ = [
    "PLACEMENT_PROMPT",
    "DatumReference",
    "PartPlacement",
    "PlacementBasis",
    "PlacementUnavailable",
    "Rotation",
    "SpatialPlacement",
    "axis_aligned_overlap_mm3",
    "build_placement_prompt",
    "place_parts",
]

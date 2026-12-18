#!/usr/bin/env python
"""Decompose a request into parts, then author every part.

``make_part.py`` builds exactly one part. This builds an object with N of them:
it plans the decomposition with the universal planner, derives a per-part brief
from each ``part`` node, and runs the same single-part executor per node.

WHAT THIS DOES AND DOES NOT CLAIM
Each part is authored and verified exactly as `make_part.py` verifies one --
contained build, BREP metrology, canonical-view vision inspection. That is a
verified SET OF PARTS.

It is NOT a verified assembly, but the reason is narrower than it used to be.
Parts ARE placed in a common frame and every resolvable pair IS measured for
shared volume -- that is what `verify_assembly` does, and its verdict is
`verified_correct`, `verified_wrong` or `not_attempted` with the measured pair
count attached.

FIT remains bounded: planned zero-distance contact is measured, and a stated
interference fit is distinguished from accidental overlap, but positive overlap is
refused until measured feature limits prove the fit. Assemblability now consumes the
same produced STEP bodies and resolved poses through `cad_runner.assemblability`.
It publishes an insertion order only when a continuously certified path exists;
missing starting state, unsupported paths, and unresolved contact all refuse.

A multi-part result succeeds only when exact common-volume measurement and insertion
verification both return `verified_correct`. Reporting more from either check alone
would be the exact false green this project exists to prevent.

Per-part cost is bounded and reported. A failed part does not stop the run --
partial results are more useful than none -- but the summary states precisely
which parts failed and why.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import math
import re
import shutil
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from cad_runner.assemblability import verify_assemblability_step_files
from cad_runner.runner import run_interference
from design_planner.assembly_plan import build_assemblability_plan
from design_planner.dimensional_allocation import (
    AllocatedPart,
    AllocationUnavailable,
    allocate_dimensions,
    allocation_provenance,
    part_brief_with_envelope,
)
from design_planner.mate_derivation import DIAMETER_TOLERANCE_MM
from design_planner.spatial_placement import axis_aligned_overlap_mm3, place_parts
from design_planner.universal_planner import UniversalPlanner, _RouterModel
from engineering_workspaces.artifacts import ContentAddressedArtifactStore
from engineering_workspaces.publication import PublicationStatus
from model_router.router import Ledger, Router

from agent_orchestrator.generated_cad import (
    GeneratedCadExecutionError,
    GeneratedCadRequest,
    is_generated_cad_opt_in,
)

from make_part import MAX_ATTEMPTS, _slug, build_executor

# A part authored with vision on measures ~170-220s. Ten parts serially is over
# half an hour, so parts are authored concurrently. The cap is deliberately small:
# each part runs a contained CAD build and the executor takes a workspace lock,
# and the repository has repeatedly measured contention being misread as flake.
DEFAULT_CONCURRENCY = 6



# A BOUND THAT ANNOUNCES ITSELF.
#
# `interfering_pairs` is capped so a large assembly cannot write an unbounded artifact field.
# The cap was silent, and the four-stroke run collided on 33 pairs: the artifact showed 32
# entries beside a reason string saying "33 of 78". A reader cannot tell from that whether a
# pair was lost, the count is wrong, or the list was bounded on purpose -- and HANDOFF.md
# recorded it as an instance of the two-copies-of-one-fact bug class, which it is not. The
# reason string was right the whole time.
#
# Returns the shown list, the TRUE total, and whether anything was dropped.
_MAX_REPORTED_INTERFERING_PAIRS = 32


def _bounded_interfering_pairs(
    colliding: Sequence[Mapping[str, Any]],
) -> tuple[list[Mapping[str, Any]], int, bool]:
    total = len(colliding)
    shown = list(colliding[:_MAX_REPORTED_INTERFERING_PAIRS])
    return shown, total, total > len(shown)


def _retained_cad_result(work: Path) -> dict[str, Any]:
    """The newest retained cad result under *work*, or an empty mapping.

    A refused part leaves its measurements on disk even though no manifest is published.
    Empty means "nothing readable was found", never "the part measured nothing".
    """

    newest: Path | None = None
    for path in work.rglob("cad-result.json"):
        if not path.is_file():
            continue
        if newest is None or path.stat().st_mtime > newest.stat().st_mtime:
            newest = path
    if newest is None:
        return {}
    try:
        loaded = json.loads(newest.read_bytes())
    except Exception:  # noqa: BLE001 - an unreadable result is not a crash on this path
        return {}
    return loaded if isinstance(loaded, dict) else {}


_MAX_REFUSED_MATING_FEATURES = 8


def measured_mating_features(result: Any) -> list[dict[str, Any]]:
    """Pull the measured bore axes out of a RETAINED cad result.

    Read on the refusal path, for the same reason `_measured_bbox` above is: a part refused
    publication has still had its geometry measured, and dropping that measurement leaves
    the record unable to use what the kernel already found.

    THE ENVELOPE WAS RESCUED FROM THAT PATH AND THE AXES WERE NOT. Measured 2026-08-06 on
    the unseen Geneva indexer:

        poses_derived_from_mates: None
        part_ir.json on disk:     2 of 14 measured parts
        assembly_verification:    verified_wrong, 9 of 16 pairs share solid volume

    `mating_features` is lifted from the part_ir MANIFEST, and a manifest is written only
    when a part publishes its artifact batch. A refused part gets `refused-<slug>/` holding
    a STEP and an STL and nothing else, so eight of the ten built parts had their bore axes
    measured and none of them travelled. Every pose in that assembly was guessed.

    The data was on disk throughout: the retained `cad-result.json` carries
    `facts.measured_geometry.facts.holes`, and the bronze sleeve bearing records its single
    15 mm journal bore there.

    NO KERNEL INDEX CROSSES. `face_index` and `edge_ids` are meaningful only inside the
    session that produced them, and this mirrors the containment projection that already
    drops them. Bounded, because a 64-bolt flange must not put 64 records into an outcome.
    Never raises: this runs where a part has already been refused once.
    """

    if not isinstance(result, Mapping):
        return []
    facts = result.get("facts")
    if not isinstance(facts, Mapping):
        return []
    measured = facts.get("measured_geometry")
    if not isinstance(measured, Mapping):
        return []
    inner = measured.get("facts")
    if not isinstance(inner, Mapping):
        return []
    # BORES AND OUTSIDE DIAMETERS BOTH. Every mate a mechanism needs is one against the
    # other -- shaft into bearing, pin into slot, hub onto shaft -- and reading only bores
    # left the Geneva's shafts with no mating feature, so every pose was guessed.
    sources: list[Any] = []
    # `holes` IS THE NARROW LIST AND IT IS NOT THE ONE THAT MATTERS. It carries
    # complete-profile holes only, so an interrupted bore -- a keyed hub, a slot, a
    # cross-port -- is excluded from it and appears in `cylindrical_surfaces` instead.
    #
    # Measured 2026-08-06 on the Geneva star wheel, which the whole mechanism turns on:
    #
    #     hole_count 0, holes []
    #     cylindrical_surfaces [44.0 x4, 8.2 x4, 15.0]
    #     external_cylindrical_surfaces [120.0 x8]
    #
    # 15.0 is its keyed hub bore, taking the 15 mm shaft. 8.2 is the four slot ends,
    # taking the 8 mm engagement pin. 44.0 is the four concave locking flanks. Reading
    # only `holes` left that part offering nothing but its 120 mm outside diameter, so
    # three of the five declared joints could not derive and the assembly was guessed.
    for key in ("holes", "cylindrical_surfaces", "external_cylindrical_surfaces"):
        value = inner.get(key)
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            sources.extend(value)
    if not sources:
        return []
    kept: list[dict[str, Any]] = []
    for entry in sources:
        if not isinstance(entry, Mapping):
            continue
        axis = entry.get("axis")
        centre = entry.get("center_mm")
        if not isinstance(axis, Sequence) or len(axis) != 3:
            continue
        try:
            diameter = float(entry.get("diameter_mm"))
            direction = [float(value) for value in axis]
            origin = (
                [float(value) for value in centre]
                if isinstance(centre, Sequence) and len(centre) == 3
                else [0.0, 0.0, 0.0]
            )
        except (TypeError, ValueError):
            continue
        if not all(math.isfinite(value) for value in (*direction, *origin, diameter)):
            continue
        kept.append(
            {
                "kind": str(entry.get("kind") or "bore"),
                "axis": direction,
                "center_mm": origin,
                "diameter_mm": diameter,
            }
        )
        if len(kept) == _MAX_REFUSED_MATING_FEATURES:
            break
    return kept


def _measured_bbox(report: Any) -> tuple[float, float, float] | None:
    """Pull the measured envelope out of a verification report.

    Read on the refusal path too. A part refused publication may still have had its
    envelope measured, and dropping that number would leave the record unable to
    show the geometry was right -- which is the whole reason the two are tracked
    separately.
    """

    if not isinstance(report, Mapping):
        return None
    for check in report.get("measured_checks") or ():
        if not isinstance(check, Mapping):
            continue
        if str(check.get("check_id")) != "overall_envelope":
            continue
        # Read `actual`, never `expected`. Both carry a `size_mm` in this same check:
        # `expected` is the envelope that was ASKED FOR and `actual` is the one the
        # kernel MEASURED. Taking the wrong one would report a part as exactly the size
        # it was supposed to be no matter what geometry came out.
        #
        # This used to search the check's own top level for `measured_extent_mm`,
        # `bbox_size_mm`, `measured_mm` and `bbox_mm`, and so returned None every time.
        # Measured 2026-08-02 across 614 real `overall_envelope` checks in the retained
        # bench output: not one carries any of those four names, and no non-test caller
        # constructs a check that way. (The identically-named helper in virtual_cad's
        # scene.py does read those keys -- but off a measured-facts dict, which is a
        # different structure entirely.) 419 of the 614 carry `actual.size_mm`; the rest
        # measured nothing, and None is the right answer for those.
        actual = check.get("actual")
        value = actual.get("size_mm") if isinstance(actual, Mapping) else None
        if isinstance(value, (list, tuple)) and len(value) == 3:
            try:
                return (float(value[0]), float(value[1]), float(value[2]))
            except (TypeError, ValueError):
                return None
    return None


def _measured_bbox_min(report: Any) -> tuple[float, float, float] | None:
    """Pull the measured minimum corner out of a verification report.

    Read on the refusal path for the same reason as `_measured_bbox`: a part refused
    publication may still have had its envelope measured, and resolving a placement
    datum needs the corner as well as the size. Without it the part is skipped when
    poses are built, and cannot take part in an interference measurement it is
    perfectly able to support.
    """

    if not isinstance(report, Mapping):
        return None
    for check in report.get("measured_checks") or ():
        if not isinstance(check, Mapping):
            continue
        if str(check.get("check_id")) != "overall_envelope":
            continue
        actual = check.get("actual")
        bounds = actual.get("bounds_mm") if isinstance(actual, Mapping) else None
        minimum = bounds.get("min") if isinstance(bounds, Mapping) else None
        if isinstance(minimum, (list, tuple)) and len(minimum) == 3:
            try:
                return (float(minimum[0]), float(minimum[1]), float(minimum[2]))
            except (TypeError, ValueError):
                return None
    return None


def _artifact_path_from(result: object, work: Path, kind: str) -> str | None:
    """Locate a produced artifact by its declared kind, via the content store."""

    if not isinstance(result, Mapping):
        return None
    wanted = {
        str(item.get("sha256"))
        for item in result.get("artifacts", ())
        if isinstance(item, Mapping) and item.get("kind") == kind
    }
    if not wanted:
        return None
    for path in sorted((work / "artifacts").rglob("*")):
        if path.is_file() and any(sha and sha in path.name for sha in wanted):
            return str(path)
    return None


def _part_ir_from(result: object, work: Path) -> Mapping[str, object]:
    """Read the part_ir the executor published, or an empty mapping.

    Empty means "nothing was read", never "nothing was produced" -- the caller
    decides what an absent manifest implies, and it must not imply success.
    """

    path = _artifact_path_from(result, work, "part_ir")
    if path is None:
        return {}
    try:
        loaded = json.loads(Path(path).read_bytes())
    except Exception:  # noqa: BLE001 - an unreadable manifest is not a crash
        return {}
    return loaded if isinstance(loaded, Mapping) else {}

def _write_refused_artifacts(work: Path, dest_root: Path, slug: str) -> str | None:
    """Copy a refused candidate's geometry out under a `refused-` name.

    The executor raises on refusal, so the normal copy never runs and the geometry is
    left hash-named in the content store, effectively unfindable. But a refusal is the
    case a person most wants to inspect: it is the part where something went wrong.

    Prefixed so it cannot be confused with published output. Returns the path written,
    or None -- a missing copy must never look like a published artifact.
    """

    # The work-root content store is populated on PUBLICATION, so it is empty for
    # exactly the parts this function exists to rescue. A refused candidate's geometry
    # lives under `gen/production-evidence/` and `gen/runs/`. Measured 2026-07-31: the
    # first version looked only in the store and retained nothing at all.
    #
    # `is_file()` is load-bearing, not defensive: `gen/` contains a scratch path named
    # `freeze.step` that is a DIRECTORY, and globbing for the extension picks it up.
    steps = sorted(
        (path for path in work.rglob("*.step") if path.is_file()),
        key=lambda path: path.stat().st_mtime,
    )
    if not steps:
        return None
    dest = dest_root / f"refused-{slug}"
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / f"{slug}.step"
    shutil.copy2(steps[-1], target)
    stls = sorted(
        (path for path in work.rglob("*.stl") if path.is_file()),
        key=lambda path: path.stat().st_mtime,
    )
    if stls:
        shutil.copy2(stls[-1], dest / f"{slug}.stl")
    return str(target)

def _write_named_artifacts(
    result: object, work: Path, dest_root: Path, slug: str
) -> dict[str, str]:
    """Copy a part's artifacts out of the content store under readable names.

    `make_part.py` has always done this; the assembly CLI did not, so a finished run
    left every artifact hash-named inside `.work-*/artifacts/` and a person who wanted
    to LOOK at the engine had to go find them by hand. A pipeline whose output cannot
    be opened has not really produced anything.

    Only the content-addressed store is read. `gen/` contains scratch directories that
    share these extensions -- including one literally named `freeze.step` that is a
    DIRECTORY -- and globbing the whole tree picks them up.
    """

    if not isinstance(result, Mapping):
        return {}
    wanted = {
        str(item.get("sha256")): str(item.get("kind"))
        for item in result.get("artifacts", ())
        if isinstance(item, Mapping) and item.get("kind") in {"step", "stl", "script", "part_ir"}
    }
    if not wanted:
        return {}
    suffix = {"step": ".step", "stl": ".stl", "script": ".py", "part_ir": ".json"}
    written: dict[str, str] = {}
    dest = dest_root / slug
    dest.mkdir(parents=True, exist_ok=True)
    for path in sorted((work / "artifacts").glob("*")):
        if not path.is_file():
            continue
        kind = next((k for sha, k in wanted.items() if sha and sha in path.name), None)
        if kind is None:
            continue
        target = dest / (
            f"{slug}{suffix[kind]}" if kind in {"step", "stl"} else f"{kind}{suffix[kind]}"
        )
        shutil.copy2(path, target)
        written[kind] = str(target)
    return written


def _stated_quantity(node: Any) -> int:
    """How many pieces of this design the decomposition asked for.

    Absent means one. The attribute is written only when it exceeds one, so a
    single part stays byte-identical to every stored artifact that predates
    quantities.
    """

    attributes = getattr(node, "attributes", None) or {}
    raw = attributes.get("quantity", 1)
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        return 1
    return raw


def _bounded_identifier(name: str, *, prefix: str, limit: int) -> str:
    """A bounded identifier that is still an IDENTIFIER.

    Measured 2026-08-06, the enclosure run that first reached interference:

        not_attempted: AmbiguousInterferenceBody: body
        'body:pcb-mounting-boss-threaded-inser' has conflicting geometry, frame, or pose

    Every component identity was built by truncating a slug to a fixed prefix, and
    `pcb-mounting-boss-threaded-inserts-1` through `-4` all cut to
    `pcb-mounting-boss-threaded-inser`. Four solids and four poses arrived under one
    body id and the runner correctly refused them as ambiguous, taking the whole
    assembly verdict with it: 17 of 17 solids verified, 12 published, no verdict.

    A prefix is the worst possible truncation for an occurrence name, because the
    index that distinguishes it is at the END. The runner does require a bounded id,
    so the answer is not to stop truncating: a name that already fits is kept
    verbatim, and only a name that does not gets a digest of its FULL slug appended
    to a shortened head. That keeps every id readable in the common case -- these
    strings appear in runner errors -- while making a collision require a sha256
    prefix collision rather than a shared first 32 characters.
    """

    slug = _slug(name)
    if len(slug) <= limit:
        return f"{prefix}{slug}"
    digest = hashlib.sha256(slug.encode("utf-8")).hexdigest()[:8]
    head = slug[: max(1, limit - len(digest) - 1)].rstrip("-")
    return f"{prefix}{head}-{digest}"


def _component_id(name: str) -> str:
    return _bounded_identifier(name, prefix="cmp-", limit=32)


def _body_id(name: str) -> str:
    return _bounded_identifier(name, prefix="body:", limit=32)


def _source_frame_id(name: str) -> str:
    return _bounded_identifier(name, prefix="frm-part-", limit=24)


def _definition_key_of(node: Any) -> str:
    """Which DESIGN this piece is one of.

    Occurrences carry `definition_name`; a part with a quantity of one never got
    the attribute, so its own name is its definition. Allocation already keys on
    exactly this, and the two must not drift -- a piece allocated as one design
    and authored as another would be dimensioned from the wrong envelope.
    """

    return _slug(str(getattr(node, "definition_name", None) or node.name))


def _author_once_per_definition(
    part_nodes: Sequence[Any],
    author_one: Any,
    *,
    concurrency: int,
    report: Any = None,
) -> list[PartOutcome]:
    """Build each DESIGN once, then stage that solid for every piece of it.

    Measured 2026-08-06: a V8 decomposed to `Main Bearing Cap x5` -- one design,
    one 140 x 35 x 65 mm envelope -- authored five times and produced four
    different parts, at fill 0.446, 0.678, 0.968 and 0.861, with 10, 11, 8 and
    437 faces. Five copies of a cap are five copies of one shape. An assembly
    whose copies differ is wrong however well each one measures alone.

    Allocation already works this way, and for a measured reason: dimensioning is
    a property of the design, so it runs once per definition. Authoring is a
    property of the design too. Doing it per occurrence also made the run make
    341 calls where 36 would do.

    Concurrency is kept ACROSS DEFINITIONS, which is where it was: thirty-six
    designs six at a time is the point, and thirty-six one at a time would be
    slower than the 341 this replaces.
    """

    by_definition: dict[str, list[Any]] = {}
    for node in part_nodes:
        by_definition.setdefault(_definition_key_of(node), []).append(node)

    authored: dict[str, PartOutcome] = {}
    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        futures = {
            pool.submit(author_one, pieces[0]): definition
            for definition, pieces in by_definition.items()
        }
        for future in as_completed(futures):
            definition = futures[future]
            outcome = future.result()
            authored[definition] = outcome
            if report is not None:
                report(outcome, len(by_definition[definition]))

    # Rebuilt in the caller's order rather than in completion order, so the run's
    # part list does not depend on which thread finished first.
    staged: list[PartOutcome] = []
    for node in part_nodes:
        definition = _definition_key_of(node)
        outcome = authored[definition]
        pieces = by_definition[definition]
        if node is pieces[0]:
            staged.append(outcome)
            continue
        staged.append(
            replace(
                outcome,
                key=_slug(str(node.name)),
                name=str(node.name),
                # The spend and the clock belong to the piece that was built. A
                # copy reporting them again would multiply the run's own cost by
                # the quantity.
                cost_usd=0.0,
                cost_by_purpose={},
                seconds=0.0,
                authored_from=outcome.key,
            )
        )
    return staged


def _expanded_part_occurrences(part_nodes: Sequence[Any]) -> list[Any]:
    """One definition stated once becomes the several parts an assembly needs.

    A decomposition names a part TYPE. An assembly is built from part
    OCCURRENCES, and until a part could state a quantity the two were the same
    thing: asked for a V8 short block the planner named a piston, a rod, a wrist
    pin and a compression ring correctly and returned one of each, because the
    proposal had no field in which eight could be written.

    The count now rides on the node's attributes, written only when it exceeds
    one so no stored artifact is re-identified. Expanding here rather than in the
    planner keeps the decomposition a statement about the design -- one piston
    design, eight of them -- while the build list becomes what the assembly
    actually has to place.

    Each occurrence keeps its own name so it is distinguishable downstream, and
    the composer generates one definition per shared brief and stages it per
    occurrence.
    """

    expanded: list[Any] = []
    for node in part_nodes:
        count = _stated_quantity(node)
        if count <= 1:
            expanded.append(node)
            continue
        for index in range(1, count + 1):
            occurrence = node.model_copy(
                update={
                    "id": f"{node.id}-{index:02d}",
                    "name": f"{node.name} {index}",
                }
            )
            # Which design this piece is one of. The occurrence name carries an
            # index so it is distinguishable downstream, but the envelope was
            # dimensioned against the design, and that is what it must look up.
            try:
                object.__setattr__(occurrence, "definition_name", str(node.name))
            except (AttributeError, ValueError):
                pass
            expanded.append(occurrence)
    return expanded


def _allocation_interfaces(graph: Any, part_nodes: Sequence[Any]) -> list[dict[str, str]]:
    """The interfaces the ALLOCATION prompt needs, named by their two real endpoints.

    WHY THIS EXISTS
    `ALLOCATION_PROMPT` ends with "INTERFACES (these parts touch, so their mating
    dimensions must agree)". What was being passed into that section put the
    relationship type in the `a` slot and a HARDCODED EMPTY STRING in `b`, so every
    interface in every run rendered as:

        Ring bore to shaft journal fit:  <->  ()

    Both endpoints blank. The graph knew perfectly well that this was a
    `clearance_fit` between two specific node ids; none of it survived. The model was
    being asked to make two blanks agree, which is why a gear bore is invented rather
    than matched: measured on a real gearbox run, four gears received bores of 20, 20,
    28 and 100 mm against shafts of 20, 25 and 30 mm, one of them derived from the
    gear's own face width because that was the only number in the brief.

    This reuses the SAME edge walk the placement path uses, because an interface node
    carries no endpoints of its own -- the connections live in `graph.edges`. Two
    builders projecting the same nodes into the same shape had drifted into two
    different mistakes, and neither was caught because a blank renders as valid prose.
    """

    keys_by_id = {str(node.id): _slug(str(node.name)) for node in part_nodes}
    pairs = _interface_pairs(graph, set(keys_by_id))
    return [
        {
            "name": item["name"],
            "a": keys_by_id.get(item["a"], item["a"]),
            "b": keys_by_id.get(item["b"], item["b"]),
            "relationship": item["relationship"],
        }
        for item in pairs
    ]


_OCCURRENCE_SUFFIX = re.compile(r"-\d{2}$")
# The runner labels a measured body `cmp-<key>`; `parts[].key` carries no prefix.
_OCCURRENCE_PREFIX = re.compile(r"^cmp-")

# WHAT IS SCARCE IS PROMPT CHARACTERS, NOT A COUNT OF JOINTS.
#
# `_MAX_DECLARED_INTERFACES = 128` was sized when a declared interface meant a pair of
# DESIGN NODES. Expanding a joint over the pieces actually built changed the unit
# underneath it -- four rods on one crank is four pairs -- so the V8 produced 1063 where
# the plan declared 27, and the run trimmed 88% of them before the placer saw any:
#
#     declared interfaces bounded: 1063 expanded pairs trimmed to 128
#
# The cost was never paid. Measured on a 190-part placement prompt: 0 interfaces is 9,224
# characters, 128 is 17,151, and all 1063 is 75,121 -- about 18,780 tokens, against an
# OUTPUT budget for those same parts of 65,068. Every joint fits with room to spare.
#
# This bound and `_MAX_DECLARED_INTERFACES` are two different facts, not two copies of one:
# that one bounds the durable RECORD, which is an artifact-size question, and this one
# bounds what the placer is handed, which is a prompt-size question. Forcing them to share
# a number is what discarded the joints.
_MAX_INTERFACE_PROMPT_CHARACTERS = 200_000


_AXIS_NAMES = ("x", "y", "z")


def _overlap_relief(
    parts: Sequence[Any],
    poses: Mapping[str, Mapping[str, Any]],
    colliding: Sequence[Mapping[str, Any]],
) -> list[str]:
    """How far two overlapping bodies must separate, and on which axis.

    A VOLUME IS A SCALAR WITH NO DIRECTION. Measured on the unseen Geneva indexer, run
    20260807-042950: 12 of 23 measured pairs share solid volume, 7 of them on pairs DECLARED
    to touch. A declared contact means zero distance, not shared volume -- a key in a keyway
    that was actually cut does not occupy the hub's space -- so those seven are real. The
    five accidental ones arrive in identical-volume pairs, 2138.6 twice and 1357.2 twice,
    which is copies repeating one bad offset rather than four separate mistakes.

    All the placer was given was `a and b share N mm^3`, and the retry did not converge. The
    relief distance is arithmetic on boxes already measured: the smallest axis-aligned
    translation that separates two overlapping boxes is the smallest of their three per-axis
    penetration depths.

    It deliberately does not say WHICH body should move. Geometry cannot tell which of the
    two is misplaced, and naming one would be a guess dressed as a measurement. A part with
    no pose is skipped for the same reason.

    Boxes are taken axis-aligned from the measured extents. That over-reports for a rotated
    part rather than under-reporting, which is the only direction this may err: suggesting a
    slightly larger separation than strictly needed costs nothing, while suggesting too small
    a one would leave the parts still overlapping.
    """

    # KEYED BY THE STRIPPED ID, because the runner hands this `cmp-` prefixed pairs while
    # `parts[].key` carries none. Measured 2026-08-07 by running this over a real retained
    # run instead of a fixture: 190 parts, 190 poses, 11 genuinely overlapping pairs, and
    # ZERO lines returned, because every lookup missed. It had passed six unit tests and a
    # call-site mutation, every one of them using synthetic ids that matched each other.
    #
    # `_normalized_pair` names this hazard in its own docstring and `_contact_shortfall`
    # uses it; this did not.
    by_key = {
        _OCCURRENCE_PREFIX.sub("", str(getattr(part, "key", ""))): part for part in parts
    }

    def _box(key: str) -> tuple[list[float], list[float]] | None:
        # BOTH lookups take the stripped id. Fixing only the part lookup left this dead in
        # exactly the same way, because `applied_poses` is keyed by the part key too.
        stripped = _OCCURRENCE_PREFIX.sub("", key)
        part = by_key.get(stripped)
        pose = poses.get(stripped)
        if part is None or pose is None:
            return None
        size = [float(v) for v in (getattr(part, "bbox_mm", None) or ())]
        minimum = [float(v) for v in (getattr(part, "bbox_min_mm", None) or (0.0, 0.0, 0.0))]
        translation = [float(v) for v in (pose.get("translation_mm") or ())]
        if len(size) != 3 or len(translation) != 3 or len(minimum) != 3:
            return None
        low = [translation[axis] + minimum[axis] for axis in range(3)]
        return low, [low[axis] + size[axis] for axis in range(3)]

    lines: list[str] = []
    for entry in colliding:
        pair = list(entry.get("pair") or ())
        if len(pair) != 2:
            continue
        left, right = _box(str(pair[0])), _box(str(pair[1]))
        if left is None or right is None:
            continue
        depths = [
            min(left[1][axis], right[1][axis]) - max(left[0][axis], right[0][axis])
            for axis in range(3)
        ]
        if any(depth <= 0.0 for depth in depths):
            continue
        axis = min(range(3), key=lambda index: depths[index])
        lines.append(
            f"  {pair[0]} and {pair[1]} interpenetrate by {depths[axis]:g} mm on "
            f"{_AXIS_NAMES[axis]}; separating them needs either body moved at least "
            f"{depths[axis]:g} mm along {_AXIS_NAMES[axis]}"
        )
    return lines


def _pitch_conflicts(
    parts: Sequence[Any],
    poses: Mapping[str, Mapping[str, Any]],
) -> list[str]:
    """Instances of one design laid at a pitch smaller than that design's own span.

    ELEVEN OVERLAPS IN THE V8, ONE CAUSE, AND THE PLACER WAS NEVER TOLD IT. Run
    20260807-025423, every pair recomputed from the STEP files and the recorded poses and
    matching the recorded volume to full float precision, so these are real placements
    through each other and not a pose-datum artifact:

        main-bearing-cap 1..5   X = 70, 165, 260, 355, 450   pitch  95.0   span 120.0
        connecting-rod   1..8   X = 45, 105, ... 465         pitch  60.0   span  70.0

    Only consecutive instances collide -- cap 1 and cap 3 sit 190 mm apart -- which is
    exactly the 4-of-5 and 7-of-8 pattern the run reported.

    The placer was given the overlap VOLUME and nothing else, and did not converge in two
    attempts. A volume does not say which way to move anything. The inequality does: it
    names the axis, the spacing chosen, and the span that spacing must clear, so the
    smallest workable spacing follows by arithmetic rather than by another guess.

    It does NOT decide whether the pitch is too small or the part too wide. Geometry cannot
    say which was intended, and asserting one would be a guess dressed as a measurement.
    A piece with no pose is skipped rather than assumed, for the same reason.
    """

    spans_by_node: dict[str, list[tuple[str, list[float], list[float]]]] = {}
    for node, keys in _piece_keys_by_design_node(parts).items():
        by_key = {str(getattr(part, "key", "")): part for part in parts}
        placed: list[tuple[str, list[float], list[float]]] = []
        for key in keys:
            pose = poses.get(key)
            part = by_key.get(key)
            if pose is None or part is None:
                continue
            size = [float(value) for value in (getattr(part, "bbox_mm", None) or ())]
            translation = [float(value) for value in (pose.get("translation_mm") or ())]
            if len(size) != 3 or len(translation) != 3:
                continue
            placed.append((key, translation, size))
        if len(placed) > 1:
            spans_by_node[node] = placed

    messages: list[str] = []
    for node, placed in spans_by_node.items():
        for axis in range(3):
            ordered = sorted(placed, key=lambda item: item[1][axis])
            span = max(item[2][axis] for item in ordered)
            gaps = [
                ordered[index + 1][1][axis] - ordered[index][1][axis]
                for index in range(len(ordered) - 1)
            ]
            tight = [gap for gap in gaps if 0.0 < gap < span]
            if not tight:
                continue
            messages.append(
                f"  {node}: {len(placed)} instances spaced {min(tight):g} mm apart on "
                f"{_AXIS_NAMES[axis]}, but each spans {span:g} mm on that axis, so "
                f"consecutive ones overlap; spacing must be at least {span:g} mm, or the "
                f"parts must be narrower"
            )
    return messages


def _interface_line(interface: Mapping[str, str]) -> str:
    """One rendered joint, in the shape `build_placement_prompt` emits.

    Named so the bound can measure the thing it bounds. `spatial_placement` renders
    `  {name}: {a} <-> {b} ({relationship})`; this mirrors it rather than re-deriving the
    length, because a bound computed against a different string than the one actually sent
    is a bound in name only.
    """

    return (
        f"  {interface.get('name', '?')}: {interface.get('a', '?')} <-> "
        f"{interface.get('b', '?')} ({interface.get('relationship', 'unspecified')})\n"
    )


def _bounded_interface_pairs(
    interfaces: Sequence[Mapping[str, str]],
) -> list[dict[str, str]]:
    """As many declared joints as the placement prompt can carry, in order.

    Order is preserved because the pair list feeds a durable record and reordering makes two
    runs incomparable. An empty list is not an error: this runs while a verdict is being
    assembled and raising would cost the record it protects.
    """

    kept: list[dict[str, str]] = []
    spent = 0
    for interface in interfaces:
        spent += len(_interface_line(interface))
        if spent > _MAX_INTERFACE_PROMPT_CHARACTERS:
            break
        kept.append(dict(interface))
    return kept


def _piece_keys_by_design_node(parts: Sequence[Any]) -> dict[str, list[str]]:
    """Which built pieces came from which design node, in build order.

    EVERY INTERFACE NAMING A PART BUILT MORE THAN ONCE WAS DROPPED. Measured on the
    unrestricted V8 run 20260807-014607: the planner emitted 22 interface nodes and 3
    survived, naming 4 bare `node-XXXX` ids between them, while the run's own 200 pieces
    carry keys of two other shapes entirely.

    `_expanded_part_occurrences` gives every occurrence of a quantity>1 node a suffixed id,
    so none keeps the bare node id, and `_author_once_per_definition` then re-keys the
    copies to a slug of their name. Interfaces are declared against the BARE id, and
    `_interface_pairs` keeps a pair only when both ends are in the caller's key set. For a
    part built more than once that test can never pass, so only interfaces between two
    singleton nodes survived -- which is exactly the 3 that did.

    Nothing new has to be recorded to undo it. A singleton's key IS its node id; a first
    occurrence's key is the node id plus a two-digit suffix; and a copy carries
    `authored_from` pointing at that first occurrence. That is enough to invert.
    """

    by_node: dict[str, list[str]] = {}
    for part in parts:
        key = str(getattr(part, "key", "") or "")
        if not key:
            continue
        origin = str(getattr(part, "authored_from", "") or "") or key
        by_node.setdefault(_OCCURRENCE_SUFFIX.sub("", origin), []).append(key)
    return by_node


def _expand_interface_to_pieces(
    interface: Mapping[str, str],
    pieces_by_node: Mapping[str, Sequence[str]],
) -> list[dict[str, str]]:
    """One declared joint between two designs, over the pieces actually built.

    Four connecting rods really do each ride the crankshaft, so a rod-to-crank interface is
    four measurable pairs and not one. Dropping all four -- which is what happened -- leaves
    the placer with nothing to hold those bodies against.

    An endpoint that produced no piece yields nothing, keeping `_interface_pairs`' existing
    rule that a relation to a part which does not exist cannot constrain a placement. A
    piece is never paired with itself: `_distinct_part_keys` exists because one self-pair
    once cost a 19-part run its entire verdict.
    """

    left = list(pieces_by_node.get(str(interface.get("a", "")), ()))
    right = list(pieces_by_node.get(str(interface.get("b", "")), ()))
    pairs: list[dict[str, str]] = []
    for a in left:
        for b in right:
            if a == b:
                continue
            pairs.append(
                {
                    "name": str(interface.get("name", "interface")),
                    "a": a,
                    "b": b,
                    "relationship": str(interface.get("relationship", "")),
                }
            )
    return pairs


def _piece_interface_pairs(graph: Any, parts: Sequence[Any]) -> list[dict[str, str]]:
    """The declared joints, resolved over design nodes and expanded over built pieces.

    The two halves have to happen in that order. Matching the graph against piece keys --
    which is what the assembly path did -- drops every interface to a part built more than
    once, because no piece of a quantity>1 node carries the bare node id the interface
    names.

    A joint between two parts each built ten times is a hundred pairs, so this is bounded --
    but by `_MAX_INTERFACE_PROMPT_CHARACTERS`, the cost the pairs actually impose, not by a
    count. Bounding it by `_MAX_DECLARED_INTERFACES` is what discarded 88% of the V8's
    joints: that constant was sized when a declared interface meant a pair of design nodes,
    and expanding over pieces changed the unit underneath it. The bound announces itself
    when it bites, because a cap that does not say so reads as a discrepancy -- which is the
    only reason the 1063 was ever noticed.
    """

    pieces_by_node = _piece_keys_by_design_node(parts)
    node_pairs = _interface_pairs(graph, set(pieces_by_node))
    expanded: list[dict[str, str]] = []
    for interface in node_pairs:
        expanded.extend(_expand_interface_to_pieces(interface, pieces_by_node))
    kept = _bounded_interface_pairs(expanded)
    if len(kept) < len(expanded):
        # This module reports with `print`; it has no logger. Writing
        # `_TYPED_PROOF_LOGGER.info` here would be a NameError on the one path that
        # matters, which is a mistake already made once in this file's history.
        print(
            f"  declared interfaces bounded: {len(expanded)} expanded pairs "
            f"trimmed to {len(kept)} by a {_MAX_INTERFACE_PROMPT_CHARACTERS}-character "
            f"prompt bound"
        )
    return kept


def _interface_pairs(graph: Any, part_keys: set[str]) -> list[dict[str, str]]:
    """Project the graph's interface nodes into the {name, a, b} shape placement wants.

    An interface node carries NO endpoints of its own -- the connections live in
    `graph.edges` as source/target node ids. An earlier version read `node.connects`
    and friends, found nothing, and silently produced an empty interface list, so the
    model was asked to place six parts with no stated relationships between them.

    Only pairs whose BOTH ends are produced parts are returned. An interface naming a
    part that does not exist is dropped rather than passed through, because a relation
    to a missing part cannot constrain a placement.
    """

    nodes = {str(node.id): node for node in getattr(graph, "nodes", ())}
    neighbours: dict[str, list[str]] = {}
    for edge in getattr(graph, "edges", ()):
        source = str(getattr(edge, "source_node_id", ""))
        target = str(getattr(edge, "target_node_id", ""))
        for a, b in ((source, target), (target, source)):
            node = nodes.get(a)
            if node is not None and getattr(node, "node_type", "") == "interface":
                neighbours.setdefault(a, []).append(b)
    pairs: list[dict[str, str]] = []
    for interface_id, ends in neighbours.items():
        parts = [item for item in dict.fromkeys(ends) if item in part_keys]
        if len(parts) != 2:
            continue
        pairs.append(
            {
                "name": str(getattr(nodes[interface_id], "name", "interface")),
                "a": parts[0],
                "b": parts[1],
                # THE PLANNER WRITES `relationship_type`. This asked for
                # `relationship`, so every interface has been reported as
                # "unspecified" since the key was introduced -- the graph knew
                # `clearance_fit`, `bolted_joint`, `threaded_joint`, and none of it
                # reached the model. Both spellings are read so a graph written by
                # either convention still resolves.
                "relationship": str(
                    (getattr(nodes[interface_id], "attributes", {}) or {}).get(
                        "relationship_type", ""
                    )
                    or (getattr(nodes[interface_id], "attributes", {}) or {}).get(
                        "relationship", ""
                    )
                    or "unspecified"
                ),
            }
        )
    return pairs


def _rotation_matrix(quaternion: Any) -> list[list[float]]:
    """Rotation matrix for a `(w, x, y, z)` quaternion, identity when there is none.

    Both the pre-check and the kernel receive the pose as `to_export_pose` produces it,
    so both read the same four numbers in the same order. Anything that reinterprets
    them separately would be a second copy of the fact.
    """

    if not isinstance(quaternion, (list, tuple)) or len(quaternion) != 4:
        return [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    w, x, y, z = (float(value) for value in quaternion)
    return [
        [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w), 2.0 * (x * z + y * w)],
        [2.0 * (x * y + z * w), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w)],
        [2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y)],
    ]


def _planned_interface_declarations(
    interfaces: Sequence[Mapping[str, str]],
) -> dict[frozenset[str], str | None]:
    """Derive one relationship declaration per unordered planned pair.

    A duplicate pair with conflicting relationship declarations is retained as planned,
    but its relationship becomes ``None``. Choosing either declaration would invent which
    one controls the joint.
    """

    declarations: dict[frozenset[str], str | None] = {}
    for interface in interfaces:
        left = str(interface.get("a") or "").strip()
        right = str(interface.get("b") or "").strip()
        if not left or not right or left == right:
            continue
        pair = _normalized_pair((left, right))
        relationship = str(interface.get("relationship") or "").strip() or None
        if pair not in declarations:
            declarations[pair] = relationship
        elif declarations[pair] != relationship:
            declarations[pair] = None
    return declarations


def _planned_interface_pairs(
    interfaces: Sequence[Mapping[str, str]],
) -> list[list[str]]:
    """The part pairs the plan said would touch, derived from its declarations."""

    pairs = (tuple(sorted(pair)) for pair in _planned_interface_declarations(interfaces))
    return [list(pair) for pair in sorted(pairs)]


def _finite_nonnegative(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    measured = float(value)
    return measured if math.isfinite(measured) and measured >= 0.0 else None


def _pair_measurements(
    measured: Sequence[Mapping[str, Any]],
    interfaces: Sequence[Mapping[str, str]],
) -> list[dict[str, Any]]:
    """Join exact pair geometry to declared contact intent without inferring a fit.

    ``interference_fit`` is only a stated relationship on this path. Positive common
    volume distinguishes that statement from accidental overlap, but does not prove the
    fit: measured feature limits are still absent, so the assembly must refuse it.
    """

    declarations = _planned_interface_declarations(interfaces)
    observations: list[dict[str, Any]] = []
    for item in measured:
        pair = item.get("pair") if isinstance(item, Mapping) else None
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        volume = _finite_nonnegative(item.get("common_volume_mm3"))
        if volume is None:
            continue
        distance = _finite_nonnegative(item.get("minimum_distance_mm"))
        normalized = _normalized_pair(pair)
        planned = normalized in declarations
        relationship = declarations.get(normalized)
        if volume > 0.0 and relationship == "interference_fit":
            classification = "stated_interference_fit"
        elif volume > 0.0 and planned:
            classification = "planned_penetration"
        elif volume > 0.0:
            classification = "accidental_overlap"
        elif distance == 0.0 and planned:
            classification = "planned_zero_distance_contact"
        elif distance == 0.0:
            classification = "unplanned_zero_distance_contact"
        else:
            classification = "separated"
        observations.append(
            {
                "a": str(pair[0]),
                "b": str(pair[1]),
                "minimum_distance_mm": distance,
                "common_volume_mm3": volume,
                "classification": classification,
                "relationship": relationship,
            }
        )
    return observations


def _interface_contact_verdict(
    pair_gaps: Sequence[Mapping[str, Any]],
    interfaces: Sequence[Mapping[str, str]],
) -> dict[str, Any]:
    """Did the interfaces the plan DECLARED actually come out mated?

    PROHIBITED RELATIONS WERE MEASURED. REQUIRED ONES WERE NOT.

    `_pair_measurements` already classifies a declared pair whose parts ended up
    apart as `separated`, and the result was serialised as `pair_gaps_mm` and read
    by nothing. That is the same shape as the interference verdict before
    `_assembly_succeeded` existed, and the docstring of that function records how
    long it went unnoticed.

    It matters because an exploded assembly has no interference. Measuring only
    that nothing overlaps certifies a pile of parts that never touch: every pair
    is `separated`, the collision verdict is clean, and the run reports success.

    A separated declared interface is refused rather than failed. Nothing here
    states how large a gap was intended -- a clearance fit is a legitimate design
    and this data cannot distinguish it from a part that simply missed its mate.
    So the honest verdict is that the mate was not shown to happen, and the pairs
    are named so a reader can see which.
    """

    if not _planned_interface_pairs(interfaces):
        return {
            "interface_contact_verification": "not_required",
            "interface_contact_verification_reason": (
                "the plan declares no interface between generated parts, so there is "
                "no required contact to hold the geometry against"
            ),
        }
    if not pair_gaps:
        return {
            "interface_contact_verification": "not_attempted",
            "interface_contact_verification_reason": (
                "no pair geometry was measured, so a declared interface cannot be "
                "shown to have mated"
            ),
        }
    separated = sorted(
        f"{item['a']}-{item['b']}"
        for item in pair_gaps
        if item.get("classification") == "separated"
        and item.get("relationship") is not None
    )
    if separated:
        return {
            "interface_contact_verification": "not_verifiable",
            # Bounded in whole pair names, and it says how many it withheld. The `[:300]`
            # slice that stood here named 3 of 101 separated joints and cut the fourth in
            # half, which states less than the record knows.
            "interface_contact_verification_reason": (
                "a declared interface measured as separated, so the mate was not "
                "shown to happen and no intended gap is stated to judge it by: "
                + _join_named_pairs(sorted(separated))
            ),
        }
    return {
        "interface_contact_verification": "verified_correct",
        "interface_contact_verification_reason": (
            "every declared interface measured as contact or as a named fit"
        ),
    }


def _insertion_order_verdict(
    *,
    collision_verdict: Mapping[str, Any],
    placement: Any,
    placed: Sequence[PartOutcome],
    poses: Mapping[str, Mapping[str, Any]],
    interfaces: Sequence[Mapping[str, str]],
) -> dict[str, Any]:
    """Run existing path verifier, or retain an exact refusal reason."""

    if collision_verdict.get("assembly_verification") != "verified_correct":
        return {
            "assemblability_verification": "not_verifiable",
            "assemblability_verification_reason": (
                "insertion order refused because final-pose contact or penetration is unresolved"
            ),
            "assembly_sequence": None,
        }

    sizes = {item.key: item.bbox_mm for item in placed if item.bbox_mm is not None}
    step_paths = {item.key: item.step_path for item in placed if item.step_path is not None}
    try:
        plan = build_assemblability_plan(placement, sizes, interfaces)
        final_poses: dict[str, dict[str, Any]] = {}
        for part in placement.placements:
            if part.part_key not in poses:
                continue
            pose = part.to_assemblability_pose()
            pose["translation_mm"] = list(poses[part.part_key]["translation_mm"])
            final_poses[part.part_key] = pose
        plan = {**plan, "final_poses": final_poses}
        report = verify_assemblability_step_files(step_paths, plan)
    except Exception as exc:  # noqa: BLE001 - missing evidence is a refusal, never a pass
        return {
            "assemblability_verification": "not_verifiable",
            "assemblability_verification_reason": f"insertion order unavailable: {exc}"[:300],
            "assembly_sequence": None,
        }

    verdict = str(report.get("verdict") or "not_verifiable")
    if verdict not in {"verified_correct", "verified_wrong", "not_verifiable"}:
        verdict = "not_verifiable"
    return {
        "assemblability_verification": verdict,
        "assemblability_verification_reason": str(
            report.get("reason") or "insertion verifier returned no reason"
        )[:300],
        "assembly_sequence": report.get("assembly_sequence"),
        "assemblability_contract_version": report.get("contract_version"),
        "assemblability_successful_sequence_count": report.get("successful_sequence_count", 0),
        "assemblability_artifact_bindings": report.get("artifact_bindings", {}),
    }


def verify_assembly(
    request: str,
    outcomes: Sequence[PartOutcome],
    interfaces: Sequence[Mapping[str, str]],
    *,
    model: Any,
    timeout_s: int = 900,
    feedback: str = "",
) -> dict[str, Any]:
    """Place the produced parts and measure collisions, recording what was PLANNED.

    Records `planned_interface_pairs` on every verdict, including refusals. A colliding
    pair that shares a planned interface was SUPPOSED to meet, so an overlap means the
    two parts cannot meet cleanly as dimensioned; a colliding pair with no interface was
    never meant to touch, so an overlap means the poses put them through each other.
    Those point at different stages, and the list needed to tell them apart was being
    handed to this function and dropped.

    Measured on the retained runs: 35 colliding pairs across six designs, 34 of them
    overlapping by more than 2 percent of the smaller part's own bounding box, with
    outliers at 47.9, 40.0 and 80.8 percent. Those are not surfaces meeting at a rounded
    coordinate, and splitting them by planned interface was impossible from
    `assembly.json` as written.
    """

    verdict = _verify_assembly(
        request,
        outcomes,
        interfaces,
        model=model,
        timeout_s=timeout_s,
        feedback=feedback,
    )
    if "assemblability_verification" not in verdict:
        verdict = {
            **verdict,
            "assemblability_verification": "not_verifiable",
            "assemblability_verification_reason": (
                "insertion order unavailable because final-pose measurement did not complete"
            ),
            "assembly_sequence": None,
        }
    return {
        **verdict,
        "planned_interface_pairs": _planned_interface_pairs(interfaces),
    }


def _verify_assembly(
    request: str,
    outcomes: Sequence[PartOutcome],
    interfaces: Sequence[Mapping[str, str]],
    *,
    model: Any,
    timeout_s: int = 900,
    feedback: str = "",
) -> dict[str, Any]:
    """Place the produced parts in one frame and measure whether they collide.

    Returns a verdict, never a bare boolean. The three outcomes are kept distinct
    because they mean different things to whoever reads them:

      verified_correct  every pair was measured and none interfere
      verified_wrong    a pair was measured and they DO interfere
      not_attempted     something upstream was missing, so nothing was measured

    The third is not a soft pass. Reporting "no interference found" when no
    interference test ran is the exact false green this whole layer exists to
    prevent.
    """

    # INTERFERENCE IS A GEOMETRIC FACT, NOT A CLAIM VERDICT.
    #
    # This filtered on `item.ok`, i.e. `_is_published`, i.e.
    # VERIFIED_FOR_STATED_REQUIREMENTS. Two solids either share volume or they do not,
    # and that is decided from STEP geometry and a measured envelope. Whether a part's
    # material claim was creditable has no bearing on it.
    #
    # Traced before changing: nothing downstream of `placed` reads publication status,
    # geometry_verified, verification_status or any check field. The pair builder uses
    # step_path and the resolved pose; the runner contract requires .step paths and valid
    # frames and has no publication field. The rationale comments in this file say the two
    # are deliberately separate -- a part can have a measured-exact envelope, a valid STEP
    # and a watertight STL and still be refused publication because a brief clause is not
    # decidable from geometry. No commit message claims publication is needed for the
    # measurement to be sound.
    #
    # Measured on a 10-assembly bench: placeable parts under the old rule vs this one --
    # desk 6/6, bookshelf 5/5, enclosure 4/4 unchanged; gearbox 2 -> 5, robot-arm 1 -> 2,
    # vise 1 -> 4, pump 2 -> 12. The four assemblies that skipped interference entirely had
    # authored correct geometry for every part.
    #
    # Those numbers were measured while `_measured_bbox` still read the wrong level of the
    # verification report and so returned None for every refused part, which capped this
    # filter at the parts that had published. Re-measured 2026-08-02 over the same 72
    # retained artifacts once that reader was fixed, using `_geometry_verdict` and
    # `_measured_bbox` themselves rather than a hand-rolled proxy:
    #
    #     desk 6, bookshelf 5, enclosure 5, gearbox 9, robot-arm 7, vise 7,
    #     quadcopter 11, turbine 4, four-stroke 7, pump 11  -- 23 -> 72 in total
    #
    # Five assemblies cross the two-part threshold that could not before: four-stroke,
    # quadcopter, robot-arm, turbine and vise. Gearbox cleared the threshold on published
    # parts alone and still reported `not_attempted`, so whatever stops it lives downstream
    # of this filter and is not explained by anything here.
    placed = [
        item
        for item in outcomes
        if item.geometry_verified and item.step_path and item.bbox_mm
    ]
    if len(placed) < 2:
        return {
            "assembly_verification": "not_attempted",
            "assembly_verification_reason": (
                f"only {len(placed)} part(s) with measured-correct geometry carry a STEP "
                "and a measured envelope; interference needs at least two"
            ),
        }
    # One distinct key per piece. Three pieces sharing a key made coverage unsatisfiable
    # and collapsed the reverse map below onto a single body; see `_placement_keys`.
    placement_keys = _placement_keys(placed)
    parts_payload = [
        {
            "key": placement_key,
            "name": item.name,
            # `build_placement_prompt` reads `size`, not `size_mm`. Getting this
            # wrong cost a whole 8-minute assembly run: the parts all built, and
            # placement died on a KeyError that surfaced only as
            # "placement unavailable: 'size'".
            "size": list(item.bbox_mm or ()),
            # Rendered by `build_placement_prompt` when present, omitted when not.
            "mating_features": list(item.mating_features or ()),
        }
        for placement_key, item in zip(placement_keys, placed)
    ]
    try:
        placement = place_parts(
            model, request, parts_payload, interfaces, feedback=feedback
        )
    except Exception as exc:  # noqa: BLE001 - a failed placement is not a collision
        return {
            "assembly_verification": "not_attempted",
            "assembly_verification_reason": f"placement unavailable: {exc}"[:300],
        }

    # Indexed by the SAME distinct placement key the payload above was built with. Keying
    # this by `item.key` collapsed three pieces onto one entry, so at most one of them
    # could ever receive the pose computed for it.
    by_key = {
        placement_key: item for placement_key, item in zip(placement_keys, placed)
    }
    poses: dict[str, dict[str, list[float]]] = {}
    # `SpatialPlacement.placements`, keyed by `part_key`.
    for part in placement.placements:
        outcome_for_part = by_key.get(part.part_key)
        if outcome_for_part is None:
            continue
        pose = part.to_export_pose()
        # Resolve what the placement's translation actually positions.
        #
        # `to_export_pose` reports the translation as stated, and every consumer moves
        # the part's SOURCE ORIGIN by it. A placement whose datum is the minimum corner
        # or the centroid means something different, and the difference is wherever
        # that point sits in the part's own coordinates. Interference can otherwise be
        # exact about a pose that is wrong by half a part.
        #
        # Skipped, not guessed, when the part's own box was not measured: an
        # unresolvable datum is reported by leaving the part out of the sweep rather
        # than by assuming the source origin, which is the assumption this fixes.
        if outcome_for_part.bbox_min_mm is None or outcome_for_part.bbox_mm is None:
            continue
        pose["translation_mm"] = part.source_origin_translation_mm(
            outcome_for_part.bbox_min_mm,
            outcome_for_part.bbox_mm,
        )
        poses[part.part_key] = pose
    # WHERE A JOINT CAN BE DERIVED, THE DERIVED POSE WINS.
    #
    # Everything above is a model's PROPOSAL. Interference feedback corrects most of it --
    # 346 overlaps to 26 in one pass, 300 to 4 in another -- and then converges with the
    # joints it cannot nudge: run 7 ended with four wrist pins driven through four
    # connecting rods, and a third attempt bought nothing, because "align these two axes"
    # is a constraint and not a nudge.
    #
    # Only parts whose joint is identifiable by measured diameters move. Everything else
    # keeps its proposed pose and the sweep still measures all of them.
    # Counted here because it BOUNDS what follows: a pose is derived only where a joint was
    # declared, so a part the plan never joined can only ever keep its proposal.
    unjoined_parts = _parts_without_declared_interface(
        [item.key for item in placed], interfaces
    )
    poses, derived_parts, skipped_mates = _apply_derived_mates(
        poses,
        [
            {
                "key": placement_key,
                "mating_features": list(item.mating_features or ()),
            }
            for placement_key, item in zip(placement_keys, placed)
        ],
        interfaces,
    )
    # DISTINCT, because `itertools.combinations` over a repeated key pairs it with itself
    # and the runner refuses the whole batch: "pairs[10] repeats or self-pairs an exact
    # body" cost run 10 its verdict with 19 parts built and 0 unjoined.
    keys, repeated_keys = _distinct_part_keys(
        [key for key in placement_keys if key in poses]
    )
    if len(keys) < 2:
        return {
            "assembly_verification": "not_attempted",
            "assembly_verification_reason": (
                "the placement did not pose at least two produced parts"
            ),
        }

    # Cheap pre-check on the PROPOSAL: axis-aligned boxes where the SOLIDS will sit.
    #
    # The contract is one-sided and only one direction is load-bearing. Boxes that
    # overlap may still bound solids that clear, so a flag here is a warning. Boxes that
    # do NOT overlap bound solids that cannot touch, so the absence of a flag is a
    # guarantee, and that is the half this must never get wrong.
    #
    # `poses[key]["translation_mm"]` is the translation applied to the part's SOURCE
    # ORIGIN (see `source_origin_translation_mm` above), so the solid occupies
    # `[T + bbox_min, T + bbox_min + size]`. `axis_aligned_overlap_mm3` reads its first
    # argument as the box's MINIMUM CORNER. Passing `T` therefore tested a box displaced
    # by `-bbox_min` from the solid the kernel measures.
    #
    # That cancels when two parts share a `bbox_min` -- the displacement is common and
    # the relative geometry survives -- which is why it went unseen. It does not cancel
    # when parts are modelled about different local origins, which is the normal case
    # when a model authors each part separately. Measured on `bench-65-20260802-164918`,
    # enclosure: `proposed_overlaps` empty while the kernel measured 11199.999999999998
    # mm^3 of shared volume at zero minimum distance. One part centred on its origin and
    # one built from its corner is enough to produce it.
    # ROTATION IS PART OF WHERE THE SOLID IS.
    #
    # This tested a rotated part against its UNROTATED local box, which is a box the
    # solid has left. A box that does not contain its own solid bounds nothing, and the
    # one-sided guarantee fails.
    #
    # Measured on `bench-69-20260802-201634`, with the min-corner fix already in: the
    # gearbox, which is close to axis-aligned, had 18 real collisions and flagged all
    # 18. The quadcopter, whose four arms sit at ninety degrees to one another, had 4
    # and flagged 2. The min-corner fix was necessary and not sufficient.
    #
    # The conservative world box of a rotated box is standard: rotate the centre, and
    # take half-extents `|R| h` -- the absolute-valued rotation matrix applied to the
    # half-extents. That is never smaller than the true extent, so it over-reports and
    # never under-reports, which is the only direction this contract permits.
    def _world_box(key: str) -> tuple[list[float], list[float]]:
        pose = poses[key]
        translation = [float(value) for value in pose["translation_mm"]]
        size = [float(value) for value in (by_key[key].bbox_mm or (0.0, 0.0, 0.0))]
        minimum = [float(value) for value in (by_key[key].bbox_min_mm or (0.0, 0.0, 0.0))]
        rotation = _rotation_matrix(pose.get("rotation_quat"))
        half = [value / 2.0 for value in size]
        centre = [minimum[axis] + half[axis] for axis in range(3)]
        rotated_centre = [
            sum(rotation[row][col] * centre[col] for col in range(3)) for row in range(3)
        ]
        rotated_half = [
            sum(abs(rotation[row][col]) * half[col] for col in range(3))
            for row in range(3)
        ]
        world_min = [
            translation[axis] + rotated_centre[axis] - rotated_half[axis]
            for axis in range(3)
        ]
        return world_min, [value * 2.0 for value in rotated_half]

    proposed_overlaps = []
    for left, right in itertools.combinations(keys, 2):
        left_min, left_size = _world_box(left)
        right_min, right_size = _world_box(right)
        volume = axis_aligned_overlap_mm3(
            left_min,
            left_size,
            right_min,
            right_size,
        )
        if volume > 0.0:
            proposed_overlaps.append(
                {"a": left, "b": right, "overlap_mm3": round(volume, 3)}
            )

    # EXACT INTERSECTION IS OWED ONLY WHERE IT CAN FIND SOMETHING.
    #
    # Two axis-aligned boxes that do not overlap contain solids that provably
    # cannot intersect, and that overlap is already computed above to build
    # `proposed_overlaps`. Measuring the rest exactly buys a zero everyone already
    # knew, at the price of the whole run: a 94-part V8 enumerates 4,371 pairs
    # against a 900 second budget, which is 0.2 seconds each. The largest design in
    # the retained fleet is 16 parts, so 120 pairs, and nothing had exercised this.
    # The measured consequence is `interference run failed`, and from there
    # `assembly_verification: not_attempted` -- no verdict at all.
    #
    # A DECLARED interface is measured regardless of distance. Its real separation
    # is what the contact verdict reads, and "these two were supposed to meet and
    # are 40 mm apart" is exactly the finding that would be lost by skipping it.
    #
    # The skipped count is reported. A silent reduction reads as coverage the run
    # did not have, which is the same defect the interference list already carries a
    # total for.
    overlapping = {
        tuple(sorted((str(item["a"]), str(item["b"])))) for item in proposed_overlaps
    }
    planned_pairs = {
        tuple(sorted(pair)) for pair in _planned_interface_declarations(interfaces)
    }
    skipped_no_overlap = 0
    pairs = []
    for left, right in itertools.combinations(keys, 2):
        pair_key = tuple(sorted((left, right)))
        if pair_key not in overlapping and pair_key not in planned_pairs:
            skipped_no_overlap += 1
            continue
        pairs.append(
            {
                "id_a": _component_id(left),
                "id_b": _component_id(right),
                "body_id_a": _body_id(left),
                "body_id_b": _body_id(right),
                "step_a": by_key[left].step_path,
                "step_b": by_key[right].step_path,
                "pose_a": {
                    "translation_mm": poses[left]["translation_mm"],
                    "rotation_quat_wxyz": poses[left]["rotation_quat"],
                },
                "pose_b": {
                    "translation_mm": poses[right]["translation_mm"],
                    "rotation_quat_wxyz": poses[right]["rotation_quat"],
                },
                # The runner requires canonical `frm-` identifiers. Each part
                # arrives in its OWN frame and is measured in ONE shared target
                # frame -- that shared frame is what makes this an assembly check
                # rather than six unrelated parts.
                "source_frame_id_a": _source_frame_id(left),
                "source_frame_id_b": _source_frame_id(right),
                "target_frame_id_a": "frm-assembly",
                "target_frame_id_b": "frm-assembly",
            }
        )
    try:
        result = run_interference(pairs, timeout_s)
    except Exception as exc:  # noqa: BLE001
        return {
            "assembly_verification": "not_attempted",
            "assembly_verification_reason": f"interference run failed: {exc}"[:300],
            "pairs_skipped_no_overlap": skipped_no_overlap,
            "poses_derived_from_mates": sorted(derived_parts),
            **_axial_assumption_record(derived_parts),
            "proposed_overlaps": proposed_overlaps,
            "applied_poses": poses,
        }
    if not getattr(result, "ok", False):
        return {
            "assembly_verification": "not_attempted",
            "assembly_verification_reason": (
                f"{getattr(result, 'error_type', 'unknown')}: "
                f"{getattr(result, 'error', '')}"
            )[:300],
            "proposed_overlaps": proposed_overlaps,
            "applied_poses": poses,
        }
    facts = getattr(result, "facts", {}) or {}
    measured = facts.get("interference") if isinstance(facts, Mapping) else None
    # READ THE NUMBER THE KERNEL ACTUALLY PRODUCED.
    #
    # This keyed the verdict on an `interferes` flag, and NOTHING IN THIS REPO
    # EVER WRITES `interferes` -- one read here, zero writes anywhere. So `colliding`
    # was always empty and EVERY assembly reported `verified_correct`, whatever the
    # geometry did. Every "N/N assemblies interference-verified" line this bench has
    # ever printed was a false green.
    #
    # The measurement was running the whole time. The contained kernel unions each
    # posed pair and reports `common_volume_mm3`; confirmed against real retained
    # records, whose keys are exactly: pair, body_pair, source_sha256_pair,
    # length_unit, coordinate_convention, solid_policy, solid_count_pair,
    # solid_ids_pair, common_volume_mm3. No `interferes`. The test ran and nobody
    # read the answer -- which is the precise false green this function's own
    # docstring says it exists to prevent.
    #
    # CONTACT IS NOT INTERFERENCE. Parts that touch are a legitimate and common
    # assembly condition, and two solids sharing a face have a common VOLUME of
    # exactly zero. Only a positive shared volume is material actually occupying the
    # same space, so the comparison is strictly greater than zero.
    def _common_volume(item: Any) -> float | None:
        if not isinstance(item, Mapping):
            return None
        return _finite_nonnegative(item.get("common_volume_mm3"))

    volumes = [_common_volume(item) for item in (measured or ())]
    unreadable = [item for item, volume in zip(measured or (), volumes) if volume is None]
    colliding = [
        {**item, "common_volume_mm3": volume}
        for item, volume in zip(measured or (), volumes)
        if volume is not None and volume > 0.0
    ]
    if unreadable or not measured:
        # A pair whose volume cannot be read is not a pass. Reporting "none
        # interfere" when a pair was never decided is the same false green in a
        # different costume.
        return {
            "assembly_verification": "not_attempted",
            "assembly_verification_reason": (
                f"{len(unreadable)} of {len(measured or ())} measured pairs carry no "
                "readable common_volume_mm3, so interference cannot be decided"
            )[:300],
            "pairs_measured": len(pairs),
            "pairs_skipped_no_overlap": skipped_no_overlap,
            "poses_derived_from_mates": sorted(derived_parts),
            **_axial_assumption_record(derived_parts),
            "proposed_overlaps": proposed_overlaps,
            "applied_poses": poses,
        }
    pair_gaps = _pair_measurements(measured, interfaces)
    stated_interference_fits = sum(
        item["classification"] == "stated_interference_fit" for item in pair_gaps
    )
    interface_contact_verdict = _interface_contact_verdict(pair_gaps, interfaces)
    # The collision verdict, with a planned overlap named apart from an accidental one.
    # Both counts, the cap disclosure and the reason string live in one place so the
    # numbers cannot drift from the prose that describes them.
    collision_verdict = _collision_verdict(
        colliding,
        pairs=len(pairs),
        planned=_planned_interface_pairs(interfaces),
        stated_interference_fits=stated_interference_fits,
        derived_parts=derived_parts,
        skipped_mates=skipped_mates,
        unjoined_parts=unjoined_parts,
        repeated_keys=repeated_keys,
    )
    insertion_verdict = _insertion_order_verdict(
        collision_verdict=collision_verdict,
        placement=placement,
        placed=placed,
        poses=poses,
        interfaces=interfaces,
    )
    return {
        **collision_verdict,
        **insertion_verdict,
        **interface_contact_verdict,
        # How many pairs were decided by boxes rather than by exact geometry.
        "pairs_skipped_no_overlap": skipped_no_overlap,
        "pair_gaps_mm": pair_gaps,
        "proposed_overlaps": proposed_overlaps,
        "applied_poses": poses,
        # THE ASSEMBLY ORDERING, CARRIED SO THE NEXT DECISION IS MEASURABLE.
        #
        # `SpatialPlacement` has held `initially_installed` and `assembly_order` since the
        # placement prompt began asking for them, and `build_assemblability_plan` needs
        # both: it RAISES "the placement names no initially-installed part" when the first
        # is empty, because a starting point cannot be inferred from geometry.
        #
        # Both proposal fields stay beside the measured sequence. An empty starting set
        # makes `build_assemblability_plan` refuse, while a supplied order remains only a
        # hypothesis until `assembly_sequence` records the verifier's result.
        **_ordering_record(placement),
        "placement_basis": placement.worst_basis()
        if hasattr(placement, "worst_basis")
        else None,
    }


# A large assembly can declare many joints and an unbounded list is an unbounded
# artifact, exactly as the interference pair list already bounds itself.
_MAX_DECLARED_INTERFACES = 128


# Bounded: this lands in a durable record and a 200-joint assembly must not write
# 200 lines of it. Enough to see the shape of a failure, not a transcript.
_MAX_SKIPPED_MATES = 32


def _mate_operands(mate: Any, index: int) -> tuple[Any, Any, Any]:
    """Build the two interfaces and the joint for one derived mate.

    One builder, used by the placement and by the check on an extra mate, so the two
    cannot describe the same joint differently -- which is the drift this repository has
    found nine times.
    """

    from design_state import Interface, Mate

    ifc_a = Interface(
        id=f"ifc-a-{index}", component=mate.a_component, kind="axis",
        stable_key=f"ifc-a-{index}", frame=f"frm-{mate.a_component}",
        spec={
            "origin_in_frame": list(mate.a_feature.get("center_mm") or [0.0, 0.0, 0.0]),
            "normal": list(mate.a_feature["axis"]),
        },
    )
    ifc_b = Interface(
        id=f"ifc-b-{index}", component=mate.b_component, kind="axis",
        stable_key=f"ifc-b-{index}", frame=f"frm-{mate.b_component}",
        spec={
            "origin_in_frame": list(mate.b_feature.get("center_mm") or [0.0, 0.0, 0.0]),
            "normal": list(mate.b_feature["axis"]),
        },
    )
    joint = Mate(
        id=f"mate-{index}", kind="concentric",
        a={"component": mate.a_component, "interface": ifc_a.id},
        b={"component": mate.b_component, "interface": ifc_b.id},
    )
    return joint, ifc_a, ifc_b


def _extra_mate_verdict(mate: Any, poses: Mapping[str, Any], index: int) -> str:
    """Measure whether the surviving placement still satisfies this joint."""

    from assembly_graph import solve_mate
    from assembly_graph.transform import Pose

    actual = poses.get(mate.b_component)
    anchor = poses.get(mate.a_component)
    label = f"{mate.a_component} -> {mate.b_component}"
    if not isinstance(actual, Mapping) or not isinstance(anchor, Mapping):
        return f"{label}: already derived; not checkable without both poses"
    try:
        demanded = solve_mate(
            *_mate_operands(mate, index),
            Pose(
                t=tuple(float(v) for v in anchor["translation_mm"]),
                q=tuple(float(v) for v in anchor["rotation_quat"]),
            ),
        )
        gap = math.dist(
            tuple(float(v) for v in actual["translation_mm"]),
            tuple(float(v) for v in demanded.t),
        )
    except Exception as exc:  # noqa: BLE001 - a check must not cost the placement
        return f"{label}: already derived; check failed {type(exc).__name__}"
    if gap <= DIAMETER_TOLERANCE_MM:
        return f"{label}: already derived; check satisfied within {gap:.3f} mm"
    return f"{label}: already derived; check violated by {gap:.1f} mm"




def _placement_keys(placed: Sequence[Any]) -> list[str]:
    """One distinct key per PIECE, in order, so each can hold its own pose.

    THREE PIECES SHARING ONE KEY COST A 17-PART ASSEMBLY ITS PLACEMENT. Run
    20260807-004534 of the unseen Geneva indexer, the first on the default gated path,
    built and published well and then lost the arrangement:

        17 parts, 17/17 geometry verified, 12/17 PUBLISHED
        placement unavailable: placement must cover every part exactly once;
          missing=['cover-mounting-socket-head-cap-screw']
          unexpected=['cover-mounting-socket-head-cap-screw-02',
                      'cover-mounting-socket-head-cap-screw-03',
                      'cover-mounting-socket-head-cap-screw-04']

    Three published pieces carry that identical key. `place_parts` builds coverage as
    `expected = {part["key"] for part in parts}` (spatial_placement.py:668), so the three
    collapse to one expected entry while the model -- correctly sensing that three bodies
    need three poses -- emits three distinguishable keys. Coverage cannot match on any
    attempt: one missing, three unexpected, forever.

    The collapse happens twice. `by_key = {item.key: item for item in placed}` maps the
    same three pieces onto one entry, so even a placement that satisfied coverage could be
    applied to only one of them.

    The model's instinct is the fix: suffix the repeats deterministically, first piece
    keeping its own name, so `parts_payload` and the reverse map agree piece by piece. The
    suffix form matches what the model already produced unprompted, which keeps this run's
    records comparable with the ones that failed.

    This does NOT hide the repetition -- `_distinct_part_keys` still reports it against the
    interference pairs, because two pieces indistinguishable in the plan is a real defect in
    its own right and not merely a crash to route around.
    """

    seen: dict[str, int] = {}
    keys: list[str] = []
    for item in placed:
        key = str(getattr(item, "key", ""))
        seen[key] = seen.get(key, 0) + 1
        keys.append(key if seen[key] == 1 else f"{key}-{seen[key]:02d}")
    return keys


def _distinct_part_keys(keys: Sequence[str]) -> tuple[list[str], list[str]]:
    """The keys to pair, and the keys that appeared more than once.

    ONE REPEATED KEY COST NINETEEN BUILT PARTS THEIR VERDICT. Run 10 of the unseen Geneva
    indexer, after the plan was finally told every part needs a joint:

        parts_without_declared_interface: 0 of 17
        declared part pairs:             14
        assembly_verification: not_attempted
          InvalidInterferencePair: pairs[10] repeats or self-pairs an exact body

    and the record shows 19 part records carrying 17 distinct keys, with
    'base-mounting-socket-head-cap-screws' three times. `itertools.combinations` over a list
    holding a key twice yields that key against ITSELF; the runner's
    `frozenset((body_a, body_b))` collapses to one element and it refuses, correctly -- a
    body cannot intersect itself and a runner that accepted the pair would report a
    meaningless overlap.

    REPORTED, NOT SILENTLY DEDUPED. Two pieces sharing a key are indistinguishable
    everywhere downstream: they cannot hold separate poses, cannot be told apart in an
    interference record, and cannot be mated independently. Swallowing that would hide a
    real defect behind a working verdict.

    Order is preserved, because pair order reaches a durable record and reordering makes two
    runs incomparable.
    """

    seen: set[str] = set()
    unique: list[str] = []
    repeated: list[str] = []
    for key in keys:
        if key in seen:
            if key not in repeated:
                repeated.append(key)
            continue
        seen.add(key)
        unique.append(key)
    return unique, sorted(repeated)


def _parts_without_declared_interface(
    part_keys: Sequence[str], interfaces: Sequence[Any]
) -> list[str]:
    """Parts the plan never joined to anything, counted rather than assumed away.

    `universal_prompt` instructs: "Add an interface node for each pair of parts that
    actually touch or transmit load or motion." Measured 2026-08-06 on the unseen Geneva
    indexer: the plan declared SIX interfaces across SEVENTEEN parts. A Geneva has no
    free-floating parts -- every one is a shaft in a bearing, a key in a keyway, a bolt
    through a plate, a circlip in a groove.

    IT DIRECTLY BOUNDS DERIVATION. A pose is derived only where a joint is DECLARED and both
    sides carry a measured feature of agreeing diameter. On that run, 6 declared interfaces
    gave 3 mates where all 28 possible pairs would have given 7. Every undeclared joint is a
    pose left as a model proposal, and 19 of that run's 20 overlaps were on "pairs never
    planned to touch".

    REPORTED, NOT REFUSED. A spare, a shim or a loose cover legitimately touches nothing, so
    a nonzero count is evidence about the plan rather than proof against it -- the same
    stance every other verdict here takes.
    """

    joined: set[str] = set()
    known = {str(key) for key in part_keys}
    for entry in interfaces or ():
        if not isinstance(entry, Mapping):
            continue
        ends = [str(entry.get("a") or ""), str(entry.get("b") or "")]
        joined.update(end for end in ends if end in known)
    return sorted(known - joined)


def _apply_derived_mates(
    poses: dict[str, dict[str, list[float]]],
    parts: Sequence[Mapping[str, Any]],
    interfaces: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, dict[str, list[float]]], list[str], list[str]]:
    """Replace a proposed pose with a derived one wherever a joint can be identified.

    Returns the poses, the parts DERIVED, and the mates that could NOT be applied with the
    reason for each. That third value exists because five mates were identified on the
    unseen Geneva indexer and one was applied, and the four that failed left no trace: this
    function swallowed them with a bare `except Exception: continue`. One bad joint must not
    cost the placement -- that part of the old comment is right -- but it does not follow
    that the joint should disappear. An anchor that was never posed is a SEQUENCING problem
    that ordering fixes; a solver that raised on the geometry is not, and nothing in the
    record could tell them apart.

    Every pose here is PROPOSED by a model and then measured for collisions. That loop
    works -- interference feedback removed 346 overlaps to 26 in one pass and 300 to 4 in
    another -- and then it stops. Run 7 converged with four wrist pins driven through four
    connecting rods and a third attempt bought nothing, because the correction those need
    is "align these two axes", a constraint rather than a nudge.

    Derivation was proven on retained geometry before this existed: eight cylinder liners
    into eight block bores, 8 of 8 distinct, no model call, the arithmetic checked by hand.
    The placement model has never arranged those correctly in nine runs.

    ANCHORED, NOT SOLVED. `solve_mate` places B from A's pose alone, so this needs no
    connected mate tree -- which matters, because a run declares 8 to 17 joints across 31
    designs and that graph is a forest. Each joint is applied against whatever pose the
    model already gave A.

    NARROW ON PURPOSE. Only a part whose joint could be identified by measured diameters
    moves; everything else keeps the proposed pose, and the interference sweep still
    measures all of them. A derived pose carries authority, so a joint that cannot be
    identified is left to the placer rather than guessed at.

    Never raises. This runs after a completed placement, where an exception would discard
    every verified part in the run -- which has happened three times tonight for smaller
    reasons.
    """

    try:
        from assembly_graph import solve_mate
        from assembly_graph.transform import Pose
        from design_planner.mate_derivation import derive_mates
        from design_state import Interface, Mate
    except Exception:  # noqa: BLE001 - derivation is an enrichment, never a gate
        return poses, [], []

    try:
        mates = derive_mates(parts, interfaces)
    except Exception:  # noqa: BLE001
        return poses, [], []

    updated = dict(poses)
    derived: list[str] = []
    skipped: list[str] = []
    # A FIXED-POINT LOOP, because a pose derived this pass must be able to anchor the next.
    #
    # A single walk made reachability depend on the order `derive_mates` happened to
    # return: a mate whose anchor is derived LATER in the same pass was recorded as "anchor
    # has no pose" and never revisited. Measured 2026-08-06, the unseen Geneva indexer's
    # declared graph is 7 components over 17 parts with the largest covering 11, so the
    # chains that exist are exactly what this has to walk.
    #
    # `solve_assembly` is not the answer here and I said it was, wrongly: it requires one
    # connected tree and raises "unplaceable components (no mate chain to root)" on a graph
    # like this one. The model still places the roots -- seven components need seven
    # anchors and no geometry says where a component sits relative to another. The chain
    # INSIDE a component is arithmetic; that is the part being taken from the proposal.
    #
    # Terminates because every pass either places a body -- and a body is placed at most
    # once -- or places none and stops. A declared cycle cannot spin.
    anchored: set[str] = set()
    pending = list(enumerate(mates))
    while pending:
        progressed = False
        deferred: list[tuple[int, Any]] = []
        for index, mate in pending:
            placed_before = len(derived)
            _apply_one_mate(
                mate, index, updated, derived, skipped, anchored, defer=deferred.append
            )
            if len(derived) != placed_before:
                progressed = True
        if not progressed:
            for index, mate in deferred:
                if len(skipped) < _MAX_SKIPPED_MATES:
                    skipped.append(
                        f"{mate.a_component} -> {mate.b_component}: anchor has no pose"
                    )
            break
        pending = deferred
    return updated, derived, skipped


def _apply_one_mate(mate, index, updated, derived, skipped, anchored, *, defer) -> None:
    """Place one mate, defer it, or check it -- exactly one of the three.

    ALREADY PLACED -> CHECK. `solve_assembly` says it in the message it raises: "extra
    mates must be checks, not placements". A part with two joints can honour one, and
    whether the surviving pose satisfies the other is a fact about geometry, not an
    absence. Solved as if it were a placement and compared against the pose the body has,
    within DIAMETER_TOLERANCE_MM -- the same 0.5 used to call two features the same size.

    NO ANCHOR YET -> DEFER. The caller passes over the deferred set again, so a pose
    derived this pass can anchor the next. Only when a whole pass places nothing does an
    unanchored mate become a recorded skip.

    OTHERWISE PLACE IT, once. Each applied mate writes `updated[b]`, so without the first
    check a part with two joints had its pose overwritten by whichever mate came last --
    measured on the Geneva star wheel, derived three times with two joints discarded in
    silence.
    """

    if mate.b_component in anchored:
        # A BODY THAT HAS ALREADY ANCHORED SOMETHING MUST NOT BE RE-DERIVED FROM IT.
        # Two joints declared both ways round -- a to b and b to a -- would otherwise
        # place b from a and then move a from b, destroying the root pose the model
        # chose and making the result depend on which direction was listed first.
        verdict = _extra_mate_verdict(mate, updated, index)
        if len(skipped) < _MAX_SKIPPED_MATES:
            skipped.append(verdict)
        return

    if mate.b_component in derived:
        verdict = _extra_mate_verdict(mate, updated, index)
        if len(skipped) < _MAX_SKIPPED_MATES:
            skipped.append(verdict)
        return

    anchor = updated.get(mate.a_component)
    if not isinstance(anchor, Mapping):
        defer((index, mate))
        return

    try:
        from assembly_graph import solve_mate
        from assembly_graph.transform import Pose

        joint, ifc_a, ifc_b = _mate_operands(mate, index)
        solved = solve_mate(
            joint,
            ifc_a,
            ifc_b,
            Pose(
                t=tuple(float(v) for v in anchor["translation_mm"]),
                q=tuple(float(v) for v in anchor["rotation_quat"]),
            ),
        )
    except Exception as exc:  # noqa: BLE001 - one bad joint must not cost the placement
        if len(skipped) < _MAX_SKIPPED_MATES:
            skipped.append(
                f"{mate.a_component} -> {mate.b_component}: "
                f"{type(exc).__name__}: {str(exc)[:120]}"
            )
        return

    updated[mate.b_component] = {
        "translation_mm": [float(v) for v in solved.t],
        "rotation_quat": [float(v) for v in solved.q],
    }
    derived.append(mate.b_component)
    anchored.add(mate.a_component)


def _declared_interface_record(interfaces: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The joints the decomposition declared, kept as edges rather than a count.

    THE COUNT ALONE CANNOT ANSWER THE QUESTION IT IS ASKED. Measured 2026-08-06 on a
    completed 207-piece V8: the artifact carried `interface_nodes: 10` and zero interface
    records. `solve_assembly` derives a pose by chaining transforms through a mate graph
    and RAISES on a disconnected graph, so whether a run's joints form a connected tree
    decides whether deriving poses is possible at all -- and with the edges dropped, no
    retained artifact can settle it.

    Deriving a mate from measured geometry is already proven: eight cylinder liners into
    eight block bores, 8 of 8 distinct, no model call. What was missing is knowing WHICH
    parts are joined, which the run has and did not write down.

    Zero declared joints is recorded explicitly rather than omitted. Silence would read as
    "not captured" when it means "nothing was declared", and those two lead to opposite
    conclusions about why an assembly could not be derived.

    Malformed entries are skipped rather than raised: this runs while writing the artifact
    of a finished run, and an exception here loses everything the run measured.
    """

    total = len(interfaces)
    edges: list[dict[str, Any]] = []
    for entry in interfaces:
        if not isinstance(entry, Mapping):
            continue
        left = str(entry.get("a") or "").strip()
        right = str(entry.get("b") or "").strip()
        if not left or not right:
            continue
        edges.append(
            {
                "a": left,
                "b": right,
                "name": str(entry.get("name") or "").strip(),
                "relationship": str(entry.get("relationship") or "unspecified").strip(),
            }
        )
    kept = edges[:_MAX_DECLARED_INTERFACES]
    record: dict[str, Any] = {
        "interface_count": total,
        "declared_interfaces": kept,
    }
    if len(edges) > len(kept):
        record["declared_interfaces_truncated"] = True
    return record


def _ordering_record(placement: Any) -> dict[str, Any]:
    """The ordering the placer proposed, and what was removed from it.

    THE DROP HAS TO LEAVE THE OBJECT TO BE A RECORD. `dropped_order_entries` was
    written by the validator and read by nothing: absent from this verdict, absent
    from every retained artifact. Its own comment claimed the drop was "recorded
    rather than silent", which described a state that was not the state -- and a
    message describing a state which is not the state is worse than no message.

    An order that quietly shrinks reads as an order the model got right.
    """

    return {
        "initially_installed": list(placement.initially_installed),
        "assembly_order": list(placement.assembly_order),
        "dropped_order_entries": list(
            getattr(placement, "dropped_order_entries", ()) or ()
        ),
        "dropped_initial_entries": list(
            getattr(placement, "dropped_initial_entries", ()) or ()
        ),
        # A part placed twice keeps its first pose. Recording it here is what makes that
        # safe: a silently deduplicated placement reads as one the model got right.
        "dropped_duplicate_entries": list(
            getattr(placement, "dropped_duplicate_entries", ()) or ()
        ),
    }

# RAISED FOR AN UNCAPPED RUN. 12 was a prompt-size bound, not a truth bound: on a 346-pair
# placement the placer was told about 12 and had to infer the rest from a count. This is
# INPUT to the placer, not output it must reproduce, so growing it does not make the
# response harder to keep exact -- which is what made the per-part mating suffix fail.
_MAX_FEEDBACK_PAIRS = 240
_MAX_FEEDBACK_CHARACTERS = 3600


def _feedback_line(item) -> str:
    """One measured overlap, rendered. Named so the bound can measure what it bounds."""

    return (
        f"  {' and '.join(str(key) for key in (item.get('pair') or []))} "
        f"share {float(item.get('common_volume_mm3') or 0.0):g} mm^3"
    )
# RAISED FROM 2, BECAUSE THE REASON FOR 2 IS NOT AVAILABLE ON THIS PATH.
#
# The docstring below bounds this at two attempts and says why: "this is a model proposing
# poses, not a solver converging on them -- assembly_graph/mates.py:98-131 solve_assembly
# is the real answer and is wired on the controller path, not here". That argues for a
# solver rather than for the number two, and the solver cannot be called from here:
# `solve_assembly` chains transforms through a mate graph and needs `Mate` objects naming
# geometric interface FRAMES, while this path has decomposition interfaces -- a name, two
# part keys and a relationship word -- and no frames at all.
#
# Measured 2026-08-06 on the V8 that first reached an assembly verdict: one re-placement
# carrying measured interference took the overlaps from 346 to 26, removing 92% of them.
# The loop then stopped with the bound, not with the improvement.
#
# Raising it is safe rather than hopeful. `_overlap_count` makes the loop monotone: a
# retry is adopted only when the count strictly decreases, a worse attempt leaves the
# verdict already in hand, and `not_attempted` is ranked infinitely worse than any real
# measurement. An extra attempt therefore cannot worsen the reported verdict; it costs one
# placement call and one interference sweep.
#
# UNMEASURED: whether attempt three helps. 346 -> 26 is one data point on one assembly.
_MAX_PLACEMENT_ATTEMPTS = 12


def _placed_and_measured(
    request: str,
    outcomes: Sequence[PartOutcome],
    interfaces: Sequence[Mapping[str, str]],
    *,
    model: Any,
) -> dict[str, Any]:
    """Place, measure, and if the parts interpenetrate, place again knowing that.

    THE MEASUREMENT WAS TAKEN AND THE PLACER WAS NEVER TOLD.

    Measured 2026-08-05 on a bolted flange joint: 8 parts, 28 pairs, 14 sharing solid volume,
    worst 11309.7 mm^3 -- and 11 of those 14 were pairs never planned to touch, while only one
    axis in the whole assembly was assumed. The dimensions were right. The poses were not, and
    the run measured that exactly and then stopped.

    The part lane already closes this loop: vision renders, inspects, and feeds the defect back
    to the author until the views confirm it. Placement had no such return path.

    Re-placing is cheap in the way that matters. Every part is already authored and verified;
    only the poses change, so a retry costs one placement call and one interference measurement
    and regenerates no CAD.

    Bounded at 12 draws by `_MAX_PLACEMENT_ATTEMPTS`, and in practice ended earlier by the
    first draw that fails to beat the verdict in hand. This docstring said "bounded at two
    attempts" long after the constant became 12, which is a message describing a state that
    is not the state, in the function whose own comments say to log the branch actually
    taken.

    This is a model proposing poses, not a solver converging on them --
    `assembly_graph/mates.py:98-131 solve_assembly` is the real answer and is wired on the
    controller path, not here. A bounded redraw buys the easy correction without pretending
    an unbounded retry loop is a substitute for deriving the pose.

    The BETTER verdict wins. A retry that makes things worse must not be adopted, and a retry
    that raises must not destroy the verdict already in hand.
    """

    verdict = verify_assembly(request, outcomes, interfaces, model=model)
    first_overlap_count = _overlap_count(verdict)
    attempts = 1
    for _attempt in range(_MAX_PLACEMENT_ATTEMPTS - 1):
        if verdict.get("assembly_verification") != "verified_wrong":
            return verdict
        feedback = _placement_feedback(verdict.get("interfering_pairs") or ())
        # THE ARITHMETIC, ALONGSIDE THE VOLUMES.
        #
        # All eleven overlaps in the V8 run 20260807-025423 were instances of one design
        # laid at a pitch smaller than that design's own span, and the placer -- given only
        # the overlap volumes -- did not converge in two attempts. A volume does not say
        # which way to move anything; the inequality names the axis, the spacing and the
        # span it has to clear.
        applied = verdict.get("applied_poses") or {}
        conflicts = _pitch_conflicts(outcomes, applied)
        if conflicts:
            feedback = (
                f"{feedback}\n\nSPACING THAT CANNOT WORK, measured from the poses you "
                f"gave and the parts as built:\n" + "\n".join(conflicts)
            ).strip()
        # HOW FAR, AND ON WHICH AXIS. The volume above says two bodies clash; it does not
        # say which way to move either one, so every correction the model makes is a guess.
        # Measured on the Geneva indexer 20260807-042950: 12 overlapping pairs, 7 of them on
        # joints DECLARED to touch, and the retry did not converge on volumes alone.
        relief = _overlap_relief(outcomes, applied, verdict.get("interfering_pairs") or ())
        if relief:
            feedback = (
                f"{feedback}\n\nHOW FAR EACH CLASH IS, measured on the boxes as placed. A "
                f"declared contact means zero shared volume, not shared volume:\n"
                + "\n".join(relief)
            ).strip()
        # AND THE JOINTS THAT NEVER CLOSED. A declared joint is wrong in both directions,
        # and until this the placer only ever heard about the overlapping half.
        # `interface_contact_verification` is not_verifiable in 15 of 19 retained runs
        # because some declared interface measured as separated -- two Geneva pairs at
        # 50.00 mm, one at 3.17.
        shortfall = _contact_shortfall(verdict.get("pair_gaps_mm") or (), interfaces)
        if shortfall:
            feedback = (
                f"{feedback}\n\nJOINTS THE PLAN DECLARED THAT YOUR PLACEMENT LEFT OPEN:\n"
                + "\n".join(shortfall)
            ).strip()
        if not feedback:
            return verdict
        try:
            retry = verify_assembly(
                request, outcomes, interfaces, model=model, feedback=feedback
            )
        except Exception:  # noqa: BLE001 - a failed retry keeps the verdict already measured
            return verdict
        # LOG THE BRANCH ACTUALLY TAKEN.
        #
        # Measured on the flange re-run: four placement model calls proved a retry had fired,
        # and the artifact recorded only the final verdict, so nobody could tell whether
        # re-placing helped or which attempt produced the number. A verdict that hides how it
        # was reached cannot be audited, and the count alone invited exactly the wrong
        # conclusion.
        #
        # Emitted ONLY when a retry actually ran. Content addressing is load-bearing here and
        # an always-present key would re-identify every stored assembly artifact.
        # THE ATTEMPT COUNT AND THE STARTING OVERLAP ARE BOTH FACTS, SO REPORT BOTH.
        #
        # This emitted a literal `2` and re-derived `before` on every pass. Both were
        # true only while the bound was two: with more attempts the artifact would have
        # claimed two however many ran, and `placement_overlaps_before_retry` would have
        # recorded the LAST attempt's starting point, making a 346-to-26 correction read
        # as whatever the final step happened to buy.
        #
        # That is a message describing a state which is not the state, inside the block
        # whose own comment says to log the branch actually taken.
        before = _overlap_count(verdict)
        improved = _overlap_count(retry) < before
        if improved:
            verdict = retry
        attempts += 1
        verdict = {
            **verdict,
            "placement_attempts": attempts,
            "placement_overlaps_before_retry": first_overlap_count,
        }
        # A retry that did not improve will not improve on the next identical question.
        #
        # RECORD WHAT THE REJECTED DRAW MEASURED, though, because nothing did. Across all 18
        # retained runs, a draw discarded for being worse leaves no trace: the comparison
        # happens in memory and only the surviving verdict is written. Eight of those runs
        # ended with their overlap count unchanged after exactly one retry, and there is no
        # way to tell from the artifact whether the rejected draw missed by one pair or by
        # two hundred.
        #
        # That absence is why the obvious question -- is a losing draw evidence about the
        # question, or one unlucky sample of a sampled placer -- cannot be answered from the
        # runs already on disk. Under this early return a loss always ends the run, so "loss
        # then win" is not merely absent from the record, it is unobservable by construction.
        # Recording the rejected count costs nothing and makes the next runs able to answer it.
        if not improved:
            verdict = {**verdict, "placement_rejected_overlaps": _overlap_count(retry)}
            return verdict
    return verdict


def _overlap_count(verdict: Mapping[str, Any]) -> int:
    """How many pairs shared volume. A verdict that measured nothing is not an improvement."""

    if verdict.get("assembly_verification") == "verified_correct":
        return 0
    if verdict.get("assembly_verification") != "verified_wrong":
        # `not_attempted` measured nothing, so it can never beat a real measurement.
        return 1 << 30
    total = verdict.get("interfering_pairs_total")
    if isinstance(total, int):
        return total
    return len(verdict.get("interfering_pairs") or ())


def _placement_feedback(colliding: Sequence[Mapping[str, Any]]) -> str:
    """Turn measured overlaps into something the placer can act on.

    The overlaps are measured exactly and then nothing is done with them. A bolted flange
    joint measured on 2026-08-05 shared solid volume in 14 of 28 pairs, and 11 of those 14
    were pairs never planned to touch, while only one axis in the whole assembly was assumed.
    Dimensions were not the problem; the poses were, and the placer was never told.

    Ordered worst first and bounded. A large assembly can interfere in hundreds of pairs, and
    an unbounded prompt appendix is an unbounded artifact. When the cap drops pairs it says so,
    because a cap that does not announce itself reads as a discrepancy.
    """

    if not colliding:
        return ""
    ordered = sorted(
        colliding,
        key=lambda item: float(item.get("common_volume_mm3") or 0.0),
        reverse=True,
    )
    # BOUNDED IN CHARACTERS, WHICH IS THE THING THAT IS ACTUALLY SCARCE.
    #
    # The bound used to be written twice, in two units: `_MAX_FEEDBACK_PAIRS` here and a
    # 4000-character assertion in the test. The pair cap was raised 12 -> 60 -> 240 and the
    # character bound never moved, so the two drifted until 240 pairs produced 9535
    # characters against a stated maximum of 4000. Two copies of one fact, which is this
    # repository's most-found bug.
    #
    # The prompt appendix is measured in characters, so that is where the bound belongs. The
    # pair cap stays as a cheap upper guard, and whichever binds first wins.
    shown = ordered[:_MAX_FEEDBACK_PAIRS]
    while len(shown) > 1 and sum(len(_feedback_line(item)) for item in shown) > _MAX_FEEDBACK_CHARACTERS:
        shown = shown[:-1]
    lines = [_feedback_line(item) for item in shown]
    dropped = len(ordered) - len(shown)
    tail = (
        f"\n  ...and {dropped} more overlapping pairs, {len(ordered)} in total"
        if dropped
        else ""
    )
    return (
        "MEASURED INTERFERENCE from the previous placement. These parts occupy the same "
        "space in the frame you gave them, worst first:\n" + "\n".join(lines) + tail
    )


def _normalized_pair(pair) -> frozenset[str]:
    """A pair identity that survives the `cmp-` prefix and either ordering.

    Measured pair ids carry a `cmp-` prefix that the planned interface list does not, and a
    pair is unordered. A join that misses either reports every planned overlap as accidental,
    which is the silent-wrong-answer form of this defect rather than the missing-answer form.
    """

    return frozenset(
        str(key)[4:] if str(key).startswith("cmp-") else str(key) for key in pair
    )


_MAX_NAMED_PAIR_CHARACTERS = 1_000


def _join_named_pairs(names: Sequence[str]) -> str:
    """Name as many pairs as the record can carry, whole, and say how many it withheld.

    101 DECLARED JOINTS FAILED TO CLOSE AND THE RECORD NAMED THREE. Measured on the v8 run
    20260807-025423, where `interface_contact_verification_reason` is stored at exactly 300
    characters and ends mid-token:

        ... is stated to judge it by: cmp-connecting-rod-2-cmp-connecting-rod-bearing-shell-2,
        cmp-connecting-rod-2-cmp-node-5d5949e4e73d4e8f-01,
        cmp-connecting-rod-3-cmp-connecting-rod-bearing-shell-2, cmp-conne

    Three names survive of 101, and the fourth is cut in half. `", ".join(...)` followed by a
    `[:300]` slice lands wherever it lands.

    This is the same defect `_join_refusal_clauses` was written for, one field over, and the
    argument is the same: the goal says a claim is either proven or "explicitly refused for a
    stated reason", and a reason cut mid-word states less than it knows. A reader cannot tell
    a truncated list from a list that only had three entries, and here the difference is 3
    against 101.

    Kept as its own function rather than folded into `_join_refusal_clauses`. That one joins
    prose clauses with " -- " and counts "reasons"; this joins identifiers with ", " and
    counts "pairs". Duplicating a few lines of simple code is cheap; what must never be
    duplicated is the bound itself, and each of the two states its own once.
    """

    kept: list[str] = []
    spent = 0
    for name in names:
        spent += len(str(name)) + 2
        if kept and spent > _MAX_NAMED_PAIR_CHARACTERS:
            break
        kept.append(str(name))
    dropped = len(names) - len(kept)
    joined = ", ".join(kept)
    if dropped:
        return f"{joined}, and {dropped} more pairs not shown"
    return joined


def _contact_shortfall(
    pair_gaps: Sequence[Mapping[str, Any]],
    interfaces: Sequence[Mapping[str, str]],
) -> list[str]:
    """Declared joints the placement left floating, and by how far.

    THE OTHER HALF OF A PROBLEM ONLY ONE SIDE OF WHICH WAS BUILT. `_overlap_relief` tells the
    placer how far to move two bodies APART when they interpenetrate. Nothing told it how far
    to bring two TOGETHER when the plan declared they touch and the measurement says they
    float, so a declared joint could be wrong in either direction and the placer only ever
    heard about one.

    `interface_contact_verification` is `not_verifiable` in 15 of 19 retained runs, always for
    the same stated reason -- "a declared interface measured as separated, so the mate was not
    shown to happen and no intended gap is stated to judge it by". Declared joints do reach
    contact when the placement is good: 27 `planned_zero_distance_contact` in one v8 run, 7 in
    a Geneva. What costs the verdict is the rest, and in that Geneva two declared pairs sat
    50.00 mm apart and one 3.17 mm.

    Only DECLARED pairs count. Most pairs in an assembly are separated and should be, so the
    join against the planned list is load-bearing; `_normalized_pair` carries it, because the
    measured ids wear a `cmp-` prefix the planned list does not and a pair is unordered.

    The measured gap is reported and no intended one is invented. The verdict's own wording is
    that no intended gap "is stated to judge it by", and manufacturing that number here would
    fabricate exactly what the verdict is honest about lacking.
    """

    declared = {
        _normalized_pair((item.get("a"), item.get("b"))) for item in interfaces
    }
    lines: list[str] = []
    for entry in pair_gaps:
        if str(entry.get("classification")) != "separated":
            continue
        if _normalized_pair((entry.get("a"), entry.get("b"))) not in declared:
            continue
        gap = _finite_nonnegative(entry.get("minimum_distance_mm"))
        if gap is None or gap <= 0.0:
            continue
        lines.append(
            f"  {entry.get('a')} and {entry.get('b')} are declared to touch but measure "
            f"{gap:g} mm apart; a declared contact has to close that gap, and no intended "
            f"clearance was stated to judge it by"
        )
    return lines


def _overlap_split(
    colliding: Sequence[Mapping[str, Any]],
    planned: Sequence[Sequence[str]],
) -> tuple[int, int]:
    """How many overlaps were on a PLANNED interface, and how many were not."""

    wanted = {_normalized_pair(pair) for pair in planned}
    on_plan = sum(
        1
        for item in colliding
        if _normalized_pair(item.get("pair") or ()) in wanted
    )
    return on_plan, len(colliding) - on_plan


def _axial_assumption_record(derived_parts: Sequence[str]) -> dict[str, str]:
    """State that a derived pose's axial position was assumed, wherever one was derived.

    ONE OF THE THREE AXES IS A DEFAULT AND THE RECORD READ LIKE MEASUREMENT.
    `solve_mate`'s concentric branch "does NOT constrain the axial offset" and reads
    `axial_offset_mm` from the mate's params, defaulting to 0. `_mate_operands` builds its
    Mate with no params at all, and `axial_offset_mm` occurs nowhere outside
    `assembly-graph`, so every derived pose this system has produced seats B's feature
    centre on A's along the axis -- a shaft centred in its bore whether or not that is where
    it belongs.

    The goal is why it is stated rather than left implicit. A pose is a claim about where a
    part sits; two of its axes are solved from measured features and the third was assumed,
    and a reader auditing `poses_derived_from_mates` was told those parts were derived
    without being told a third of each placement was a default.

    ONE FUNCTION, USED AT EVERY SITE THAT REPORTS A DERIVED POSE. `poses_derived_from_mates`
    itself was once written on two failure branches only, so a successful placement omitted
    it and a reader could not tell "none derived" from "not recorded" -- the comment above
    that field still carries the measurement. Four sites report it now, and a statement
    added to one of them would rebuild exactly that defect.

    It states the assumption and invents no value: seating needs feature extents the
    projection drops, and flush-versus-centred is an intent question geometry cannot answer.
    """

    if not derived_parts:
        return {}
    return {
        "derived_pose_axial_position": (
            "assumed: a concentric mate fixes both axes across the joint and leaves the "
            "axial position free, and no axial offset is measured, so each derived part "
            "is seated with its feature centre on its anchor's"
        )
    }


def _collision_verdict(
    colliding: Sequence[Mapping[str, Any]],
    *,
    pairs: int,
    derived_parts: Sequence[str] = (),
    skipped_mates: Sequence[str] = (),
    unjoined_parts: Sequence[str] = (),
    repeated_keys: Sequence[str] = (),
    planned: Sequence[Sequence[str]],
    stated_interference_fits: int = 0,
) -> dict[str, Any]:
    """The collision half of the verdict, with the two defects named apart.

    TWO PARTS MEANT TO MEET AND TWO PARTS DRIVEN THROUGH EACH OTHER ARE DIFFERENT DEFECTS.

    This function's own contract has said so since `planned_interface_pairs` was recorded: a
    colliding pair sharing a planned interface cannot meet cleanly AS DIMENSIONED, while a
    colliding pair with no interface means the POSES put them through each other. The list was
    written on every verdict and read by nobody -- a search outside tests found only the
    builder, the docstring and the writer.

    Measured on the retained bolted flange joint: 14 overlaps of 28 pairs, 3 on a planned
    interface and 11 not, reported as the single figure "14 of 28". Eleven placement failures
    and three dimension failures, indistinguishable to the reader.

    This NAMES the split; it does not excuse it. Ordinary planned penetration remains
    ``verified_wrong``. A stated interference fit remains ``not_attempted`` because this path
    carries no measured feature limits that could prove the overlap intentional and in tolerance.

    The counts are emitted as fields as well as prose, so a reader never has to join two lists
    by hand, and only when there ARE overlaps, because content addressing is load-bearing and
    an always-present key would re-identify every stored assembly artifact.
    """

    shown, total, truncated = _bounded_interfering_pairs(colliding)
    if not colliding:
        return {
            "assembly_verification": "verified_correct",
            "assembly_verification_reason": (
                f"all {pairs} pairs measured in one frame; none share any volume"
            ),
            "pairs_measured": pairs,
            "interfering_pairs": shown,
            # A DERIVED POSE AND A PROPOSED ONE ARE DIFFERENT CLAIMS. One is arithmetic
            # from measured geometry, the other is a model's proposal that interference
            # then grades, and a verdict that cannot tell them apart cannot say whether
            # placement needs better mates or better proposals.
            #
            # This field was written on two failure branches only, so the verdict a
            # successful placement produces omitted it. Measured 2026-08-06: the Geneva
            # record read `poses_derived_from_mates: None` and I read that as "none
            # derived". Reconstructing the run's own inputs afterwards produced two mates.
            # An absent key and an empty list are different claims and only one of them
            # was ever available to a reader.
            "poses_derived_from_mates": sorted(derived_parts),
            **_axial_assumption_record(derived_parts),
            **({"mates_not_applied": list(skipped_mates)} if skipped_mates else {}),
            **(
                {"parts_without_declared_interface": list(unjoined_parts)}
                if unjoined_parts
                else {}
            ),
            **({"repeated_part_keys": list(repeated_keys)} if repeated_keys else {}),
        }
    on_plan, off_plan = _overlap_split(colliding, planned)
    stated_interference_fits = min(max(stated_interference_fits, 0), on_plan)
    planned_penetrations = on_plan - stated_interference_fits
    worst = max(item["common_volume_mm3"] for item in colliding)
    unresolved_only = stated_interference_fits == len(colliding)
    if unresolved_only:
        status = "not_attempted"
        reason = (
            f"{stated_interference_fits} stated interference fit pair(s) share measured "
            "solid volume, but measured fit limits are absent; overlap is not excused"
        )
    else:
        status = "verified_wrong"
        reason = (
            f"{len(colliding)} of {pairs} measured pairs share solid volume "
            f"(worst {worst:g} mm^3); {planned_penetrations} planned penetration, "
            f"{stated_interference_fits} stated interference fit without measured limits, "
            f"{off_plan} on pairs never planned to touch"
        )
    return {
        "assembly_verification": status,
        "assembly_verification_reason": reason,
        "pairs_measured": pairs,
        "interfering_pairs": shown,
        "interfering_pairs_planned": on_plan,
        "interfering_pairs_unplanned": off_plan,
        "interfering_pairs_stated_interference_fit": stated_interference_fits,
        # Same reason as the clean branch above: a reader must be able to tell a derived
        # pose from a guessed one, and this is the verdict a wrong assembly produces --
        # the exact case where the distinction decides what to fix next.
        "poses_derived_from_mates": sorted(derived_parts),
        **_axial_assumption_record(derived_parts),
        # WHY THE OTHER JOINTS DID NOT APPLY. Five mates were identified on the unseen
        # Geneva indexer and one was applied; the four that failed left no trace at all.
        # Only present when something was skipped -- content addressing is load-bearing
        # and an always-present key re-identifies every stored assembly.
        **({"mates_not_applied": list(skipped_mates)} if skipped_mates else {}),
        # The plan's own completeness, against its own instruction to declare an interface
        # for every pair that touches. Six were declared for seventeen parts on the run
        # this was written for, and every undeclared joint is a pose left as a proposal.
        **(
            {"parts_without_declared_interface": list(unjoined_parts)}
            if unjoined_parts
            else {}
        ),
        # Two pieces sharing a key are indistinguishable everywhere downstream -- they
        # cannot hold separate poses or be told apart in an interference record. Deduping
        # silently would hide that behind a working verdict.
        **({"repeated_part_keys": list(repeated_keys)} if repeated_keys else {}),
        **({"interfering_pairs_total": total} if truncated else {}),
    }


def _assembly_succeeded(outcome: Any) -> bool:
    """Did this run produce all parts with clear final poses and a certified insertion order?

    THE INTERFERENCE VERDICT IS MEASURED, AND UNTIL THIS FUNCTION EXISTED NOTHING READ IT.

    A search for `assembly_verification` outside this module returned 27 matches, all inside
    this module: it was measured, printed, serialised, and consumed nowhere. The exit code asked
    only whether every part was authored. This function is now that consumer, and the CLI
    returns on it. `apps/api/api/main.py` is the other caller and reads it too. Measured on a
    retained run,
    `bench-fleet-20260803/robot-arm/a-two-axis-robot-arm-with-20260802-171909/assembly.json`:
    9 of 9 parts published, `parts_not_published: 0`, every part `pass`, and
    `assembly_verification: verified_wrong` with 1 of 36 pairs sharing 92858.4 mm^3. Every part
    published, the assembly is wrong, and the run reported success.

    This is not a metrology gap. `interference.py:280-301` unions exact BREP common volumes from
    hash-frozen STEP bodies in a contained subprocess. The number was right; nothing acted on it.

    The three verdicts stay distinct because they mean different things:

        verified_correct   every pair measured, none share volume     -> success
        verified_wrong     a pair was measured and they DO interfere  -> not success
        not_attempted      something upstream was missing             -> not success

    `not_attempted` is deliberately not a soft pass: reporting "no interference found" when no
    interference test ran is the false green this layer exists to prevent. A clean final pose is
    also not an insertion proof, so multi-part success requires `assemblability_verification`
    to be `verified_correct`.

    A verdict is REQUIRED only when one could exist. `_verify_assembly` runs at two or more
    geometry-verified parts, so a single-part assembly has nothing to interfere with and must
    not be refused for a missing verdict it can never have.
    """

    if not outcome.part_count or outcome.authored != outcome.part_count:
        # A partial set is a partial result. This rule predates the verdict and survives it.
        return False
    if outcome.part_count < 2:
        return True
    verdict = outcome.assembly_verdict or {}
    return (
        verdict.get("assembly_verification") == "verified_correct"
        and verdict.get("assemblability_verification") == "verified_correct"
        # A declared interface that never mated is not a working assembly. This
        # reads `not_required` as satisfied, because a single-part run and a plan
        # with no declared interface both have nothing to hold geometry against.
        and verdict.get("interface_contact_verification", "not_required")
        in {"verified_correct", "not_required"}
    )


def _geometry_verdict(report: Any) -> tuple[bool, list[str]]:
    """Read whether the produced solid was MEASURED correct, ignoring publication.

    These are different questions and the codebase is right to separate them. A
    part can have a measured-exact envelope, a valid STEP and a watertight STL, and
    still be refused publication because a clause of its brief is not decidable
    from geometry -- "Desktop top panel" decomposes to `desktop`/`top`/`panel`, and
    nothing about a 1400x700x25 box proves it is a desktop.

    So geometry verification is recorded on its own. It is NOT publication and is
    never reported as such: `ok` continues to mean published.
    """

    if not isinstance(report, Mapping):
        return False, []
    passed: list[str] = []
    for check in report.get("measured_checks") or ():
        if not isinstance(check, Mapping):
            continue
        if str(check.get("status")) in {"pass", "verified_correct"}:
            passed.append(str(check.get("check_id")))
    # Both must be present. An envelope match without artifact integrity is a
    # number measured on geometry that may not be a valid solid.
    required = {"overall_envelope", "artifact_integrity"}
    return required <= set(passed), sorted(passed)



def _model_cost_by_purpose(usage: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    """Split one part's model spend by the `purpose` each usage record declares.

    Extracted so it can be tested against real usage shapes. Inline, it sat inside a
    several-hundred-line authoring function and the only way to reach it was to author a
    part, so a test could assert the aggregation and never touch the split -- which is a
    test that cannot fail on the code it exists to protect.

    A record with no purpose is counted in `cost_usd` and omitted here rather than filed
    under a placeholder: inventing a bucket name would put spend under a lane that did not
    incur it, which is the exact defect this split exists to correct.
    """

    totals: dict[str, float] = {}
    for item in usage:
        if not isinstance(item, Mapping):
            continue
        amount = item.get("usd")
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            continue
        purpose = str(item.get("purpose") or "").strip()
        if not purpose:
            continue
        totals[purpose] = totals.get(purpose, 0.0) + float(amount)
    return totals


@dataclass
class PartOutcome:
    """One part's result.

    `ok` means PUBLISHED, nothing weaker. `geometry_verified` is the separate,
    weaker fact that the produced solid measured correct -- kept distinct because
    conflating them is exactly the false-green this project exists to prevent.
    """

    key: str
    name: str
    brief: str
    ok: bool = False
    detail: str = ""
    cost_usd: float = 0.0
    # The same spend, split by the `purpose` each ModelUsage record already declares.
    # Empty means no purposes were recorded, not that the part spent nothing.
    cost_by_purpose: dict[str, float] = field(default_factory=dict)
    seconds: float = 0.0
    solid_count: int | None = None
    bbox_mm: tuple[float, float, float] | None = None
    # The measured box's minimum corner in the part's own coordinates. Needed to
    # resolve a placement datum: "at z = 715" means one thing for a minimum corner and
    # another for a centroid, and the difference is half the part.
    bbox_min_mm: tuple[float, float, float] | None = None
    step_path: str | None = None
    # What the executor's own gate concluded. Distinct from `ok` (a solid exists) and
    # from `geometry_verified` (the shape was measured correct).
    publication_status: str = ""
    # Geometry retained for a part that did NOT publish, so a refusal can be inspected.
    refused_artifact: str | None = None
    stl_path: str | None = None
    verification_status: str | None = None
    # The envelope this part was ASKED for, and which of its axes were assumed
    # rather than determined by the brief. Kept next to the measured bbox so the
    # two can be compared without conflating "what we asked for" with "what we
    # got".
    envelope_mm: tuple[float, float, float] | None = None
    assumed_axes: list[str] = field(default_factory=list)
    allocation: dict[str, Any] | None = None
    geometry_verified: bool = False
    passed_checks: list[str] = field(default_factory=list)
    # Why the publication gate declined to certify, in its own words. A part can
    # measure correct on every check and still be downgraded, and until this was
    # carried the reason was computed inside the executor and thrown away.
    publication_limitations: list[str] = field(default_factory=list)
    # The quantitative claim classes the coverage classifier could not settle.
    # These are what force PRELIMINARY, so they are the actionable half.
    coverage_classes: list[str] = field(default_factory=list)
    # THE MEASURED AXES THIS PART CAN MATE ON: axis, centre and diameter per feature.
    #
    # A bounding box cannot say which way a part faces. Measured on V8 run 7: after
    # interference feedback removed 98.7% of overlaps, all four survivors were a wrist
    # pin driven through a connecting rod, because the rod's bore runs along Y and the
    # pin along Z and nothing told the placer either fact.
    mating_features: list[dict[str, Any]] = field(default_factory=list)
    # THE KEY OF THE PIECE THIS ONE WAS COPIED FROM, when it was copied.
    #
    # Five main bearing caps are five copies of one authored solid, not five
    # authored solids. None means this piece was actually built; a key means the
    # geometry came from that piece and the spend is reported there, not here.
    # Unlabelled copies would read as five independent confirmations of a shape
    # that was only ever verified once.
    authored_from: str | None = None


@dataclass
class AssemblyOutcome:
    request: str
    part_count: int = 0
    interface_count: int = 0
    # THE JOINTS THEMSELVES, not only how many. Whether they form a connected tree is what
    # decides if `solve_assembly` can derive poses at all, and a count cannot answer it.
    declared_interfaces: list[dict[str, Any]] = field(default_factory=list)
    parts: list[PartOutcome] = field(default_factory=list)
    planning_seconds: float = 0.0
    graph_authored_by_model: bool = False
    parts_with_assumptions: int = 0
    # Set only when the interference sweep actually ran. None means nothing was
    # measured, and `as_json` reports `not_attempted` rather than inventing a pass.
    assembly_verdict: dict[str, Any] | None = None
    # The blocking conflicts the planner recorded, when it recorded any. Empty means
    # the planner raised none, not that nobody looked.
    planner_conflicts: tuple[dict[str, str], ...] = ()
    # WHY THIS RUN STOPPED, when it stopped before authoring.
    #
    # Measured 2026-08-05: allocation failed four times on one gearbox run and the run
    # correctly refused to author, but the reason went only to stdout. The retained
    # artifact said "parts are authored and verified individually; no common frame, fit
    # resolution, or interference check was performed" -- describing a state that was not
    # the state, since nothing was authored at all. Read cold, the artifact says the
    # change under test destroyed publication; the truth was four allocation attempts that
    # never reached a part.
    #
    # None means the run did not terminate early, NOT that nobody recorded why.
    terminal_refusal: dict[str, str] | None = None

    @property
    def authored(self) -> int:
        """Parts that PUBLISHED. The strict count."""

        return sum(1 for part in self.parts if part.ok)

    @property
    def geometry_verified(self) -> int:
        """Parts whose solid measured correct, published or not."""

        return sum(1 for part in self.parts if part.geometry_verified)

    def as_json(self) -> dict[str, Any]:
        def status_counts(values: Sequence[str | None]) -> dict[str, int]:
            counts: dict[str, int] = {}
            for value in values:
                status = value if value else "missing"
                counts[status] = counts.get(status, 0) + 1
            return dict(sorted(counts.items()))

        # Emitted only when purposes were actually recorded. Content addressing is
        # load-bearing and an always-present key would re-identify every stored
        # assembly artifact.
        cost_by_purpose: dict[str, float] = {}
        for part in self.parts:
            for purpose, amount in (part.cost_by_purpose or {}).items():
                cost_by_purpose[purpose] = round(
                    cost_by_purpose.get(purpose, 0.0) + float(amount), 6
                )

        missing_parts = max(self.part_count - len(self.parts), 0)
        publication_statuses = [part.publication_status for part in self.parts]
        verification_statuses = [part.verification_status for part in self.parts]
        publication_statuses.extend([None] * missing_parts)
        verification_statuses.extend([None] * missing_parts)
        # Emitted only when a run actually refused. Content addressing is load-bearing
        # and an always-present key would re-identify every stored assembly artifact.
        refusal: dict[str, dict[str, str]] = {}
        if self.terminal_refusal:
            refusal = {
                "terminal_refusal": {
                    "stage": str(self.terminal_refusal.get("stage", ""))[:200],
                    # Bounded: a provider message must not become an unbounded field.
                    "reason": str(self.terminal_refusal.get("reason", ""))[:1000],
                }
            }
        return {
            **refusal,
            "schema_version": "lattice.make-assembly/1",
            "request": self.request,
            "graph_authored_by_model": self.graph_authored_by_model,
            "planning_seconds": round(self.planning_seconds, 2),
            "part_nodes": self.part_count,
            "interface_nodes": self.interface_count,
            **_declared_interface_record(self.declared_interfaces),
            "parts_published": self.authored,
            "publication_status_counts": status_counts(publication_statuses),
            "verification_status_counts": status_counts(verification_statuses),
            # Reported separately and never summed with the above. A part can have
            # a measured-exact envelope, a valid STEP and a watertight STL and
            # still be refused publication because a clause of its brief is not
            # decidable from geometry.
            "parts_geometry_verified": self.geometry_verified,
            # NOT "failed": a part with verified geometry that was refused
            # publication has not failed, and calling it a failure is as wrong as
            # calling it a success.
            "parts_not_published": self.part_count - self.authored,
            "parts_no_solid": self.part_count - self.geometry_verified,
            "parts_with_assumed_dimensions": self.parts_with_assumptions,
            # Present only when the planner refused the request before any part was
            # attempted. A reader must be able to tell "nothing was built because the
            # request contradicts itself" from "nothing was built because everything
            # failed", and those are the same zero without this.
            **(
                {"planner_blocking_conflicts": list(self.planner_conflicts)}
                if self.planner_conflicts
                else {}
            ),
            "total_cost_usd": round(sum(p.cost_usd for p in self.parts), 4),
            # THIS FIELD IS NOT THE TOTAL, AND ITS NAME SAYS OTHERWISE.
            #
            # A part's `cost_usd` is summed from receipts priced against THAT PART, so the
            # run-level calls -- planning, allocation, placement -- are absent by
            # construction. Measured across the 38 retained runs that carry parts, against
            # the router's own `model-calls-v1.jsonl` in the same directory:
            #
            #     sum of total_cost_usd over all runs      $33.93
            #     sum of the ledger over the same runs     $27.35   817 calls, no part
            #
            # and five runs report $0.0000 having demonstrably spent money -- 191717 at
            # $0.7256, 193814 at $0.4778, and the three single-bolt runs at $0.21 to $0.29.
            # A reader auditing one of those concludes nothing was spent.
            #
            # The NUMBER is right: it is exactly the per-part cost and it is useful. The
            # claim of completeness is what is false, which is the same defect as a derived
            # pose presenting an assumed axis like a measured one. The fix there was to
            # state what was assumed rather than invent a value, and it is the fix here.
            #
            # Deliberately not renamed and not recomputed. Renaming breaks every reader of
            # a persisted artifact, and folding in the run-level spend needs the ledger path
            # threaded into this object, which does not carry it.
            "total_cost_usd_scope": (
                "per-part cost only: model calls priced against a part, which is authoring "
                "and vision. Run-level planning, allocation and placement calls are "
                "attributed to no part and are NOT included here; they are recorded in "
                "model-calls-v1.jsonl beside this file"
            ),
            **(
                {"model_cost_usd_by_purpose": cost_by_purpose}
                if cost_by_purpose
                else {}
            ),
            # The measured verdict, when the interference sweep ran. Still
            # `not_attempted` by default -- absence of a check is never a pass, and a
            # bag of individually correct parts is not a verified assembly.
            **(
                self.assembly_verdict
                or {
                    "assembly_verification": "not_attempted",
                    "assembly_verification_reason": (
                        "parts are authored and verified individually; no common "
                        "frame, fit resolution, or interference check was performed"
                    ),
                }
            ),
            "parts": [
                {
                    "key": p.key,
                    "name": p.name,
                    "brief": p.brief,
                    "published": p.ok,
                    "geometry_verified": p.geometry_verified,
                    "passed_checks": p.passed_checks,
                    "detail": p.detail,
                    "cost_usd": round(p.cost_usd, 4),
                    "seconds": round(p.seconds, 1),
                    "solid_count": p.solid_count,
                    "requested_envelope_mm": list(p.envelope_mm) if p.envelope_mm else None,
                    "assumed_axes": p.assumed_axes,
                    "measured_bbox_mm": list(p.bbox_mm) if p.bbox_mm else None,
                    "allocation": p.allocation,
                    "step": p.step_path,
                    "stl": p.stl_path,
                    "refused_artifact": p.refused_artifact,
                    "publication_status": p.publication_status,
                    "verification_status": p.verification_status,
                }
                for p in self.parts
            ],
        }


def _is_published(
    solid_count: int | None,
    publication_status: str,
    verification_status: str | None,
) -> bool:
    """Return true only for a measured, fully verified publication."""

    return (
        solid_count is not None
        and solid_count >= 1
        and publication_status
        == PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS.value
        and verification_status == "pass"
    )


def _string_list(value: object) -> list[str]:
    """Read a list of strings out of untrusted persisted JSON.

    A string is deliberately NOT treated as an iterable of characters here; an older
    manifest that stored one reason as a bare string would otherwise arrive as a list
    of letters, which reads as a hundred separate limitations.
    """

    if isinstance(value, str):
        return [value] if value else []
    if not isinstance(value, Sequence):
        return []
    return [str(item) for item in value if item]


_CONSOLE_DETAIL_LIMIT = 400


def _console_detail(detail: str) -> str:
    """Shorten a refusal for the console without hiding the reason.

    A cap belongs here -- an unbounded line is as unreadable as none. A SILENT
    cap does not, and this one was silent in the worst possible place. Measured
    2026-08-06 on a live V8 run, a wrist pin printed:

        publication status is 'preliminary' ... gate limitations: requirement
        host-constraint-3423436ee1f0e1ec0

    and stopped. The stored limitation continues "(minimum wall thickness)
    nominated a measurement this part cannot have, so it stays visible and
    uncredited rather than verified". The reason was derived, named and
    persisted correctly. A 200-character console cut removed it one character
    before the parenthesis that said what it was, leaving a reader a hash.

    So the limit is wide enough for one full reason, an elision is marked, and
    the cut never lands inside a word or an identifier -- a half-printed digest
    reads as a different digest, which is worse than an obviously shortened one.
    """

    text = detail.strip()
    if len(text) <= _CONSOLE_DETAIL_LIMIT:
        return text
    head = text[:_CONSOLE_DETAIL_LIMIT]
    # Back up to a space so the cut cannot fall mid-token.
    spaced = head.rsplit(" ", 1)[0]
    return (spaced if spaced else head) + " ..."


_MAX_REFUSAL_CHARACTERS = 600


def _join_refusal_clauses(clauses: Sequence[str]) -> str:
    """Join the reasons, and cut only at a clause boundary.

    A REFUSAL CUT MID-SENTENCE IS ONLY A PARTLY-STATED REASON. Run 20260807-004534 of the
    unseen Geneva indexer stored this in `assembly.json`, ending exactly there:

        ... manufacturing declarations are absent, contradictory, or require evidence beyond
        declared material/process provenance: requirement-7bc7e70df7696546 (no evidence type
        via

    inside the record itself, not in a console print. The cause was `" -- ".join(parts)[:400]`,
    a hard slice at a fixed width that lands wherever it lands.

    The goal says a claim is either proven or "explicitly refused for a stated reason". Half a
    reason does not meet that, and a reader cannot tell a truncated reason from one the system
    failed to finish computing -- the same ambiguity that has cost this repository time twice.

    So the bound is applied in clauses, never inside one, and it announces itself, exactly as
    `_placement_feedback` already does: a cap that does not announce itself reads as a
    discrepancy. The first clause always survives, because it is the decisive one.
    """

    def notice(dropped: int) -> str:
        return f"and {dropped} more reasons not shown"

    # The notice counts against the bound. Appending it afterwards is how the first
    # version came out at 626 characters against a stated maximum of 600 -- a bound that
    # its own announcement breaks is not a bound.
    room = _MAX_REFUSAL_CHARACTERS - len(" -- " + notice(len(clauses)))
    kept: list[str] = []
    for clause in clauses:
        if kept and len(" -- ".join([*kept, clause])) > room:
            break
        kept.append(clause)
    dropped = len(clauses) - len(kept)
    if dropped:
        kept.append(notice(dropped))
    return " -- ".join(kept)


_MAX_DETAIL_CHARACTERS = 900


def _join_detail_lines(lines: Sequence[str]) -> str:
    """The executor's own account of a failure, in whole lines, saying what it withheld.

    THE MOST CONSEQUENTIAL STATED REASON IN THE SYSTEM, and it was cut mid-word. Measured
    2026-08-07: part `detail` strings sitting at EXACTLY 400 characters appear in every run
    after `8774b69d9` fixed `_refusal_reason` -- run 065430 capped 3 of 3, hours later --
    because that fix did not reach this second join-then-slice. Real tails, at 400 exactly:

        "... e, treatment:forged:not_verifiable, material:steel:not_verif"
        "... able:material:not_verifiable, not_verifiable:case:not_verifi"

    `_refusal_reason` explains a publication downgrade; this carries the executor's account
    of why a part failed outright, and it is what a reader opens first. The goal's contract
    is that a claim is proven or explicitly refused for a stated reason, and half a sentence
    states less than the system knew.

    The third joiner in this file to take this shape. Each states its own bound once and
    they differ in separator, noun and limit; the repeated few lines are cheap, and the
    bound is the fact that must not be duplicated.
    """

    kept: list[str] = []
    spent = 0
    for line in lines:
        spent += len(str(line)) + 3
        if kept and spent > _MAX_DETAIL_CHARACTERS:
            break
        kept.append(str(line))
    dropped = len(lines) - len(kept)
    joined = " | ".join(kept)
    if dropped:
        return f"{joined}, and {dropped} more lines not shown"
    return joined


def _refusal_reason(outcome: PartOutcome) -> str:
    """Say why THIS part did not publish, from what was actually measured.

    WHY THIS EXISTS
    The previous line here was a single fixed string, "executor returned without a
    measured solid", written whenever `detail` happened to be empty. It was never a
    measurement. Measured on `bench-B.json` 2026-08-01: of 24 refusals, **17 carry
    that string** and 7 carry a specific cause (a planning capability limit, a
    deterministic generation check, a visual verification failure). Among the 17, the
    six desk parts have `solid_count=1`, `verification_status="pass"`,
    `missing_or_failed=[]` and `verdict="PASS"` in their own retained `part_ir.json`.
    Their real reason -- the publication gate downgrading them to PRELIMINARY over a
    coverage class -- was computed inside the executor and discarded here.

    Corrected 2026-08-02 by adversarial review: an earlier revision of this docstring
    said all 24. The 7 specific refusals were always reported truthfully; only the
    defaulted majority was not.

    That is worse than a missing reason. A refusal column that reports a fabricated
    cause sends every reader looking for a geometry bug that does not exist, and two
    sessions were spent doing exactly that. Every case below is a state this function
    can actually distinguish from the record; nothing is defaulted.
    """

    if outcome.solid_count is None or outcome.solid_count < 1:
        return "executor returned without a measured solid"
    parts: list[str] = []
    if outcome.verification_status and outcome.verification_status != "pass":
        # NAME THE FAILURE, NEVER THE SUCCESSES.
        #
        # An earlier version appended `passed_checks` after the colon here, which read
        # as though those were the failing checks -- "verification returned 'fail':
        # artifact_integrity; overall_envelope" names two checks that PASSED. That is
        # the same defect this function exists to remove, one layer in: a message that
        # describes a state which is not the state. `passed_checks` is what its name
        # says, so it is reported as such or not at all, and the gate's own
        # limitations are carried instead of discarded.
        parts.append(f"geometry verification returned {outcome.verification_status!r}")
        if outcome.passed_checks:
            parts.append(f"checks that PASSED: {'; '.join(outcome.passed_checks[:4])}")
    else:
        parts.append(
            f"solid measured (solid_count={outcome.solid_count}) and verification "
            f"{outcome.verification_status or 'unreported'}, but publication status is "
            f"{outcome.publication_status or 'unreported'!r}, not "
            f"{PublicationStatus.VERIFIED_FOR_STATED_REQUIREMENTS.value!r}"
        )
    if outcome.coverage_classes:
        parts.append("unsettled claim classes: " + ", ".join(outcome.coverage_classes))
    if outcome.publication_limitations:
        parts.append("gate limitations: " + " | ".join(outcome.publication_limitations[:3]))
    return _join_refusal_clauses(parts)


def part_brief(node: Any, request: str) -> str:
    """Fallback brief when no dimensional allocation is available.

    This alone is NOT buildable, and the first 9-part run proved it: every part
    failed with "the planner identified a required user decision". A part name plus
    the assembly's envelope does not determine the part's own envelope -- a desk is
    740 mm tall, but the leg length depends on the unstated top thickness.

    Retained only for the --no-allocate diagnostic path.
    """

    terms = [str(t) for t in (getattr(node, "requirement_terms", None) or [])]
    allocated = f" Allocated requirements: {', '.join(terms)}." if terms else ""
    description = str(getattr(node, "description", "") or "").strip()
    detail = f" {description}" if description else ""
    return (
        f"{node.name}, one part of: {request}"
        f"{detail}{allocated} "
        "Author only this single part as one solid body."
    )


def _ensure_mating_features(outcome: Any, work: Path) -> None:
    """Populate the measured mating axes on whichever path this part took.

    THREE ROUTES LEAVE THIS FUNCTION and only one of them was setting the field. The
    refusal handler reads the retained result; the publish path lifts it from the part_ir
    manifest; the catch-all `except Exception` sets neither. Measured 2026-08-06 on the
    unseen Geneva indexer, run 6:

        poses_derived_from_mates: ['Four-Slot Geneva Star Wheel']
        mates_not_applied:        0

    One mate derived and none skipped, meaning four were never FORMED -- while replaying
    the same directory afterwards yields features for 10 of 21 parts and 4 of 6 declared
    pairs. The measurements were on disk the whole time; the assignment did not happen on
    the route those parts took.

    Called once at each exit instead of on one branch, so no route can leave a part
    without the axes its own geometry already carries. Idempotent: it never overwrites
    features a manifest already supplied.
    """

    if getattr(outcome, "mating_features", None):
        return
    outcome.mating_features = measured_mating_features(_retained_cad_result(work))


def author_part(
    node: Any,
    request: str,
    out_root: Path,
    *,
    vision: bool,
    timeout: float,
    allocated: AllocatedPart | None = None,
) -> PartOutcome:
    """Author and verify one part. Never raises; failures are reported."""

    brief = (
        part_brief_with_envelope(allocated)
        if allocated is not None
        else part_brief(node, request)
    )
    outcome = PartOutcome(key=str(node.id), name=str(node.name), brief=brief)
    if allocated is not None:
        outcome.envelope_mm = allocated.envelope_mm()
        outcome.assumed_axes = list(allocated.assumed_axes())
        # Provenance is recorded here, NOT in the brief. An earlier version put
        # the derivations in the brief text and every part failed authoring: the
        # arithmetic read as additional requirements the part could not satisfy.
        outcome.allocation = allocation_provenance(allocated)
    started = time.monotonic()
    opt_in = brief if is_generated_cad_opt_in(brief) else f"Experimental generated CAD: {brief}"

    work = out_root / f".work-{_slug(str(node.name))[:40]}"
    work.mkdir(parents=True, exist_ok=True)
    try:
        store = ContentAddressedArtifactStore(work / "artifacts")
        router = Router(ledger=Ledger(path=work / "ledger.json"))
        executor = build_executor(
            work,
            artifact_store=store,
            router=router,
            vision=vision,
            material_provenance=(allocation_provenance(allocated),)
            if allocated is not None
            else (),
        )
        payload = GeneratedCadRequest.from_text(opt_in).to_payload()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        result = executor.execute(
            payload,
            generation=stamp,
            execution_id=f"asm-{stamp}-{_slug(str(node.name))[:24]}",
            deadline=time.monotonic() + timeout,
        )
    except GeneratedCadExecutionError as exc:
        outcome.detail = _join_detail_lines(
            [line.strip() for line in str(exc).splitlines() if line.strip()]
        )
        outcome.seconds = time.monotonic() - started
        # A publication refusal still carries the verification report, and that
        # report may show the geometry was measured correct. Recording it is not a
        # softer pass -- `ok` stays False -- it distinguishes "the shape is wrong"
        # from "the shape is right and one claim is not decidable from geometry".
        report = getattr(exc, "verification_report", None)
        outcome.geometry_verified, outcome.passed_checks = _geometry_verdict(report)
        # RETAIN THE REFUSED CANDIDATE'S GEOMETRY.
        #
        # A refused part is exactly the one worth looking at, and until now it left
        # nothing named behind: the executor raises, so the copy step never ran, and the
        # only trace was a hash-named blob in the content store. Measured 2026-07-31 --
        # I wanted to check the new convexity measure against the parts VISION had
        # refused and could not, because none of their geometry had been kept.
        #
        # Written under a `refused-` prefix so it can never be mistaken for a published
        # artifact by anything reading the directory.
        outcome.refused_artifact = _write_refused_artifacts(
            work, out_root, _slug(str(node.name))
        )
        outcome.bbox_mm = outcome.bbox_mm or _measured_bbox(report)
        outcome.bbox_min_mm = outcome.bbox_min_mm or _measured_bbox_min(report)
        # THE AXES, FOR THE SAME REASON AS THE ENVELOPE ONE LINE UP.
        #
        # A refused part still gets a POSE, so its measured bores are exactly what the
        # placer needs and exactly what it never received: `mating_features` is lifted from
        # the part_ir manifest, and a manifest is only written when a part publishes.
        # Measured on the unseen Geneva indexer -- 8 of 10 built parts refused,
        # poses_derived_from_mates None, and 9 of 16 pairs sharing solid volume because
        # every pose was guessed.
        if not outcome.mating_features:
            outcome.mating_features = measured_mating_features(
                _retained_cad_result(work)
            )
        # The retained STEP is the part's STEP. Without this the copy above is written,
        # named, and then unreachable: `verify_assembly` filters on
        # `geometry_verified and step_path and bbox_mm`, and this path set the first and
        # the third while dropping the second on the floor.
        #
        # Measured on `bench-65-20260802-164918`, quadcopter: 11 of 11 parts geometry
        # verified, 1 published, and all 10 refused parts carrying both a measured
        # envelope and a retained artifact while none carried a step path. The assembly
        # reported `not_attempted` for having one placeable part out of eleven measured
        # solids.
        #
        # A plain assignment, deliberately. There is no published path to protect here:
        # the store-backed assignment sits AFTER the try/except that reaches this
        # handler, so `step_path` is provably None at this point. Guarding it with `or`
        # reads as protection against a case that cannot occur, and the test for that
        # guard could not fail.
        #
        # Nothing weakens here either -- the filter still requires `geometry_verified`,
        # so only a solid that MEASURED correct can reach placement, and a part refused
        # before any solid exists gets None from `_write_refused_artifacts` and stays out.
        outcome.step_path = outcome.refused_artifact
        if isinstance(report, Mapping):
            outcome.verification_status = str(report.get("status", ""))
        _ensure_mating_features(outcome, work)
        return outcome
    except Exception as exc:  # noqa: BLE001 - one part must not kill the run
        outcome.detail = f"{type(exc).__name__}: {exc}"[:400]
        outcome.seconds = time.monotonic() - started
        _ensure_mating_features(outcome, work)
        return outcome

    outcome.seconds = time.monotonic() - started
    # `executor.execute` returns a MAPPING, not an object. An earlier version read it
    # with `getattr(result, ...)`, which silently yields None for every field of a
    # dict -- so every part reported "executor returned without a measured solid"
    # while its STEP sat on disk, correctly built. A reporting bug that manufactures
    # failures is worse than one that manufactures successes only in that it wastes
    # the run; both are false claims about what happened.
    manifest = _part_ir_from(result, work)
    facts = manifest.get("measured_facts", {}) if isinstance(manifest, Mapping) else {}
    if isinstance(facts, Mapping):
        count = facts.get("solid_count")
        if isinstance(count, int) and not isinstance(count, bool):
            outcome.solid_count = count
        measured_features = facts.get("mating_features")
        if isinstance(measured_features, list):
            outcome.mating_features = [
                dict(entry) for entry in measured_features if isinstance(entry, Mapping)
            ]
        box = facts.get("bounding_box_mm")
        if isinstance(box, Mapping):
            sizes = [box.get("x_size"), box.get("y_size"), box.get("z_size")]
            if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in sizes):
                outcome.bbox_mm = tuple(float(v) for v in sizes)  # type: ignore[assignment]
            # The ORIGIN of the measured box, not only its extent.
            #
            # A placement states where a named point on the part goes -- its minimum
            # corner or its centroid -- and resolving that into a pose needs to know
            # where those points sit in the part's own coordinates. Sizes alone cannot
            # say. This is measured on every part already; only the sizes were kept,
            # so the one fact a datum needs was discarded one line before it was used.
            corner = [box.get("x_min"), box.get("y_min"), box.get("z_min")]
            if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in corner):
                outcome.bbox_min_mm = tuple(float(v) for v in corner)  # type: ignore[assignment]
    output = result.get("output") if isinstance(result, Mapping) else None
    report = output.get("verification_report") if isinstance(output, Mapping) else None
    if isinstance(report, Mapping):
        outcome.verification_status = str(report.get("status", ""))
        outcome.geometry_verified, outcome.passed_checks = _geometry_verdict(report)
    if isinstance(manifest, Mapping):
        outcome.publication_status = str(manifest.get("publication_status", ""))
        # The gate's own reasons, when the manifest carries them. Read defensively:
        # an older artifact predates these keys, and a missing reason must degrade to
        # a thinner message rather than crashing a run over a diagnostic.
        outcome.publication_limitations = _string_list(
            manifest.get("publication_limitations")
        )
        outcome.coverage_classes = _string_list(manifest.get("coverage_classes"))
    written = _write_named_artifacts(result, work, out_root, _slug(str(node.name)))
    outcome.step_path = written.get("step") or _artifact_path_from(result, work, "step")
    outcome.stl_path = written.get("stl")
    if isinstance(output, Mapping):
        provenance = output.get("execution_provenance")
        if isinstance(provenance, Mapping):
            usage = provenance.get("model_usage")
            if isinstance(usage, list):
                priced = [
                    item
                    for item in usage
                    if isinstance(item, Mapping)
                    and isinstance(item.get("usd"), (int, float))
                ]
                outcome.cost_usd = float(sum(item["usd"] for item in priced))
                # SAME SPEND, NAMED BY LANE. Measured 2026-08-05: a bench field called
                # `authoring_cost_usd` summed to exactly the total of BOTH purposes,
                # $0.7947 across three runs, of which $0.4288 was vision. The vision
                # spend was not missing from the output, it was under a name saying it
                # was something else.
                outcome.cost_by_purpose = _model_cost_by_purpose(priced)
    if not outcome.cost_usd:
        ledger_path = work / "ledger.json"
        if ledger_path.exists():
            try:
                spent = json.loads(ledger_path.read_text()).get("spent_usd")
                if isinstance(spent, (int, float)):
                    outcome.cost_usd = float(spent)
            except Exception:  # noqa: BLE001 - cost reporting must not fail a part
                pass
    # Published means a measured solid passed both publication and verification gates.
    # PublicationStatus has many non-published lifecycle values; only the exact status
    # written by generated_cad for a fully verified candidate counts here. Unknown or
    # missing statuses are refusals, never implicit passes.
    outcome.ok = _is_published(
        outcome.solid_count,
        outcome.publication_status,
        outcome.verification_status,
    )
    if not outcome.ok and not outcome.detail:
        outcome.detail = _refusal_reason(outcome)
    _ensure_mating_features(outcome, work)
    return outcome


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Decompose a request into parts and author every part."
    )
    parser.add_argument("request", help="what to make, e.g. 'a desk 1400 x 700 x 740 mm'")
    parser.add_argument("--out", default=str(Path.home() / "lattice-assemblies"))
    parser.add_argument("--part-timeout", type=float, default=float(MAX_ATTEMPTS * 300))
    parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)
    parser.add_argument("--max-parts", type=int, default=0, help="0 = no limit")
    parser.add_argument(
        "--vision", action=argparse.BooleanOptionalAction, default=True
    )
    parser.add_argument(
        "--allocate",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "derive each part's envelope from the assembly's before authoring "
            "(default: on). --no-allocate is diagnostic only: without dimensions "
            "the part planner blocks on a required decision and the publication "
            "gate has no requirement rule to check, which is measured to fail "
            "every part."
        ),
    )
    parser.add_argument(
        "--plan-only",
        action="store_true",
        help="decompose and print the part list without authoring",
    )
    args = parser.parse_args()

    request = args.request.strip()
    # A CONFIGURATION THAT CAN AUTHOR NOTHING IS REFUSED HERE, NOT DISCOVERED LATER.
    #
    # Measured 2026-08-06: `--no-vision` on a 416-piece V8 ran for over twenty minutes and
    # reported "0/416 parts PUBLISHED, 0/416 geometry verified, $0.0000" with zero STEP
    # files and zero authored source on disk. The generated-CAD path raises on the missing
    # adapters before any part is built, so vision off does not mean "skip a check" -- it
    # means nothing is made.
    #
    # Refused rather than warned. A warning at the top of a twenty-minute run is read after
    # the twenty minutes. The message names what is missing so it is a stated reason, and
    # names the flag so the remedy is one word.
    if not args.vision and not args.plan_only:
        print(
            "refusing to start: --no-vision leaves the generated-CAD path without "
            "a canonical render adapter, a vision adapter and a measurement adapter, "
            "and no part can be authored without them. A run in this configuration "
            "produces no STEP, no measurements and no verdict. Drop --no-vision, or "
            "pass --plan-only to decompose without authoring."
        )
        return 2

    out_root = Path(args.out).expanduser() / f"{_slug(request)[:48]}-{time.strftime('%Y%m%d-%H%M%S')}"
    out_root.mkdir(parents=True, exist_ok=True)
    outcome = run_assembly(
        request,
        out_root,
        concurrency=args.concurrency,
        part_timeout=args.part_timeout,
        max_parts=args.max_parts,
        vision=args.vision,
        allocate=args.allocate,
        plan_only=args.plan_only,
        report=print,
    )
    payload = outcome.as_json()
    print(
        f"\n{outcome.authored}/{outcome.part_count} parts PUBLISHED · "
        f"{outcome.geometry_verified}/{outcome.part_count} geometry verified · "
        f"${payload['total_cost_usd']:.4f} total"
    )
    if outcome.geometry_verified > outcome.authored:
        print(
            "   parts marked 'geom' produced a measured-correct solid but were "
            "refused publication; see each part's detail for which claim was not "
            "decidable from geometry"
        )
    print(f"assembly verification: {payload['assembly_verification']}")
    print(f"   {payload['assembly_verification_reason']}")
    print(f"\nwritten to {out_root}")
    return 0 if _assembly_succeeded(outcome) else 1


def run_assembly(
    request: str,
    out_root: Path,
    *,
    concurrency: int = DEFAULT_CONCURRENCY,
    part_timeout: float = float(MAX_ATTEMPTS * 300),
    max_parts: int = 0,
    vision: bool = True,
    allocate: bool = True,
    plan_only: bool = False,
    report: Callable[[str], None] = lambda _message: None,
) -> AssemblyOutcome:
    """Decompose a request, author every part, place them, and measure interference.

    THE pipeline, callable. It lived inside `main()`, so the only way to reach
    model-authored decomposition, dimensional allocation, typed requirements, the
    nomination gate, placement and interference verification was to run a terminal
    command. Measured 2026-07-31: no file under `apps/` referenced any of it, so the
    product a person can actually open ran a different, older path entirely.

    Extracted rather than copied. A second implementation is a second thing to drift,
    and this codebase has been bitten by exactly that four times in one day.

    `report` receives human-readable progress. The CLI passes `print`; a server passes
    something that appends to a run log. Nothing here writes to stdout directly, so the
    pipeline can run anywhere.
    """

    out_root.mkdir(parents=True, exist_ok=True)
    print = report  # noqa: A001 - every existing call site reports through the sink

    print(f"request: {request}")
    print("decomposing...", flush=True)
    outcome = AssemblyOutcome(request=request)
    started = time.monotonic()
    # A RUN-SCOPED ledger for planning too. The process-wide default accumulates
    # `unsettled_call_ids` in every receipt record until one exceeds the 32 KiB bound,
    # after which EVERY call through it fails -- and a failed planning call silently
    # falls back to the deterministic single "Custom component" graph. Measured
    # 2026-07-30: two whole engine runs decomposed to one placeholder part and looked
    # like a decomposition regression. It was a poisoned ledger.
    state = UniversalPlanner(
        router=Router(ledger=Ledger(path=out_root / ".planning-ledger.json"))
    ).plan(request, use_model=True)
    outcome.planning_seconds = time.monotonic() - started

    # The planner already decided this request cannot be built as stated. Read that
    # before spending anything on it.
    #
    # WHY THIS EXISTS
    # `UniversalPlanner` detects contradictions deterministically and records them as
    # blocking conflicts, and it stores them on the canonical spec. Nothing read them.
    # A request whose envelope limits contradict each other, or whose language leaves a
    # required decision unmade, went straight on to allocation and per-part authoring,
    # and every one of those calls costs money to be told something the host already
    # knew before the first one.
    #
    # Only `blocking` conflicts stop the run. A non-blocking conflict is a recorded
    # observation, not a refusal, and it must not become one here -- the planner draws
    # that line and this is not the place to redraw it.
    blocking_conflicts = tuple(
        conflict
        for conflict in getattr(state.spec, "conflicts", ())
        if getattr(conflict, "blocking", False)
    )
    if blocking_conflicts:
        # A contradiction the host detected is NOT a product failure, exactly as a
        # timeout is not. It is reported on its own and no part is attempted, so a
        # bench cannot look worse for refusing to build something unbuildable, and
        # cannot look better by authoring parts for a request that cannot be satisfied.
        outcome.planner_conflicts = tuple(
            {
                "conflict_type": str(conflict.conflict_type),
                "summary": str(conflict.summary)[:300],
                "smallest_useful_question": str(
                    getattr(conflict, "smallest_useful_question", "") or ""
                )[:300],
            }
            for conflict in blocking_conflicts
        )
        return outcome

    nodes = list(state.graph.nodes)
    part_definitions = [n for n in nodes if n.node_type == "part"]
    part_nodes = part_definitions
    interfaces = [n for n in nodes if n.node_type == "interface"]
    outcome.part_count = len(part_nodes)
    outcome.interface_count = len(interfaces)
    # THE RESOLVED PAIRS, NOT THE RAW NODES. `interfaces` holds pydantic graph nodes, which
    # are not `Mapping`, so the comprehension that used to stand here kept nothing on every
    # run ever recorded -- `interface_count: 22` sat beside `declared_interfaces: []` in the
    # same record, and a comment elsewhere in this file had already logged the symptom.
    #
    # The guard was masking a second mistake rather than causing one: an interface node
    # carries no `a`/`b` -- its endpoints live in `graph.edges` -- and
    # `_declared_interface_record` consumes resolved pairs, so every entry would have been
    # dropped one function later regardless. `_interface_pairs` is that edge walk, and at
    # this point in the run the design nodes are all that exist, which is exactly what a
    # DECLARED interface means.
    outcome.declared_interfaces = _interface_pairs(
        state.graph, {str(node.id) for node in part_definitions}
    )
    for node in nodes:
        rationale = getattr(getattr(node, "provenance", None), "rationale_summary", "")
        if rationale:
            outcome.graph_authored_by_model = "model-authored" in rationale
            break

    authored_by = "model" if outcome.graph_authored_by_model else "DETERMINISTIC FALLBACK"
    _occurrence_total = sum(_stated_quantity(n) for n in part_definitions)
    print(
        f"plan: {len(part_definitions)} part designs, {_occurrence_total} pieces, "
        f"{len(interfaces)} interfaces ({authored_by}, {outcome.planning_seconds:.0f}s)"
    )
    for node in part_definitions:
        count = _stated_quantity(node)
        print(f"   - {node.name}" + (f"  x{count}" if count > 1 else ""))
    if not outcome.graph_authored_by_model:
        print(
            "\n  NOTE: the graph came from the deterministic fallback, not the "
            "model, so this is one placeholder part rather than a decomposition."
        )

    if max_parts and len(part_nodes) > max_parts:
        print(f"\n  limiting to the first {max_parts} parts (--max-parts)")
        part_nodes = part_nodes[: max_parts]

    allocation_by_key: dict[str, AllocatedPart] = {}
    if allocate and part_nodes and outcome.graph_authored_by_model:
        print("\nallocating dimensions across the parts...", flush=True)
        started = time.monotonic()
        try:
            allocation = allocate_dimensions(
                # The LAST default-ledger user in this file. Planning and placement
                # were scoped earlier; this one still reached the process-wide ledger
                # and failed the whole allocation once that ledger filled. Every model
                # call an assembly run makes now writes to that run's own ledger.
                _RouterModel(
                    Router(ledger=Ledger(path=out_root / ".allocation-ledger.json")),
                    task="allocation",
                ),
                request,
                [{"key": _slug(str(n.name)), "name": str(n.name)} for n in part_nodes],
                _allocation_interfaces(state.graph, part_nodes),
            )
        except AllocationUnavailable as exc:
            # Never partially applied: authoring some parts against real numbers
            # and others against nothing produces a set that looks coherent and
            # is not.
            print(f"  allocation unavailable: {exc}")
            print("  refusing to author without dimensions; every part would fail")
            outcome.terminal_refusal = {
                "stage": "dimensional_allocation",
                "reason": f"dimensional allocation unavailable: {exc}",
            }
            (out_root / "assembly.json").write_text(
                json.dumps(outcome.as_json(), indent=2)
            )
            # An OUTCOME, not an exit code -- the second of two early returns left
            # behind by the extraction from `main()`. This one was worse than the
            # plan-only case: the caller crashed with
            # `'int' object has no attribute 'as_json'` BEFORE printing why allocation
            # failed, so the real message never reached anyone. Measured 2026-07-31: a
            # turbine reported 0/6 parts with zero refusals and zero cost, and the
            # cause was unreadable.
            return outcome
        allocation_by_key = {
            _slug(part.part_name): part for part in allocation.parts
        }
        # Dimensioning is a property of the DESIGN, so it runs once per definition
        # and the occurrences are made afterwards. Expanding first sent all 185
        # pieces of a V8 into one allocation call and the provider truncated it:
        # "Gemini output was truncated ... output_tokens=32753". Eight pistons share
        # one envelope; asking for it eight times is both wrong and unaffordable.
        part_nodes = _expanded_part_occurrences(part_definitions)
        # A COUNT'S NUMERATOR AND DENOMINATOR MUST COUNT THE SAME THING.
        #
        # `part_count` was set from the DEFINITION list above and never updated, while
        # `authored` and `geometry_verified` count `outcome.parts`, which holds one
        # entry per PIECE. Measured 2026-08-06 on the first run with repeated parts to
        # reach a summary -- 7 designs, 13 pieces -- the console read "4/7 parts
        # PUBLISHED · 12/7 geometry verified", and the retained record computed
        # `parts_no_solid` as 7 - 12 = -5.
        #
        # It also reaches a gate: `_assembly_succeeded` requires
        # `authored == part_count`, so a run where every piece published still failed
        # that equality whenever any part had a quantity above one.
        outcome.part_count = len(part_nodes)
        elapsed = time.monotonic() - started
        assumed = sum(1 for part in allocation.parts if part.assumed_axes())
        print(f"  allocated {len(allocation.parts)} envelopes in {elapsed:.0f}s")
        for part in allocation.parts:
            x, y, z = part.envelope_mm()
            marks = "".join(
                d.basis[0] for d in sorted(part.dimensions, key=lambda d: d.axis)
            )
            print(f"   {part.part_name}: {x:g} x {y:g} x {z:g} mm  [{marks}]")
            print(f"      -> {part.geometric_description}")
        print(
            f"  {assumed}/{len(allocation.parts)} parts carry at least one ASSUMED "
            "dimension; those axes cannot support a matches-the-brief claim"
        )
        outcome.parts_with_assumptions = assumed

    if plan_only:
        (out_root / "assembly.json").write_text(json.dumps(outcome.as_json(), indent=2))
        # An OUTCOME, not an exit code. `run_assembly` was extracted from `main()` and
        # this early return kept main's int, so `--plan-only` crashed the caller with
        # `'int' object has no attribute 'as_json'`. The signature says AssemblyOutcome;
        # every path must honour it.
        return outcome

    def _author_one(node: Any) -> PartOutcome:
        return author_part(
            node,
            request,
            out_root,
            vision=vision,
            timeout=part_timeout,
            allocated=allocation_by_key.get(_definition_key_of(node)),
        )

    def _report_authored(result: PartOutcome, pieces: int) -> None:
        mark = (
            "ok  " if result.ok else "geom" if result.geometry_verified else "FAIL"
        )
        bbox = (
            f" {result.bbox_mm[0]:.1f} x {result.bbox_mm[1]:.1f} x {result.bbox_mm[2]:.1f} mm"
            if result.bbox_mm
            else ""
        )
        # The quantity is stated on the line so the console still accounts for
        # every piece. Printing one line per design without it would read as an
        # assembly of 36 parts when it has 341.
        copies = f"  x{pieces}" if pieces > 1 else ""
        print(
            f"  [{mark}] {result.name}  {result.seconds:.0f}s  "
            f"${result.cost_usd:.4f}{bbox}{copies}",
            flush=True,
        )
        if not result.ok:
            print(f"         {_console_detail(result.detail)}", flush=True)

    _design_count = len({_definition_key_of(node) for node in part_nodes})
    print(
        f"\nauthoring {_design_count} designs for {len(part_nodes)} pieces, "
        f"{concurrency} at a time...\n",
        flush=True,
    )
    outcome.parts.extend(
        _author_once_per_definition(
            part_nodes,
            _author_one,
            concurrency=concurrency,
            report=_report_authored,
        )
    )

    # Six correct parts are not an assembly. Place them in one frame and measure
    # whether they actually collide, before anything is written or claimed.
    # Gate on geometry for the same reason the candidate filter does. `authored` counts
    # PUBLISHED parts, so this outer gate alone kept interference from ever running on the
    # assemblies that most needed it -- changing the filter below without changing this
    # would have had no effect at all.
    if outcome.geometry_verified >= 2:
        print(
            "\nplacing parts in a common frame and measuring interference...",
            flush=True,
        )
        started = time.monotonic()
        # A verification that CRASHES must not destroy a run that produced parts.
        # It reports `not_attempted` and the parts stay on disk, because losing six
        # authored parts to a bug in the checker is a far worse outcome than an
        # unverified assembly.
        try:
            outcome.assembly_verdict = _placed_and_measured(
                request,
                outcome.parts,
                # RESOLVED OVER DESIGN NODES, THEN EXPANDED OVER THE PIECES BUILT.
                #
                # This passed the PIECE keys, and interfaces are declared against the bare
                # design-node id, so every interface naming a part built more than once
                # failed the membership test and was dropped. Run 20260807-014607: the
                # planner emitted 22 interface nodes, 3 survived, and all 3 joined
                # singleton nodes. In a V8 almost nothing is a singleton.
                _piece_interface_pairs(state.graph, outcome.parts),
                # A RUN-SCOPED ledger, exactly like every part above. Placement was
                # using the process-wide default, so it inherited the whole session's
                # accumulated `unsettled_call_ids` / `incomplete_usage_call_ids` --
                # lists that were embedded in EVERY receipt record. At 20 parts the
                # record reached 33054 bytes against a 32768-byte bound and placement
                # could not run at all. Receipt schema v2 now stores a count and a
                # digest instead of those lists, so a shared ledger no longer grows
                # per call; this stays run-scoped for the other reason -- the cost of
                # an assembly run belongs to that run, and borrowing the global
                # ledger mis-attributed it.
                model=_RouterModel(
                    Router(ledger=Ledger(path=out_root / ".placement-ledger.json")),
                    task="placement",
                ),
            )
        except Exception as exc:  # noqa: BLE001
            outcome.assembly_verdict = {
                "assembly_verification": "not_attempted",
                "assembly_verification_reason": (
                    f"interference verification raised {type(exc).__name__}: {exc}"
                )[:300],
            }
        print(
            f"  {outcome.assembly_verdict['assembly_verification']}: "
            f"{outcome.assembly_verdict['assembly_verification_reason']} "
            f"({time.monotonic() - started:.0f}s)"
        )

    (out_root / "assembly.json").write_text(json.dumps(outcome.as_json(), indent=2))
    return outcome


if __name__ == "__main__":
    raise SystemExit(main())

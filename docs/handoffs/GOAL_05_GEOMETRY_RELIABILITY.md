# Goal 5 handoff: geometry reliability

## Status

`GOAL 05 COMPLETE`

Goal 5 fixes the recurring mechanical failures behind the historical result:
unsupported/substituted fasteners, declaration-only bores, incorrect bounds,
unit drift, unproven thin walls, first-solid STEP assumptions, incomplete
assembly pair coverage, contradictory validation meanings, and fixture-only
evaluation claims.

No live model calls were made. Acceptance ran with all model-provider keys
unset. No external system was mutated or published to.

The integration sentinel remains Goal 3.

## Baseline and concurrent work

The discovery baseline observed on `main` was `3e73247`. Concurrent Goal 2 work
advanced `main` to `f55207d` before the first Goal 5 commit. Goal 5 incorporated
that normal forward movement without reset, stash, rebase, pull, or history
rewrite.

The shared tree contained extensive owner/concurrent dirt outside Goal 5 scope,
including `uv.lock`, apps, root docs, and orchestration files. Those paths were
not staged, reset, cleaned, or committed by Goal 5. Every Goal 5 commit was
path-limited to an owned package or owned documentation path.

## Delivered scope

- `packages/geometry-evidence/**`
- `packages/cad-runner/**`
- `packages/validator/**`
- `packages/bom/**`
- `packages/evals/**`
- `packages/package-builder/**`
- `packages/onshape/**`
- `docs/engineering/geometry/**`
- this handoff marker

No root manifest, lockfile, application, CI, or forbidden package was edited by
Goal 5.

## Canonical measured evidence

The new dependency-light `geometry-evidence/v1` contract is immutable,
canonical-JSON encoded, and hash-bound. It records artifact, generation/entity,
method/version, expected and observed values, units, tolerance, topology,
applicability, coverage, uncertainty, status, and provenance. Duplicate keys,
unknown versions/fields, non-finite data, mutable data, and contradictory
pass claims are rejected.

Missing, declared-only, failed, under-covered, or uncertainty-unknown evidence
never passes. Goal 2 receives stable evidence-reference, measured-evidence, and
validation adapters. The legacy validation adapter retains truthful
`not_evaluated` and `execution_error` states.

External print, CMM, load, and supplier evidence has a validated import
boundary bound to report bytes, specimen/lot identity, and the exact inspected
artifact hash. Absence is `not_evaluated`; no physical result was invented.

## STEP/BREP measurement and assemblies

Cad-runner now freezes and hash-verifies STEP input, recursively preserves every
solid, assigns stable IDs/topology paths/transforms, identifies but never drops
duplicate candidates, and measures aggregate/per-solid AABB, OBB, volume, and
center of mass.

BREP measurement records all internal cylindrical surfaces, including profiles
interrupted by slits, keyways, cross-ports, or thread grooves. Complete holes
remain a stricter inventory. Diameter/radius, axis, center, depth, through/blind
state, openness, counterbore/countersink, pattern placement, artifact hash, and
face references come from re-imported geometry, not declarations.

Wall checks distinguish exact complete global scope from bounded critical-zone
scope. A complete named zone can pass that zone but cannot pass a global wall
condition. General incomplete sampling is `not_evaluated`; a measured thin zone
can still fail. Uncertainty is included in decisions.

Reference posing, collision inspection, interference, and assembly export now
retain all solids and complete intended pair policies. Assembly export verifies
re-imported solid count, transforms, bounds, volume, and hashes before
no-overwrite publication.

Canonical internal length is millimetres. Explicit imperial intake converts
once and retains source metadata; unitless values, invalid tolerances, and
double normalization fail.

## Fastener standards

The controlled catalog covers M2 through M12 at the required golden sizes and
representative UNC/UNF threads. It includes close/normal/loose clearance,
tapping drill, counterbore, countersink, head/tool envelope, engagement, pitch,
hand, class, source unit, conversion, and standard/policy provenance.

Official ISO/ASME metadata is recorded in the catalog. Manufacturing-policy
values are labeled as Lattice policy. Unsupported standard/size/head/fit/class/
hand requests are typed failures; selection never substitutes another screw.
Validator passes require the measured hole/recess geometry for the exact
selected fastener.

## Validation and packaging convergence

Legacy checks consume hash-bound measured facts when present and treat legacy
facts as failure-only evidence. Lifecycle output independently reports:
executable, measured, mechanically passing, assembly passing, packaged,
physically validated, and released.

Package-builder schema v4 closes geometry/assembly evidence and preserves a v3
read adapter. Onshape plans and receipts bind every STEP/STP byte identity and
translation ID/status without claiming remote content proof, physical
validation, or release. Onshape package input is no-follow/frozen, publication
is staged and verified, and a pre-existing last-known-good output is never
overwritten.

## Deterministic evaluation proof

The fixed model-free registry contains exactly ten enabled cases: clamp,
bracket, standoff, enclosure, adapter, shaft/hub, manifold, hinge, threaded
cap, and multi-solid reference assembly.

Each baseline and negative mutation is real CadQuery geometry exported to STEP
and independently measured. The evaluator, rather than a result constructor,
drives every condition row. All ten baselines passed. All ten real mutations
were detected under their declared stable taxonomy code. The audit repaired a
wrong-depth keyway fixture and a genuinely interfering hinge fixture instead of
weakening the evaluator.

Baseline, mutation, and break metrics use separate fixed populations. Missing,
disabled, errored, and `not_evaluated` rows stay in the denominator. No disabled
mechanical case was silently skipped. Physical and release stages remain
`not_evaluated`.

## Verification

Exact lint gate on the committed implementation tree:

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  CARGO_TARGET_DIR=/tmp/lattice-goal-05-cargo \
  uv run ruff check \
  packages/cad-runner packages/validator packages/bom \
  packages/evals packages/package-builder packages/onshape \
  packages/geometry-evidence
```

Result: exit 0, `All checks passed!`.

Exact test gate on the committed implementation tree:

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  CARGO_TARGET_DIR=/tmp/lattice-goal-05-cargo \
  uv run pytest -q \
  packages/cad-runner packages/validator packages/bom \
  packages/evals packages/package-builder packages/onshape \
  packages/geometry-evidence
```

Result: exit 0, progress reached 100%. Expected warnings were CadQuery's
upcoming `save` deprecation and one deliberate duplicate-ZIP-member verifier
fixture. Capability-gated containment skips remained visible; all ten enabled
mechanical cases and all ten mutations remained in their fixed denominators.

Both exact gates ran without `--no-sync`. No model key was available to the
test process. Cargo build state was external at
`/tmp/lattice-goal-05-cargo`.

## Commits

- `93b78d9` — `feat(evidence): define hash-bound geometry measurements`
- `f41b9e2` — `fix(cad): measure STEP geometry and preserve all-solid references`
- `3ec8ae0` — `feat(bom): expand fastener fit contracts`
- `bdc5d91` — `fix(validation): converge on measured mechanical evidence`
- `eb819c3` — `feat(evals): add deterministic mechanical fixture evaluation`
- `b29bb6a` — `feat(packaging): bind delivery evidence and lifecycle states`
- final docs/handoff marker — the commit containing this file

## Important decisions and honest limits

- Open cylindrical profiles are measured but are not promoted to complete
  holes. This preserves clamp/keyway/cross-port evidence without weakening the
  hole definition.
- A configured critical zone does not establish global wall coverage.
- OBB is always recorded; comparison uses it only when the requirement actually
  declares oriented-bound semantics.
- Duplicate geometry fingerprints are bounded candidate signals. Solids retain
  independent stable identity and are never deduplicated automatically.
- The deterministic threaded-cap fixture measures pitch/handedness with bounded
  0.05 mm sampling and declares that resolution. It is not presented as a
  universal thread metrology engine.
- Onshape receipts prove local byte binding and reported translation status,
  not remote geometry equivalence, physical inspection, or release.
- Goal 3 still owns global-suite and cross-goal installed-provider integration.

The full engineering contract is documented in
`docs/engineering/geometry/MEASURED_GEOMETRY_RELIABILITY.md`.

## Rollback

No migration, owner-data deletion, force operation, external publication, or
history rewrite occurred. Schemas are additive/versioned and compatibility
adapters remain.

Rollback uses ordinary revert commits, newest to oldest: first revert the
commit containing this handoff, then `b29bb6a`, `eb819c3`, `bdc5d91`,
`3ec8ae0`, `f41b9e2`, and `93b78d9`. Do not reset the shared branch. Package and
assembly tests prove failed publication preserves pre-existing output and
removes only the newly staged artifact.

## Final marker

`GOAL 05 COMPLETE`

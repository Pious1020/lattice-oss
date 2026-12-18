# Goal 6 handoff: parametric feature tools 1-21

Status: complete.

Goal 6 adds a versioned parametric document and sketch kernel, real
CadQuery/OpenCascade solid execution, protocol-v1 provider discovery and direct
execution, semantic topology selection, evidence-backed artifact publication,
DFM/DFA fact integration, and a ten-part measured acceptance corpus. Existing
`PartIR` v1 and family-oriented generation APIs remain compatible.

No live model calls were made. No raw Python or JavaScript execution surface was
added. Existing generated-source policy and containment paths were not weakened.

## Owned scope

- `packages/cad-ir/**`
- `packages/cad-generation/**`
- `packages/cad-feature-tools/**`
- `docs/cad-tools/parametric/**`
- this handoff marker

Root manifests, `uv.lock`, apps, CI, and other packages were not edited for this
goal. The pre-existing dirty `uv.lock` had SHA-256
`e7109daec740129eb1c0ed8183aef68c4cb9ce852585570532520693638217ea` both before
and after the exact gates.

## Public tool IDs

| No. | Tool ID | Implemented behavior |
| ---: | --- | --- |
| 1 | `sketch.line` | Finite line on an explicit workplane |
| 2 | `sketch.rectangle` | Center/size and opposite-corner modes |
| 3 | `sketch.circle` | Radius and diameter modes |
| 4 | `sketch.arc` | Three-point, tangent, and center/endpoints modes |
| 5 | `sketch.spline` | Control/interpolation points and continuity metadata |
| 6 | `sketch.offset` | One/both-side offset with stable lineage |
| 7 | `sketch.mirror` | Workplane-axis mirror with stable lineage |
| 8 | `sketch.trim` | Intersection-driven trim with ambiguity diagnostics |
| 9 | `sketch.extend` | Nearest-target extension with ambiguity diagnostics |
| 10 | `sketch.dimension` | Length, horizontal/vertical distance, point distance, angle, radius, and diameter |
| 11 | `sketch.constraint` | Horizontal, vertical, coincident, tangent, equal, parallel, perpendicular, concentric, and fixed |
| 12 | `solid.extrude` | New/add/subtract/intersect, direction, symmetric, two-sided, and draft/taper |
| 13 | `solid.revolve` | Axis/reference and partial/full angle |
| 14 | `solid.sweep` | Polyline/spline/helix path, corrected/Frenet orientation, and solid/surface output |
| 15 | `solid.loft` | Ordered profiles, ruled/smoothed behavior, and solid/surface output |
| 16 | `solid.hole` | Drilled, clearance, tapped, counterbored, countersunk, blind, and through |
| 17 | `solid.thread` | Internal/external, right/left hand, modeled, and explicitly cosmetic |
| 18 | `solid.shell` | Semantic face removal and inward/outward thickness |
| 19 | `solid.fillet` | Semantic edge selection and bounded partial-failure diagnostics |
| 20 | `solid.chamfer` | One/two-distance semantic edge chamfer |
| 21 | `solid.pattern` | Rectangular, circular, and path distribution with seed provenance |

## Parametric document contract

`cad_ir.ParametricDocument` schema version 2 provides stable IDs for documents,
frames, bodies, sketches, nested sketch records, features, selectors, and
outputs. It enforces globally unique IDs, frame/body/sketch references,
feature-dependency integrity, deterministic ordering, and a cycle-free DAG.

Coordinate frames are explicit right-handed orthonormal records. Internal units
are millimetres and degrees. `UnitValue` retains original value, unit, and
conversion factor. Canonical JSON rejects duplicate keys, non-finite values,
unsupported versions, oversized metadata, and unstable references.

`DocumentEngine` edits immutable candidate documents, supports parameter edits
and suppression, recomputes in deterministic dependency order, isolates failed
features and their dependants, promotes only a fully successful candidate, and
supports rollback to an immutable successful generation. A failed recompute
does not mutate the active document. The v1-to-v2 migration and v2 round trip
are tested.

## Sketch solver and geometry

All sketch entities use stable IDs and an explicit workplane. Creation and
editing operations return old-to-new and new-to-old mappings. Validation covers
zero-length entities, invalid radii, degenerate arcs, ambiguous intersections,
self-intersection, and open/closed profile state; construction geometry is
excluded from closure.

The solver reports `under_constrained`, `fully_constrained`,
`over_constrained`, or `invalid`, plus degrees of freedom, redundant records,
and a deterministic minimal conflict set where possible. Solved coordinates are
independently checked against deterministic residual tolerances. The provider
does not convert an over-constrained or invalid sketch into success.

The sketch provider artifact contains the core `ParametricDocument` v2
collections and compatibility aliases. It is validated by
`ParametricDocument` before success and can be passed unchanged into a solid
call using its stable `sketch_id`.

## Solid execution and topology

`cad_generation.feature_kernel` consumes only bounded structured feature data,
canonicalizes it, emits deterministic replay source as an artifact, and executes
the plan through controlled CadQuery/OpenCascade calls in dependency order. It
does not evaluate caller-authored source.

Boolean operation is a structural feature field. Failed features restore the
prior in-memory shape, block dependants, and do not publish a generation.
Pattern features retain their seed dependency and effective boolean mode.

Persisted topology intent uses semantic selectors: stable selector and owning
feature IDs, face/edge/vertex target, geometry predicates, frame/direction,
adjacency or measurements, cardinality, and deterministic disambiguation. Raw
kernel indexes are rejected from provider input. Fresh topology observations may
contain a debug index, but only as non-authoritative evidence. A zero-match or
ambiguous selector stops the affected feature with an actionable diagnostic.

## Provider protocol v1

The package declares exactly one entry point:

```toml
[project.entry-points."lattice.cad_tools.v1"]
feature_kernel = "cad_feature_tools.provider:create_provider"
```

The factory returns a directly instantiable provider with protocol version 1.
It exposes 21 deterministic Draft 2020-12 descriptors. Every descriptor includes
the tool ID/version, category, description, closed input/output schema, risk
class, required capabilities, artifact types, and evidence requirements.

Calls contain `call_id`, `tool_id`, `tool_version`, `arguments`, `workspace`,
`generation`, and `dry_run`. Results always contain `status`, `artifacts`,
`measurements`, `evidence`, `warnings`, `provenance`, and a bounded `error`.

Request validation is depth/item/string bounded, rejects non-finite or
unrepresentable numbers, limits provider pattern work to 256 instances, checks
mode-specific revolve/hole/thread/pattern contracts, validates embedded
document/plan stable IDs and selectors, and rejects raw topology indexes even in
open compatibility IR fields.

Non-dry execution requires an injected absolute, existing, non-symlink artifact
root. The request workspace must resolve inside it. Solid calls allocate a
collision-resistant private directory directly below the authorized workspace,
so a caller-precreated generation symlink is never followed. Discovery and
provider schema dry-runs work without an injected root and do not mutate the
workspace. The solid kernel's own plan dry-run additionally validates stable IDs
and dependency order.

Success is fail-closed. Sketch success requires valid canonical v2 IR, preview,
mapping, profile state, solver status, and passing independent validation. Solid
success requires valid geometry, a typed nonnegative solid count, finite ordered
bounds, a true watertight result for solids, surface applicability when no solid
exists, complete canonical artifacts, STEP/STL where applicable, STEP re-import,
and public normalized STL/glTF verification.

## Artifact and evidence publication

Successful solid plans produce, as applicable:

- canonical feature IR and deterministic replay source;
- STEP, STL, and glTF geometry;
- semantic topology map and preview scene;
- measured bounds, volume, face/solid count, validity, and watertightness;
- feature/call/unit provenance;
- raw DFM facts and a separate DFMA evaluation.

Cad-runner's public exporter and verifiers own geometry validation. Timestamp,
counter, and glTF-name normalization happens only in an unpublished private
directory. The normalized STEP is re-imported; normalized STL and glTF are
re-verified through public APIs. Every payload is then hashed and made read-only,
and `compilation_metadata.json` is written last as the complete bundle commit
marker. A same-filesystem rename is the sole publication operation. No artifact
is read or rewritten after publication.

Surface sweep/loft output reports zero solids and an explicit statement that
watertight-solid evidence is not applicable; it does not publish STEP/STL or
claim watertightness.

## DFM/DFA boundary

The CAD kernel emits observed or explicitly declared facts: process candidates,
material, tolerances, shell/fillet/chamfer values, hole/thread standards and
dimensions, feature counts, candidate approach/build/tool axes, and explicit
evaluability status. Accessibility and support/undercut records say
`not_evaluated` with reason codes when clearance, occlusion, process, build
orientation, or pull-direction analysis has not run. Unnecessary-complexity and
manufacturability conclusions remain unset.

`packages/dfma` is consumed through its public `evaluate_dfma` API. The CAD
adapter does not duplicate its rule database. Raw facts and rule evaluation are
published separately.

The supplied DFM document informed the fact boundary: tolerances,
geometry/material/process capability and standardization (pages 2-3), part-count
questions (pages 4 and 8), parts/fasteners/unnecessary features (page 11),
self-location (page 12), access/visibility/handling (pages 13-14), and
mistake-proofing/single-axis/symmetry guidance (pages 14-15). Those are design
guidelines, not invented proof about a generated part.

## Broad measured acceptance corpus

| Fixture | Geometry/evidence assertion |
| --- | --- |
| Patterned manifold plate | Exact bounds, bounded measured volume, one solid, all four features successful |
| Revolved threaded cap | Valid, watertight single solid and modeled internal subtraction mode |
| Swept pipe | One solid, measured volume, and curved-path Z extent |
| Lofted ergonomic grip | One solid and exact loft height |
| Flanged shaft | Exact bounds and analytic volume |
| Pulley | Exact bounds, one solid, and measured post-bore volume |
| Curved hook | Curved X/Z bounds, measured volume, and watertightness |
| Shelled instrument body | Exact bounds, analytic wall volume, and DFM wall fact |
| Revolved knob | Axisymmetric bounds, one solid, and measured post-bore volume |
| Multi-feature mounting bracket | Exact bounds, one solid, reduced post-hole volume, and watertightness |

## Verification

Exact lint gate:

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  CARGO_TARGET_DIR=/tmp/lattice-goal-06-cargo \
  uv run ruff check \
  packages/cad-ir packages/cad-generation packages/cad-feature-tools
```

Result: passed, `All checks passed!`.

Exact test gate:

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  CARGO_TARGET_DIR=/tmp/lattice-goal-06-cargo \
  uv run pytest -q \
  packages/cad-ir packages/cad-generation packages/cad-feature-tools
```

Result: 240 passed. The only test warnings are 14 CadQuery `save` API
deprecation `FutureWarning`s.

Collected test distribution:

- `packages/cad-feature-tools`: 73 tests, including direct execution for every
  tool ID, entry-point loading, schema/security failures, shared sketch-to-solid
  flow, and solid evidence publication;
- new parametric tests in `packages/cad-ir`: 60 tests across document,
  constraints, and sketch geometry, plus the existing package suite;
- `packages/cad-generation`: 57 tests, including 45 feature-kernel tests and the
  ten-part measured corpus.

Both exact gates ran without `--no-sync`. `uv.lock` remained byte-for-byte
unchanged.

## Commits

- `6738cd9` — `feat(cad-tools): add protocol v1 provider descriptors`
- `8164700` — `feat(cad-ir): add parametric sketch and feature DAG`
- `412abd2` — `feat(cad): execute solid features twelve through twenty-one`
- `e133406` — `fix(cad): seal stable evidence-backed generations`
- `5281611` — `feat(cad-tools): execute stable parametric tools`
- final docs/handoff marker — the commit containing this file

## Honest limits

- Exact line/arc trim and extend and circle trim are implemented. Exact spline
  trim/extend returns `unsupported_geometry`; it is not approximated. Spline
  offset and mirror remain supported with lineage.
- The deterministic solver covers the stated dimension/constraint set; it is
  not presented as a general nonlinear CAD solver. Unsupported or inconsistent
  systems fail with diagnostics.
- Path-pattern `align_to_path` records a warning and preserves seed orientation;
  it does not claim per-instance tangent reorientation.
- Cosmetic threads are metadata only and explicitly say so. Only the modeled
  path claims thread geometry.
- Surface output does not claim solid-only exports or watertightness.
- DFM accessibility, support, undercut, and unnecessary-complexity conclusions
  remain `not_evaluated`/unset until process-specific evidence exists.
- Deterministic artifact hashes are guaranteed for the same canonical plan and
  backend/toolchain; an OpenCascade exporter upgrade may legitimately change
  bytes and measurements.

## Rollback

All changes are additive and committed in reversible milestones. No destructive
migration ran. If rollback is required, create normal revert commits newest to
oldest for the hashes above; do not reset the shared tree. Runtime recompute
rollback is separately covered by immutable generation tests.

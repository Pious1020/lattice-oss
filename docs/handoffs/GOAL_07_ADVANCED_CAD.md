# Goal 7 handoff — advanced CAD and assembly tools 22–36

Date: 2026-07-15  
Branch: `main`  
Integration sentinel: Goal 3  
Status: implementation complete; scoped gates pass

## Delivered

- Added `packages/advanced-cad` with persistent subdivision control cages,
  transactional form edits, surface patch/thicken/stitch operations, inspection,
  construction geometry, a direct provider, and Goal 6 runtime adapters.
- Added assembly components, frames, interfaces, rigid/revolute/prismatic and
  as-built joints, limits, deterministic forward kinematics and drive samples,
  order-independent closed-loop DOF evidence, contact sets, swept first-contact
  refinement, exclusions, and exact checks where supported.
- Added inspection for measurements, topology-proven volume/center of mass,
  section loops and SVG previews, cavity/wall evidence, and transformed
  multi-solid interference with contact/penetration separation.
- Added capability planning for arbitrary component/feature/tool DAGs. Unknown
  IDs, extra/invalid arguments, dishonest tiers, cycles, undeclared tool-node
  references, and fabricated attachment bindings fail closed. Tests use fake
  models.
- Added assembly DFM/DFA analysis with optional `packages/dfma` consumption,
  strict three-question minimum-part-count logic, complete-evidence findings,
  quantity handling, and explicit `not_evaluated` outcomes.
- Added technical documentation under `docs/cad-tools/advanced` and acceptance
  fixtures covering every required scenario. Every tool ID 22–36 has a real
  descriptor/execution test.

## Important implementation boundaries

- Form/Sculpt is deterministic Catmull-Clark subdivision-to-mesh with optional
  closed-manifold CadQuery/OCP faceted BREP conversion. It is not labeled as a
  Fusion T-Spline. Conversion records tolerance, estimated error, topology, and
  diagnostics.
- Patch and thicken are discrete surface operations. Stitching or thickening is
  called watertight only after free-edge, manifold, orientation, component, and
  signed-volume checks.
- Contact uses world-AABB broad phase and analytic sphere/sphere or supported
  axis-aligned-box checks. Unsupported rotated geometry remains labeled
  approximate; it is not presented as exact collision evidence.
- Consistent closed loops use instantaneous constraint-Jacobian rank. An
  inconsistent closure reports unknown DOF and raises in strict solve mode.
- Stable IDs are not treated as part-type facts. Partial fastener, adjustment,
  hardware, physical, or process evidence cannot produce a pass.
- Production volume is recorded only as a suitability heuristic. No handling
  time, labor cost, supplier capability, assembly efficiency, or universal
  automation cutoff is invented.

## Goal 6 protocol compatibility

`packages/advanced-cad/pyproject.toml` declares 15 entries in the
`lattice.cad_tools.v1` entry-point group. Each entry returns the dependency-free
`(descriptor mapping, handler)` record admitted by Goal 6. The schemas, semantic
versions, tool numbers, risk classes, timeouts, containment fields, and result
envelopes are validated directly against Goal 6's actual contracts in
`test_runtime_protocol.py`.

The runtime bridge retains typed DAG results by call ID only within one design
generation and clears them on generation change. A trusted host can seed imported
bodies or an assembly binding. No handler derives an import, path, process, or
network target from model text.

## DFM/DFA source decision

The owner-supplied 15-page handout *Design For Manufacturing/Assembly (DFM, DFA,
DFMA)* was text-extracted and visually reviewed. Its three separation questions
are the only basis for the theoretical minimum part count: required relative
motion, fundamentally different material, and required separation for assembly
or service. The handout's production-volume examples remain heuristics. Manual
efficiency requires measured handling/insertion times, so this implementation
does not calculate it from invented values.

## Verification

Both required commands were run with all three model keys removed and
`CARGO_TARGET_DIR=/tmp/lattice-goal-07-cargo`:

```text
uv run ruff check \
  packages/design-planner packages/assembly-graph \
  packages/assembly-composer packages/advanced-cad

PASS — All checks passed.
```

```text
uv run pytest -q \
  packages/design-planner packages/assembly-graph \
  packages/assembly-composer packages/advanced-cad

PASS — 192 passed, 1 expected skip. The skip is the pre-existing
ZAI_API_KEY-gated live smoke; the only warning is the existing Starlette/httpx
deprecation warning.
```

The final acceptance commands emitted only the existing warning that the
repository contains a `packages/.DS_Store` non-directory workspace match.

## Process deviation

Before the required scrubbed gates, a preliminary direct full-suite invocation
inherited the shell's `ZAI_API_KEY`; consequently the pre-existing
`test_live_headphone_smoke_behind_zai_key` executed instead of skipping. Goal 7
code itself makes no live calls, and every acceptance/proof run used the exact
key-scrubbed commands above. This deviation is recorded rather than concealed.

A shared-index race also briefly included the assembly slice in another goal's
commit. That agent restored its scope with a normal follow-up commit; the slice
then landed cleanly as `586a62c`. No history was rewritten.

## Commits

- `a6bbf23` — `feat(surface): add subdivision and surface repair tools`
- `586a62c` — `feat(assembly): add joints drive and contact`
- `a95b3fa` — `feat(inspection): add measurement and section tools`
- `89275b0` — `style(inspection): normalize runtime provider`
- `811fcd6` — `feat(planner): plan arbitrary capability compositions`
- `1aa47b5` — `feat(dfma): evaluate assembly-oriented design facts`
- `8a48cc5` — `docs(cad): document advanced tool boundaries`

## Goal 3 integration notes

- Refresh the root workspace lock after all provider goals land. Goal 7 did not
  commit `uv.lock` or the root project file.
- Add the 15 exact advanced-CAD entry-point name/value pairs to the trusted host
  allowlist used for automatic Goal 6 discovery.
- Preserve tool numbers 22–36 and IDs `advanced_cad.*`; the planner registry and
  provider descriptors are tested against those stable numbers.
- Goal 8 may seed generation-scoped imported bodies and assemblies through
  `runtime_bridge.bind(...)`; direct operation tests do not depend on Goal 8.

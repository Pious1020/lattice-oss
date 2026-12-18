# Governed 2.5D CAM workspace

The CAM workspace produces deterministic planning and replay evidence for universal tools 39–45. It does not approve manufacturing. Every plan, neutral G-code file, simulation report, DFM report, and SVG carries:

- `approval_state: unapproved`
- `machine_ready: false`
- `human_manufacturing_approval_required: true`

G-code existence is never treated as evidence that a program is safe or ready for a machine.

## Trusted inputs

`CamWorkspace` is an immutable selection of explicit, versioned facts:

- a source geometry artifact bound by opaque ID, generation, and full SHA-256;
- a measured `MachiningRegion` bound to that same artifact digest and an explicit +Z 2.5D plane;
- machine axis envelope, spindle/feed limits, rapid rate, coolant modes, and supported cycles;
- box stock, material fact, WCS transform, fixtures, and an optional target;
- cutting tools with diameter, flute/stickout/overall lengths, shank, holder sections, and supported operations;
- stock-top, retract, and safe heights;
- path tolerance, simulation resolution, and finish allowance;
- an exact static postprocessor ID, version, digest, and capability list.

All public identifiers are bounded opaque values. Public schemas and results never include local paths. A region is rejected if its source digest differs from the workspace source. A prior plan is rejected if its workspace digest or generation is stale.

`CamCatalog` is the mandatory immutable host catalog for machines, tools, materials, and postprocessors. Resolution requires an exact ID/version/full-digest match; `CamToolService` refuses construction without the catalog and verifies every selected workspace definition before registration.

The first implementation is deliberately bounded to +Z, right-handed, millimetre 2.5D work. Strategies that need exact compensation currently require rectangular UV loops. Unsupported planes, controller compensation, postprocessors, cycles, tool kinds, or geometry fail closed.

## Neutral planning operations

The source of truth is immutable neutral TPIR (`ToolpathPlan`), not G-code. Motions have explicit order, operation/tool IDs, WCS start and end, rapid/feed/plunge/arc/helix kind, feed, phase, and arc centre/direction where applicable.

| Tool | ID | Deterministic boundary |
| --- | --- | --- |
| 39 | `cam.face` | Parallel or zigzag offsets, stepover, stock allowance, and explicit lead-in/lead-out motion |
| 40 | `cam.adaptive_2d` | Bounded radial engagement, optimal load, stepdown, ramp/helix entry, island clearance, and prior-operation rest references |
| 41 | `cam.pocket_2d` | Island-aware offset passes or island-free rectangular spiral, depth levels, finish allowance, and finish passes |
| 42 | `cam.contour` | Computer-side inside/outside compensation, multiple depths, leads, explicit tab lifts, and finish allowance/pass |
| 43 | `cam.bore` | Flat-end-mill suitability, circular/helical interpolation, diameter/depth/pitch, rough allowance, and finish circle |
| 44 | `cam.drill` | Typed spot/drill/peck/tap/ream cycles where machine and post declare support, deterministic hole ordering, and explicit retract moves |
| 45 | `cam.simulate` | Bounded deterministic voxel replay and evidence artifacts |

Adaptive “rest” IDs bind the selected measured region to prior operation evidence; the planner does not infer undeclared residual geometry. Feeds, spindle speed, coolant, tools, stock, and capabilities must be supplied. The planner never recommends or invents them.

Before a plan is returned, the cutter and declared holder sections are swept against every declared fixture. An intersection rejects the plan. Replay still performs independent collision checks and can inspect externally constructed neutral plans.

## Static postprocessor boundary

`PostprocessorRegistry` contains code-owned definitions only. The initial `lattice.neutral.metric.absolute` post emits an ASCII allowlist of comments plus `G0`, `G1`, `G2`, `G3`, `G17`, `G21`, and `G90`. No model text, template path, macro, arbitrary code, shell, network, or plugin is executed.

`postprocess_plan()` requires an exact registered ID/version/digest and validates its own result with `validate_safe_gcode()`. The generated file prominently states that it is unapproved and not for direct machine execution.

## Voxel replay evidence

`simulate_plan()` uses the declared resolution and refuses grids over 2,000,000 voxels. It samples each motion no farther apart than half a voxel, conservatively expands a cutter by half a voxel-cell diagonal, and checkpoints cancellation/generation in long loops.

The report includes:

- initial, removed, remaining, and gouged voxel counts when a target exists;
- `not evaluated`/unknown evidence when a target is absent;
- cutter/holder-to-fixture and holder-to-stock collisions;
- rapid-to-stock intersections and traversing rapids below retract height;
- machine-envelope/axis-limit violations after the declared WCS transform;
- separate rapid, feed, and plunge lengths;
- nominal motion time from declared rapid/feed values;
- declared assumptions, resolution, error bound, issues, and a deterministic replay digest.

The cylinder and box approximations are intentionally named in the assumptions. Time excludes acceleration, dwell, tool changes, spindle ramp, and operator activity. A clean replay is evidence only; it is not approval or a safety certification.

The simulation handler publishes two generation-bound opaque artifacts: canonical JSON evidence and a local-only SVG top view. The SVG embeds no scripts, remote assets, or host paths.

## DFM adapter

`evaluate_cam_dfm()` passes only explicit workspace/plan facts to `packages/dfma`: material standard status, process capability, bilateral functional tolerance, one represented part, and represented operations. It adds CAM-specific findings for explicit standard-tool flags, represented setup/reorientation count, and nominal access issues from matching simulation evidence.

Missing facts remain `not_evaluated`; a missing DFM package remains `unavailable`; evaluator failure remains `execution_error`. The adapter does not infer shop capability, cutting parameters, cost, worker safety, complete setup count, assembly effects, or approval.

## Host integration

The host constructs a generation-bound artifact publisher, then injects it into `CamToolService`:

```python
from engineering_workspaces.cam import CamToolService, build_cam_tools

service = CamToolService(artifact_store, catalog=host_cam_catalog)
service.register_workspace(workspace)
for registered in build_cam_tools(service):
    registry.register(registered.descriptor, registered.handler)
```

Exported integration surfaces are:

- `cam_descriptors()` — exact descriptors 39–45, version `1.0.0`;
- `CamToolService` — trusted workspace/plan state and generation checks;
- `build_cam_tools(service)` — seven `RegisteredTool` records for `ToolRuntime`;
- `plan_operation()`, `simulate_plan()`, and `evaluate_cam_dfm()` — direct governed workflow APIs;
- `build_cam_scene()` and `render_cam_svg()` in `virtual_cad.cam` — deterministic visual evidence.

Planning descriptors are classified `manufacturing`, simulation is `analysis`, and none require preapproval merely to produce unapproved evidence. Promotion to a machine-execution boundary is explicitly outside this workspace.

## Scoped verification

Run without live model keys:

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  PYTHONPATH=packages/engineering-workspaces:packages/tool-runtime:packages/model-router:packages/dfma:packages/virtual-cad \
  .venv/bin/pytest -q packages/engineering-workspaces/tests/test_cam*.py packages/virtual-cad/tests/test_cam_scene.py

.venv/bin/ruff check \
  packages/engineering-workspaces/engineering_workspaces/cam \
  packages/engineering-workspaces/tests/test_cam*.py \
  packages/virtual-cad/virtual_cad/cam.py \
  packages/virtual-cad/tests/test_cam_scene.py
```

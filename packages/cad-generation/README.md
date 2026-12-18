# cad-generation

Compiles a `PartIR` object into a deterministic, executable CadQuery Python script.

It also provides the protocol-v1 solid feature kernel for tools 12-21.  The
kernel accepts either a plain canonical mapping or a
`cad_ir.parametric.ParametricDocument`, executes real CadQuery/OpenCascade
geometry, and preserves the legacy `PartIR` compiler unchanged.

## Public Modules & Functions

- **`cad_generation.codegen`**: Emits complete, self-contained Python CadQuery code from PartIR.
  - `generate_script(ir)`: Returns the string representation of the generated CadQuery script.
  - `ir_hash(ir)`: Returns a stable 16-character SHA-256 slice of the canonicalized IR.
- **`cad_generation.feature_kernel`**: Executes extrude, revolve, sweep, loft,
  hole, thread, shell, fillet, chamfer, and pattern feature nodes.
  - `execute_feature_plan(plan, workspace=None, generation=None, dry_run=False)`
    returns a `FeatureExecutionResult` with canonical IR, deterministic source,
    artifacts, measurements, semantic topology, preview data, raw DFM facts,
    the separate public `dfma.evaluate_dfma` result, evidence, provenance,
    feature modes, warnings, and bounded diagnostics.
  - `build_feature_shape(plan)` returns native CadQuery geometry or raises a
    typed `FeatureExecutionError`.
  - `canonicalize_feature_plan(plan)` and `generate_feature_source(plan)` freeze
    deterministic replay inputs.
- **`cad_generation.topology`**: Resolves semantic face/edge/vertex selectors
  from geometry, direction, dimensions, ownership, and deterministic
  disambiguation. Raw OpenCascade indexes are output-only diagnostics.

## Solid feature mapping

| Tool | Kind | Principal parameters |
| --- | --- | --- |
| 12 | `extrude` / `solid.extrude` | `profile`, `distance[_mm]`, `direction`, `operation`, `symmetric`, two-sided distances, draft/taper |
| 13 | `revolve` / `solid.revolve` | `profile`, axis/reference, `angle[_deg]`, `operation` |
| 14 | `sweep` / `solid.sweep` | `profile`, `path`, corrected/transport/Frenet orientation, solid/surface result |
| 15 | `loft` / `solid.loft` | ordered `profiles`, ruled/smoothed transition, solid/surface result |
| 16 | `hole` / `solid.hole` | drilled/clearance/tapped/countersunk/counterbored, diameter, centers, through/blind depth |
| 17 | `thread` / `solid.thread` | internal/external, modeled/cosmetic, diameter, pitch, length, handedness |
| 18 | `shell` / `solid.shell` | semantic removed faces, inward/outward thickness |
| 19 | `fillet` / `solid.fillet` | radius and semantic edge selector |
| 20 | `chamfer` / `solid.chamfer` | one/two distances and semantic edge selector |
| 21 | `pattern` / `solid.pattern` | seed feature, rectangular/circular/path distribution, count/spacing/angle |

Successful solid publication delegates to
`cad_runner.topology_exporter.export_geometry_bundle`, verifies STEP re-import,
and normalizes exporter timestamps/counters/UUIDs before resealing hashes so
STEP, STL, glTF, topology, source, evidence, and provenance artifacts are
byte-deterministic for the same plan and backend version. Surface outputs do
not claim watertightness and do not use the solid-only exporter.

## Usage

```python
from cad_generation import generate_script, ir_hash

script_str = generate_script(part_ir)
script_hash = ir_hash(part_ir)
```

## Testing

```bash
uv run pytest -q packages/cad-generation
```

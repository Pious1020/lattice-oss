# Parametric CAD feature kernel

Goal 6 adds a general, versioned parametric path alongside the existing
family-oriented `PartIR` v1 compiler. It is split into three public packages:

- `cad_ir` owns the canonical `ParametricDocument` v2, sketch records, solver,
  semantic selector records, and immutable generation engine.
- `cad_generation` owns controlled CadQuery/OpenCascade execution for solid
  tools 12-21, semantic topology observation, validation, and artifact export.
- `cad_feature_tools` owns protocol-v1 discovery, schemas, validation, and
  direct request execution through the `lattice.cad_tools.v1` entry-point group.

The old `PartIR` v1 and `cad_generation.generate_script` APIs remain available.

## Tool catalog

| No. | Tool ID | Behavior |
| ---: | --- | --- |
| 1 | `sketch.line` | Finite line between two workplane points |
| 2 | `sketch.rectangle` | Center/size or opposite-corner construction |
| 3 | `sketch.circle` | Radius or diameter construction |
| 4 | `sketch.arc` | Three-point, tangent, or center/endpoints arc |
| 5 | `sketch.spline` | Control or interpolation points with continuity metadata |
| 6 | `sketch.offset` | One- or two-sided offset with old/new ID mapping |
| 7 | `sketch.mirror` | Stable-ID mirror around a workplane axis |
| 8 | `sketch.trim` | Intersection-driven trim with ambiguity diagnostics |
| 9 | `sketch.extend` | Nearest-target extension with ambiguity diagnostics |
| 10 | `sketch.dimension` | Linear, point, angular, radius, and diameter dimensions |
| 11 | `sketch.constraint` | Geometric constraints with solver evidence |
| 12 | `solid.extrude` | Boolean/new, symmetric, two-sided, and tapered extrusion |
| 13 | `solid.revolve` | Partial/full revolve around an axis/reference |
| 14 | `solid.sweep` | Corrected or Frenet sweep, solid or surface |
| 15 | `solid.loft` | Ordered ruled/smoothed loft, solid or surface |
| 16 | `solid.hole` | Drilled, clearance, tapped, counterbored, or countersunk cut |
| 17 | `solid.thread` | Internal/external, modeled or explicitly cosmetic thread |
| 18 | `solid.shell` | Inward/outward shell with semantic face removal |
| 19 | `solid.fillet` | Semantic edge fillet with partial-failure diagnostics |
| 20 | `solid.chamfer` | One/two-distance semantic edge chamfer |
| 21 | `solid.pattern` | Rectangular, circular, or path pattern with seed provenance |

## Canonical document and generations

`ParametricDocument` v2 uses globally stable IDs for documents, frames, bodies,
sketches, entities, dimensions, constraints, features, selectors, and outputs.
Frames are explicit right-handed coordinate systems. Length and angle values are
canonicalized to millimetres and degrees while preserving the authored value and
unit in `UnitValue` provenance.

Features form a deterministic DAG. `DocumentEngine` performs copy-on-write
parameter edits and suppression, evaluates independent branches when possible,
and promotes only a fully successful candidate generation. A failed recompute
cannot mutate the active document. Previously successful immutable snapshots can
be selected with `rollback`. JSON loading rejects duplicate keys, non-finite
numbers, oversized payloads, and unsupported schema versions; the v1-to-v2
migration is explicit and tested.

## Sketch solving and validation

Every direct sketch operation returns canonical sketch IR, a preview scene,
stable entity lineage, profile state, reference bounds, and solver evidence.
The returned artifact contains the shared `ParametricDocument` v2 collections,
so a solid feature can reference the produced stable `sketch_id` without a
client rebuilding or flattening the profile.
The solver distinguishes `under_constrained`, `fully_constrained`,
`over_constrained`, and `invalid`; reports degrees of freedom; identifies
redundant records and a minimal conflict set when possible; and independently
recomputes residuals using deterministic tolerances. An unsolved sketch is never
reported as accepted. Construction geometry is excluded from profile closure.

Exact line/arc trim and extend and circle trim are supported. Spline trim/extend
return `unsupported_geometry` rather than approximating a result. Spline offset
and mirror retain explicit lineage.

## Solid execution and evidence

The solid kernel canonicalizes a feature plan before execution, generates a
controlled deterministic replay module, and executes features in dependency
order. Failed features restore the last valid in-memory shape and block their
dependants without publishing the failed generation.

Solid publication uses the public cad-runner validation/export surface. A
successful solid plan publishes canonical IR, deterministic source, STEP, STL,
glTF, topology observations, preview data, evidence, provenance, DFM facts, and
DFMA evaluation. Measurements include bounds, volume, face/solid count,
validity, and watertightness. STEP is re-imported and checked. Exporter-generated
timestamps, counters, and glTF names are normalized before artifacts are hashed,
so identical plans on the same backend produce identical bundle hashes.
Normalization happens only in the unpublished private directory. The normalized
STEP, STL, and glTF are re-verified through public cad-runner APIs, every payload
is hashed and made read-only, and `compilation_metadata.json` is written last as
the complete bundle commit marker. A same-filesystem rename is the only
publication operation.

Surface sweep/loft results are measured but truthfully report zero solids and no
watertight-solid claim; solid-only bundle export is not applicable to them.

## Topological naming

Persisted selectors describe intent using the owning feature, target kind,
geometry class, frame/direction, adjacency, dimensions, cardinality, and a
deterministic disambiguator. Current OpenCascade topology is observed afresh for
each generation. Raw edge/face/vertex indexes can appear only in diagnostic
observations and are rejected from provider requests. A selector with zero or
multiple matches fails that feature with a bounded diagnostic instead of
choosing arbitrary geometry.

See [PROVIDER_V1.md](PROVIDER_V1.md) for the request contract and
[DFM_INTEGRATION.md](DFM_INTEGRATION.md) for the facts/evaluation boundary.

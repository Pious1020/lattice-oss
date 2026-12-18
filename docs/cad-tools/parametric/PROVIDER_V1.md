# CAD tools provider protocol v1

The package `lattice-cad-feature-tools` declares one entry point:

```toml
[project.entry-points."lattice.cad_tools.v1"]
feature_kernel = "cad_feature_tools.provider:create_provider"
```

The factory returns a directly usable provider with `protocol_version == 1` and
provider ID `lattice.parametric.cadquery`. It does not depend on the future tool
runtime.

## Discovery

`provider.descriptors()` returns 21 deterministic mappings. Each descriptor
contains `tool_id`, semantic version, category, description, Draft 2020-12 input
and output schemas, risk class, required capabilities, artifact types, and
evidence requirements. Returned descriptor objects are isolated copies;
`canonical_descriptors()` provides byte-stable sorted JSON for hashing.

## Request envelope

```json
{
  "call_id": "call-extrude-001",
  "tool_id": "solid.extrude",
  "tool_version": "1.0.0",
  "arguments": {
    "feature_id": "feature-base",
    "profile": {"type": "rectangle", "width_mm": 20, "height_mm": 10},
    "distance": 5,
    "operation": "new"
  },
  "workspace": "/trusted/runtime/workspace",
  "generation": "generation-001",
  "dry_run": false
}
```

For non-dry execution the runtime constructs the provider with an existing
absolute, non-symlink `artifact_root`. The request workspace must resolve to that
root or one of its descendants; a default entry-point instance without an
injected root rejects non-dry calls. For a solid call, the provider atomically
allocates a collision-resistant private directory beneath the authorized
workspace; it never follows a caller-precreated generation component. The
kernel publishes `<private-directory>/<generation>` with one same-filesystem
rename. The workspace is a trusted runtime capability, not a user-authored
model field.

The envelope and tool arguments are closed schemas. Validation is bounded by
depth, item count, and string length; rejects non-finite numbers and unsupported
fields; enforces conditional construction modes; and recursively rejects raw
topology index keys. Pattern counts are work-bounded, destructive features
require exactly one prior plan/document, and mode-specific hole, revolve, and
pattern combinations are validated before execution. Provider-level `dry_run` validates the closed request
schema without executing geometry or mutating the workspace. The solid kernel's
plan dry-run additionally checks stable IDs and dependency order.

Solid calls can include an existing canonical `plan` (or document mapping). New
features append immutably. Replacing an existing stable feature ID requires both
`replace_existing: true` and a matching `base_generation`; accidental duplicate
IDs fail. Boolean operation is a structural feature field, not hidden inside
backend-only parameters.

Sketch calls can start a new document or pass the prior returned canonical
artifact. The artifact includes valid `ParametricDocument` v2 frame/body/sketch
collections plus compatibility aliases, and can be passed unchanged to a solid
call that references its stable `sketch_id`. Modifying tools 6-11 require the
prior document. Every sketch has an explicit workplane; the provider supplies a
recorded world-XY frame only when the caller starts a new sketch without
overriding it.

## Response envelope

Every return value has exactly these fields:

```json
{
  "status": "success",
  "artifacts": {},
  "measurements": {},
  "evidence": {},
  "warnings": [],
  "provenance": {},
  "error": null
}
```

Statuses are `success`, `dry_run`, or `failure`. Errors are bounded JSON objects
without tracebacks. Non-dry success is accepted only from an exact backend
`success` status and fails closed if its published proof is incomplete.

Sketch success requires canonical IR, preview data, stable entity mapping,
profile state, solver status, and passing independent validation. Solid success
requires canonical IR/source, topology and preview data, raw DFM facts, separate
DFMA evaluation, bounds, solid count, validity/watertight evidence, and an
artifact manifest. Solid outputs additionally require STEP and STL plus verified
STEP re-import. They also publish `profile_compilation` evidence. Sketch-backed
features identify exact `lattice_profile_compiler_v1` records, stable
feature/sketch/entity IDs, curve-kind and construction counts, loop/hole counts,
profile area and tolerance, and pinned CadQuery/OCP versions. Inline primitive
profiles report that compilation as not applicable. Surface outputs instead
require an explicit applicability note.

Provider result provenance binds the call, tool/version, generation, provider,
feature-plan hash, canonical units, and per-feature execution provenance.

## Semantic selector example

```json
{
  "id": "selector-base-vertical-edges",
  "owner_feature_id": "feature-base",
  "target_kind": "edge",
  "predicates": [
    {"kind": "geometry_class", "value": "line"},
    {"kind": "axis_parallel", "direction": [0, 0, 1], "tol_deg": 0.1}
  ],
  "cardinality": "all"
}
```

For `exactly_one`, a disambiguator can select an extremum along a direction,
the nearest item to a point, or the largest/smallest measured candidate. A
selector that becomes ambiguous after an edit stops the affected feature.

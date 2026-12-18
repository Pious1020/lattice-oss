# CadQuery 2.8 kernel-depth audit

This audit records the July 2026 decision for the first deeper CadQuery slice.
It compares what CadQuery/OpenCascade can do with what Lattice can reach through
its structured parametric path. Method counts and recipe-corpus examples are not
treated as product capability.

## Verified baseline

- `uv.lock` resolves CadQuery 2.8.0 and `cadquery-ocp` 7.9.3.1.1; the loaded
  runtime reports OCP 7.9.3.1.
- The audited upstream source is CadQuery tag `v2.8.0`, commit
  [`fb4c6d4`](https://github.com/CadQuery/cadquery/tree/fb4c6d41863aee270c46ab64397f0d2675e74be0).
  Its [release notes](https://github.com/CadQuery/cadquery/blob/fb4c6d41863aee270c46ab64397f0d2675e74be0/changes.md)
  make the free-function API stable while retaining `History` as experimental.
- `ParametricDocument` v2 already stores stable-ID lines, circles, arcs, splines,
  construction geometry, frames, bodies, sketches, features, selectors, and a
  dependency DAG.
- Solid tools 12--21 execute native CadQuery/OpenCascade geometry and publish
  sealed STEP/STL/glTF plus validity, watertightness, bounds, volume, topology,
  SHA-256 identities, and verified STEP re-import.
- The missing bridge is `_sketch_profile`: it accepts only one circle or an
  already ordered line loop. Entity serialization is stable-ID sorted, so even
  a valid line loop can fail when lexical ID order differs from connectivity.
  Curved, multi-loop, and construction-bearing sketches represented by the IR
  therefore fail before reaching the kernel.

## Capability matrix

| Candidate | CadQuery 2.8 / OCP on host | Lattice IR / schema | Provider / runtime reachability | Actual kernel execution | Lineage / recompute | Artifact / measured evidence | Reusable complex breadth |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Stable sketch-profile compiler | Exact edges, wires, planar faces, curve interpolation, wire sorting, and validity checks are available | Already rich: stable-ID line, circle, arc, spline, construction flag, frame, and sketch references | `solid.extrude` already accepts an unchanged provider sketch artifact by `sketch_id`; the same internal adapter feeds revolve, sweep, and loft | **Gap:** only one circle or ID-ordered lines currently compile | Authored entity IDs survive parameter edits, but profile connectivity is not derived independently of order | Existing sealed geometry path is strong; profile compilation decisions are not yet recorded | **Highest:** curved outlines, holes, ergonomic sections, manifolds, and topology-changing recompute become available to every profile consumer |
| Free-function `History` lineage | `fuse`, `cut`, `intersect`, `loft`, `offset`, `prism`, and others expose generated/modified/deleted mappings; upstream marks History experimental | Semantic selectors and owner feature IDs exist | Existing feature tools reach the affected operations | Native and feasible, but unused | **Gap:** current owner snapshots use exact post-feature fingerprints, not generated/modified lineage | Existing topology artifact can carry normalized relations, never native objects or indexes | High reliability leverage, but it cannot make currently rejected structured profiles executable |
| Rich free-function loft/sweep/prism/split/offset | Stable free functions expose continuity, parametrization, degree, auxiliary spines, cap policies, split, offset, and context-aware prism | Current feature parameters cover only part of those controls | Several provider schemas need bounded new modes and keep policies | Loft currently uses direct OCP with shallow controls; other operations are partial or absent | History can accompany most, but selector policies for split and up-to-face need design | Export path is reusable once output/keep semantics are bounded | High, after the profile bridge exists |
| Native assembly constraints | CadQuery has a nonlinear constraint solver and assembly export | Assembly graphs exist outside the parametric feature document | Advanced tools expose assembly operations | Native solver exists, but determinism depends on constraint order and initial pose | Stable component names are possible; solved poses are derived | STEP occurrence metadata needs Lattice normalization | Valuable but cross-package and not the narrowest reliable overnight slice |
| Analytic surface/cap replacement | Native fill, cap, offset, loft, and sewing operations exist | Advanced surface contracts currently describe mesh/discrete approximations | Advanced provider is reachable | **Gap:** several paths deliberately build triangle fans or faceted shells | Surface subshape identity and repair policy are not defined | Advanced runtime does not yet publish the solid artifact proof used here | Valuable, but requires a separate approximation-tier and artifact-contract migration |
| Text / engraving | Native text and projection are available | No hermetic font identity contract | New bounded schemas and assets required | Kernel-native once a font is resolved | Recompute is straightforward after font identity is stable | System-font lookup is host-dependent and breaks deterministic evidence | Useful feature, lower root leverage until a font asset is content-bound |

The relevant upstream behavior is documented in the pinned
[Sketch guide](https://github.com/CadQuery/cadquery/blob/fb4c6d41863aee270c46ab64397f0d2675e74be0/doc/sketch.rst),
[free-function guide](https://github.com/CadQuery/cadquery/blob/fb4c6d41863aee270c46ab64397f0d2675e74be0/doc/free-func.rst),
and [free-function tests](https://github.com/CadQuery/cadquery/blob/fb4c6d41863aee270c46ab64397f0d2675e74be0/tests/test_free_functions.py).
CadQuery's singular selectors and unordered set operations are not used as a
persisted identity contract; Lattice semantic selectors remain authoritative.

## Decision: stable sketch profile compiler

The selected capability is `lattice_profile_compiler_v1`: compile a persisted
parametric sketch into exact planar OpenCascade wires and one validated face
region before a solid feature runs.

The compiler contract is:

1. Ignore entities explicitly marked `construction`; record their count.
2. Build exact line, circle, arc, and supported spline edges in the sketch
   frame, including composed parent frames. Arc direction, declared sweep, and
   source-mode through-point or tangent intent are preserved, including major
   arcs.
3. Join open curve entities by geometric endpoints within the recorded sketch
   tolerance, independent of payload or stable-ID order. Stable IDs are used
   only for deterministic traversal and diagnostics, never to invent geometry.
4. Require every connected endpoint node to have degree two. Open and branched
   profiles fail with typed diagnostics.
5. Validate each closed wire through OpenCascade, classify one outer boundary
   plus nested holes, and reject disjoint outer regions, self-intersections, or
   ambiguous nesting rather than silently selecting a body.
6. Return one validated material face through the existing
   `_profile_workplane` path so extrude, revolve, sweep, and loft share one
   compiler. Existing inline profile forms and the single-circle/rectangle
   behavior remain compatible.
7. Publish canonical `profile_compilation_v1` evidence: feature/sketch stable
   IDs, curve-kind counts, excluded construction count, loop/hole counts,
   tolerance, exact-kernel status, and CadQuery/OCP toolchain versions. Native
   objects, kernel enumeration order, and host paths never enter the artifact.

No `ParametricDocument` migration is needed: this makes already-valid authored
records executable and does not reinterpret their stored fields. The kernel
version changes because accepted geometry and artifact hashes can change. All
compiled topology and measurements remain derived state and must be invalidated
when the sketch, frame, consuming feature, dependency, or toolchain changes.

The provider's public tool version remains 1.0.0 because requests, tool IDs,
response envelope, and advertised required-evidence list are unchanged.
`profile_compilation` is an additive response member and an internal backend
success check. Kernel/artifact behavior is separately versioned at 1.1.0.

The current direct-OCP loft adapter consumes one outer wire per station. It now
uses mixed-curve compiled outer wires, but rejects compiled holes with
`unsupported_profile_holes` instead of silently dropping them. Hole-preserving
loft remains part of the deferred free-function loft migration.

## Acceptance boundary

The capability counts only when exercised through a normal closed provider
request and the immutable document/feature DAG. Acceptance includes:

- a curved, perforated profile containing mixed lines/arcs or splines, multiple
  inner circles, and construction geometry;
- a materially different curved profile or parameter-sweep recompute whose
  stable entity IDs remain unchanged while dimensions and topology change;
- exact/tolerance-bounded bounds and volume, solid and hole/topology counts,
  validity and watertightness, sealed artifact hashes, and STEP re-import;
- failures for open, branched, disjoint, self-intersecting, or unsupported
  spline definitions; and
- regression proof for legacy rectangle and single-circle profiles.

## Deferred next layer

`cadquery_history_v1` is the next cross-cutting reliability slice. It should
normalize operation-local generated/modified/deleted relations into Lattice
fingerprints while keeping semantic observation as a fallback. Upstream History
is experimental, identity-based, non-transitive, and non-serializable, so native
objects and raw indexes must never become stable IDs. Deferring it keeps this PR
coherent: first make the rich structured intent reach the kernel, then improve
ownership across downstream booleans and recompute.

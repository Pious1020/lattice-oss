# Advanced CAD and assembly tools

Goal 7 adds directly testable tools 22 through 36 under the versioned
`lattice.cad_tools.v1` protocol. The provider is intentionally independent of
any model call or application shell: callers can enumerate descriptors and
execute typed requests against an explicit object context.

| ID | Operation | Tier | Implementation and proof boundary |
| ---: | --- | --- | --- |
| 22 | Form/Sculpt | approximate | Persistent Catmull-Clark control cage and render mesh; this is not a Fusion T-Spline format. |
| 23 | Edit Form | approximate | Transactional vertex, edge, face, and region edits with falloff, symmetry, crease, diagnostics, undo, and rollback. |
| 24 | Thicken | approximate | Triangulated surface offset and side walls; closed status follows a topology check. |
| 25 | Patch | approximate | Planar or discrete nonplanar bounded patch; requested continuity may be downgraded with diagnostics. |
| 26 | Stitch | approximate | Tolerance-based vertex sewing with free-edge, gap, orientation, nonmanifold, and conversion evidence. |
| 27 | Joint | exact | Rigid, revolute, and slider/prismatic transforms with interfaces, limits, and reference positions. |
| 28 | As-built Joint | exact | Joint relation that preserves the supplied initial component placement. |
| 29 | Drive Joints | exact | Deterministic inclusive kinematic samples with parameter, time, and component transforms. |
| 30 | Contact Sets | approximate | Pair/group binding, exclusions, swept sampling, world-AABB broad phase, and analytic exact checks where supported. |
| 31 | Measure | inspection-only | Typed geometric measurements with method, witnesses, units, and not-evaluated outcomes when proof is unavailable. |
| 32 | Section Analysis | inspection-only | Triangle-plane loops, cavity visibility, wall evidence, and an SVG section artifact. |
| 33 | Interference | inspection-only | Pairwise transformed-component checks that distinguish clearance, contact, and positive intersection volume. |
| 34 | Construct Plane | exact | Offset, angled, three-point, tangent, and midplane reference geometry. |
| 35 | Construct Axis | exact | Cylinder/cone, two-point, and plane-intersection reference axes. |
| 36 | Construct Point | exact | Coordinate, center, intersection, and projection reference points. |

The detailed contracts are split into:

- [Protocol and provider](PROTOCOL.md)
- [Geometry, kinematics, contact, and inspection](GEOMETRY_AND_KINEMATICS.md)
- [Capability planner and DFM/DFA analysis](PLANNER_DFMA.md)

## Acceptance evidence

The scoped tests include a sculpted ergonomic handle, patched and thickened
housing skin, stitched closed tetrahedral shell, revolute hinge, slider/piston,
as-built rigid fixture, contact-limited linkage, sectioned enclosure,
interference-positive and interference-negative transformed assemblies, and an
angled construction plane. The provider test parametrizes all fifteen tool IDs
and executes a real operation for each descriptor.

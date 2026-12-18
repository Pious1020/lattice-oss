# Geometry, kinematics, contact, and inspection

## Freeform representation

Form/Sculpt uses a persistent control cage containing stable vertex, edge, and
face IDs, open/closed intent, boundary and crease weights, symmetry metadata,
and subdivision level. Serialization sorts identifiers and mapping keys, so an
unchanged cage produces deterministic JSON. Deserialization restores the same
stable topology.

Rendering uses deterministic Catmull-Clark refinement followed by triangulation.
This is a subdivision surface workflow, not a Fusion-compatible T-Spline and not
a simple loft. Conversion records the requested tolerance and an estimated
discretization error. A BREP is attempted only for a closed, orientable,
manifold mesh. If CadQuery conversion is unavailable or fails, the render mesh,
closed-valid flag, and diagnostic remain available without claiming a BREP.

Edit Form expands edge, face, or region selections to their cage vertices and
supports translation, axis rotation, per-axis or uniform scale, smooth
graph-distance falloff, mirrored edits, and crease changes. Each edit snapshots
the cage. Degenerate faces or detected self-intersection restore the snapshot
and return rollback diagnostics. Successful edits remain undoable.

## Surface repair

Patch triangulates a bounded loop. Planar boundaries can substantiate positional
or compatible tangent continuity; a nonplanar discrete patch reports G0 when it
cannot prove the requested higher continuity. Thicken offsets along computed
vertex normals inward, outward, or equally on both sides, and closes boundary
side walls. Stitch welds vertices only within an explicit tolerance.

Every repair result reports the evidence needed to interpret it: free edges,
remaining gap sizes, orientation conflicts, nonmanifold edges, connected
components, watertight result, and solid-conversion status. `closed=True` input
metadata is never enough to establish volume or watertightness; the mesh must
pass welded-edge, orientation, component, degeneracy, and signed-volume checks.

## Assembly and degrees of freedom

The assembly graph contains stable component definitions, placements, local
frames, interfaces, joint definitions, limits, current/reference/zero positions,
and dependency revision state. Rigid joints contribute no motion; revolute joints
rotate around their interface axis; slider and prismatic joints translate along
it. As-built relations derive their fixed offset from the supplied placements so
the first solve does not move the assembly.

Forward kinematics is deterministic for tree assemblies and validates every
joint limit. A drive contains inclusive parameter samples, times, and complete
component poses. Closed-loop edges are detected from graph cycles. Consistent
loops use the rank of an instantaneous rigid/revolute/prismatic constraint
Jacobian for order- and ID-independent DOF reporting. Geometrically inconsistent
closures return `not_evaluated` DOF evidence and raise `ClosedLoopError` in strict
solves instead of emitting a false mobility count.

## Contact and interference

Contact sets bind explicit component pairs, within-group pairs, between-group
pairs, and symmetric exclusions. Motion checks inspect the full interpolated
sweep between drive samples and refine the first transition, preventing a coarse
two-sample drive from tunneling through a stop.

World-space AABBs provide the broad phase. Sphere/sphere checks are analytic;
supported axis-aligned boxes provide exact clearance, contact, penetration, and
overlap volume. Other rotated or unsupported shapes retain an approximate-method
label. Observations include the drive parameter, time, full pose set, witnesses,
clearance or penetration, and whether broad phase passed.

Inspection interference decomposes multi-solid components into transformed leaf
bodies, checks all non-excluded pairs, and aggregates supported exact box overlap
volumes. Contact-only and positive-volume penetration are separate statuses.

## Measurements and sections

Measurement results are typed and state units, method, status, witnesses, and
diagnostics. Supported facts cover distance and minimum clearance, angle, edge
length, radius/diameter, face area, body volume, center of mass with known
density, and bounding boxes. Open or topologically invalid meshes do not receive
volume or center-of-mass claims even if a caller marks them closed.

Section analysis intersects triangles with a supplied explicit or reference
plane, joins segments into loops, computes loop areas, identifies nested cavity
evidence, estimates local wall distances where paired loops permit it, and emits
a self-contained SVG preview.

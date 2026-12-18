# assembly-graph

Frame coordinate resolution, mate constraint solver, and dependency dirty propagation.

## Public Modules & Functions

- **`assembly_graph.depgraph`**: Kahn's topological sort and dependency-based change propagation.
  - `DependencyGraph(entities)`: `.dirty_from(changed_id)`, `.topo_order(ids)`, `.has_dirty_upstream(entity_id, pending_dirty)`.
- **`assembly_graph.frames`**: Resolve parent-child frames into world coordinates.
  - `FrameTree(entities)`: `.pose_in_world(frame_id)`, `.point_in_world(frame_id, p)`.
- **`assembly_graph.mates`**: Places components by resolving mate chains.
  - `solve_assembly(mates, interfaces, root_component)`, `solve_mate(...)`, `interface_pose_in_component(...)`.
- **`assembly_graph.transform`**: 3D math (Z-up, mm) for frames and quaternions [w,x,y,z].
  - `Pose`, `quat_rotate`, `quat_multiply`, `quat_conjugate`, `quat_normalize`, `quat_between_vectors`, `quat_from_axis_angle`, `IDENTITY`.
- **`assembly_graph.ports`**: Artifact-bound typed part ports and deterministic port-mate placement.
  - Cylindrical fit, planar face, bolt circle, spline, and helical gear-mesh specifications.
  - `solve_port_assembly(...)`, `verify_port_mate(...)`, `PortIncidenceEvidence`.
- **`assembly_graph.verification`**: Named-pair assembly checks over posed exact geometry evidence.
  - Exact Solid/Compound boolean intersection and minimum-distance witnesses.
  - Assembly-revision, physical-instance, artifact, and pose-state provenance bindings.
  - DOF and full-cycle sampled swept-clearance verdicts.
- **`assembly_graph.tolerance`**: Signed worst-case interval arithmetic over declared chains.
  - `ToleranceInterval`, `ToleranceTerm`, `ToleranceChain`, `verify_tolerance_chain(...)`.
- **`assembly_graph.verdicts`**: Four-count assembly ledger with precedence `verified_wrong > not_attempted > not_verifiable > verified_correct`, including per-evidence-scope rollups.
- **`assembly_graph.archetypes`**: Five-body planetary declarations and piston/rod/crank slider-crank verification fixtures. Planetary compatibility remains `not_verifiable` until real part artifacts and measured port incidence are supplied.

## Assembly evidence rules

A port declaration is not evidence. `PortIncidenceEvidence` must name the port and
component, carry the SHA-256 of that component's independently imported STEP artifact,
and bind the exact witness ID, typed specification, and local port pose. Missing,
failed, cross-component, stale-artifact, or stale-port incidence leaves compatibility
`not_verifiable`; declaration agreement never certifies itself.

Geometry, kinematic replay, mass-property, and swept-clearance evidence carries one
`EvidenceProvenance` identity. It binds assembly revision, distinct physical instance
IDs, artifact/body identities when applicable, measured pose state, source identity,
and evidence scope. Repeated instances may share an artifact hash, but may not share an
instance ID. A verifier rejects evidence from a different assembly state.

Exact interference and clearance accept CadQuery `Solid`, `Compound`, or `Workplane`
inputs. Compounds retain every solid rather than selecting only the first body.
Unavailable geometry is represented by `not_attempted` with a stated reason, never by
a fabricated zero. Declared collision proxies and declared tolerance stacks remain
explicitly scoped in the ledger and are not summarized as imported-artifact evidence.

## Usage

```python
from assembly_graph import DependencyGraph

graph = DependencyGraph(entities)
dirty_nodes = graph.dirty_from("req-0001", state_version="ver-0002")
```

## Testing

```bash
uv run pytest packages/assembly-graph/tests -q
```

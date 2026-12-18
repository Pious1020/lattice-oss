# Static Stress workspace (tool 37)

`stress.static` is a capability-gated, linear-elastic static workflow backed by
real Gmsh tetrahedral meshing and CalculiX solving. It never substitutes the
analytical cantilever oracle for solver output.

## Capability check

The tool is discoverable only with `fea.gmsh_calculix`. Availability requires:

- strong contained execution with bounded CPU, files, and process output;
- an absolute host-owned `gmsh` executable;
- an absolute host-owned `ccx` (or `calculix`) executable.

Check an installation without invoking a model provider:

```sh
command -v gmsh
command -v ccx || command -v calculix
gmsh -version
ccx -v
```

If either program or containment is absent, capability detection reports a
specific unavailable reason and the handler is not run. Install/check Gmsh from
the [Gmsh project](https://gmsh.info/) and CalculiX from the
[official CalculiX project](https://www.dhondt.de/). CalculiX documents ASCII
FRD output through `*NODE FILE`/`*EL FILE`, DAT output through print cards, and
STA/CVG convergence records in its user manual.

## Request contract

Geometry is an opaque artifact ID plus a full SHA-256 binding for the current
design generation. Host paths, URLs, executable names, scripts, and raw mesh
bytes are not accepted. Supported geometry artifacts are STL, STEP, and BREP.

All mechanics use one explicit consistent unit system:

- geometry and displacement: mm;
- force: N;
- elastic/yield stress and pressure: MPa (`N/mm²`);
- density input: kg/m³, converted to tonne/mm³ for the CalculiX deck;
- gravity: mm/s².

Material requires an explicit name, elastic modulus, and Poisson ratio. Density
is required for gravity. Yield strength is optional; factor of safety is absent
unless it is supplied, and then its basis is
`yield_strength / maximum_von_mises_stress`.

Boundary selections are geometric predicates, not unstable face indices:

- `plane`: axis, coordinate, tolerance;
- `box`: minimum, maximum, tolerance.

Every selector declares an expected minimum and maximum face count. A topology
change that makes the selection empty or ambiguous fails before the deck runs.
Fixed and component-wise prescribed displacement constraints are supported.
Loads are total surface force, inward pressure, or global gravity. Surface force
and pressure are converted into area-weighted nodal loads; their exact applied
resultants are recorded.

## Solver and evidence

The fixed workflow is:

1. Re-resolve and hash-check the geometry artifact for the invocation generation.
2. Ask Gmsh for bounded first-order ASCII MSH 2.2 tetrahedra.
3. Parse and independently validate node count, C3D4 connectivity, volume,
   manifold boundary, and tetrahedral quality.
4. Generate a deterministic CalculiX deck with fixed commands and explicit
   material, boundary, load, and output cards.
5. Run CalculiX through the injected contained executor.
6. Require successful process status, a version string, convergence proof, and
   fresh FRD/DAT/STA outputs.
7. Parse displacement, stress, strain, support forces, and convergence; publish
   results, visual fields, raw solver evidence, deck, and mesh as opaque artifacts.

CalculiX `RF` is total external force at a node, not always a pure reaction. The
workspace prints RF only on the combined constrained set and subtracts the known
surface/body load contribution at those support nodes. The evidence manifest
records that correction explicitly.

The evidence artifact binds the request, source artifact, Gmsh and CalculiX
versions, mesh statistics, selection cardinalities, and SHA-256 digests of the
mesh, deck, FRD, DAT, STA, result, and visual-field files. No host path is
model-visible.

## Verification oracle

The independent rectangular cantilever oracle uses
`δ = P L³ / (3 E I)` and `σ = M c / I`. The golden case is a 100 x 10 x 10 mm
beam, `E=210000 MPa`, `P=100 N`: `δ=0.190476 mm`, root bending stress `60 MPa`,
reaction `100 N`, and moment `10000 N·mm`. It verifies solver fixtures and never
produces a production analysis result. A live smoke test skips when the real
capability is unavailable.

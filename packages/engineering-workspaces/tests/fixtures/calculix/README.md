# CalculiX parser fixtures

The `cantilever.*` files are a frozen, minimal ASCII protocol fixture for the
CalculiX `*NODE FILE`, `*EL FILE`, `*NODE PRINT`, and status records consumed by
the bounded parser. Its numeric values match the independent 100 x 10 x 10 mm
Euler-Bernoulli cantilever oracle (steel, 100 N endpoint load). It is not used as
production solver evidence: production success requires the contained `ccx`
process to create fresh FRD/DAT/STA files and identify its version.

`tetra.msh` is the smallest admissible Gmsh 2.2 ASCII C3D4 mesh and is used by
the hermetic contained-executor fixture.

# Continuous integration lanes

Lattice splits its tracked tests by responsibility instead of running selected
subsets and then repeating them inside a repository-wide pytest invocation.
`scripts/ci/python_test_lanes.py` assigns every tracked Python test module to
exactly one logical lane:

- fast Python and schema contracts;
- API, recovery, orchestration, and model security;
- deterministic release, package, replay, and provenance;
- CadQuery/OpenCascade integration; or
- containment, isolated compilation, and source policy.

Linux runs every non-Darwin containment test, isolated-compiler test, and
source-policy test. macOS runs only test functions whose names identify the
Darwin containment contract. The two platform projections therefore execute
each collected containment case in exactly one job.

The native macOS and supply-chain workflows are documented separately. Every
workflow has explicit permissions, runner, timeout, and concurrency; uses only
immutable third-party Action commits; disables checkout credential persistence;
and performs locked dependency synchronization. Provider credentials are not
referenced by build or test workflows. The scheduled Claude workflow remains a
separate operational workflow whose OAuth secret is scoped only to its final
invocation step.

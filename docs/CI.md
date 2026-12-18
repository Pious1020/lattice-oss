# Continuous Integration

Lattice runs three required workflow families on pushes to `main` and on pull
requests. Each workflow uses pinned toolchain versions, read-only repository
permissions, and a locked dependency install.

## Python, schema, web, and containment lanes

`.github/workflows/ci.yml` partitions every tracked Python test module into one
of five non-overlapping semantic lanes. The workflow first validates that the
partition is complete, then runs:

- `fast`: common Python and schema contracts, Ruff, plus the tracked web and
  signup JavaScript syntax and Node tests.
- `api-security`: API, recovery, orchestration, model-router, research, and
  governed tool-runtime contracts.
- `deterministic-release`: the model-free release evaluation plus package,
  replay, provenance, and Onshape contracts.
- `cad-integration`: CadQuery, OpenCascade, validation, CAD tools, geometry
  evidence, and virtual-CAD integration.
- `containment`: Linux containment and compiler-isolation checks, with a
  separate macOS 26 sandbox run for Darwin-specific behavior.

The Python workflow uses Python 3.12.12 and uv 0.10.2. The web checks use
Node.js 24.5.0 and npm 11.5.1.

## Native macOS lane

`.github/workflows/native.yml` runs on macOS 26 with Xcode 26.3 and Rust
1.88.0. `scripts/ci/native/run-native.sh` owns the exact Rust, Swift, package,
localhost, and native fixture gates. Hosted CI does not claim an accessibility
result because it has no trusted interactive accessibility session; packaged
accessibility evidence is produced by the explicit local proof workflow.

## Supply-chain lane

`.github/workflows/supply-chain.yml` runs the locked Python and Rust
vulnerability audits, conditionally audits committed npm lockfiles, generates
validated SPDX SBOMs, builds the Rust release bridge, and records provenance
against the lockfiles and audit reports. Evidence is uploaded even when an
audit fails, retained for seven days, and the job enforces the audit outcomes
only after that upload.

## Reproducing checks locally

From the repository root:

```bash
uv sync --locked --extra cad --all-packages
uv run python scripts/ci/python_test_lanes.py validate
uv run ruff check .
uv run python scripts/ci/python_test_lanes.py run fast
uv run python scripts/ci/python_test_lanes.py run api-security
uv run python -m evals.run --suite release
uv run python scripts/ci/python_test_lanes.py run deterministic-release
uv run python scripts/ci/python_test_lanes.py run cad-integration
uv run python scripts/ci/python_test_lanes.py run containment --platform linux
```

On macOS, run the Darwin containment selection and native gate separately:

```bash
uv run python scripts/ci/python_test_lanes.py run containment --platform darwin
CARGO_TARGET_DIR=/tmp/lattice-native-cargo scripts/ci/native/run-native.sh
```

The convenience commands `just lint` and `just test` remain useful for a
repository-wide Ruff or pytest run, but the lane commands above mirror CI
ownership and failure reporting more closely.

For integration work that waits on commits from other goals, follow the
[integration sentinel runbook](engineering/orchestration/INTEGRATION_SENTINEL_RUNBOOK.md)
so marker verification and the final combined gate retain an explicit owner.

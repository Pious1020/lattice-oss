# package-builder

Builds portable, replayable ZIP packages from finished design runs. A production
package is pinned to one immutable evidence generation and contains:

- every current same-run registered artifact, with its registered full SHA-256;
- every typed original input byte, with `InputArtifact` provenance;
- the complete immutable generation manifest and entity set;
- measured validation evidence derived from that exact generation; and
- deterministic ZIP ordering, metadata, and timestamps.

Schema v4 adds an explicit delivery lifecycle and normalized, hash-bound
geometry/assembly evidence links. `packaged` means the ZIP passed the package
membership, ownership, and SHA-256 verifier. It does not imply
`physically_validated` or `released`; both remain `not_evaluated` in the
self-contained package because those stages require independent downstream
evidence and human decisions. The verifier retains a schema-v3 adapter for
existing archives.

The builder does not discover files from artifact, attempt, input, or state
directories. If a byte is not represented by a typed generation entity, it is
not silently assigned provenance and shipped.

## Public Modules & Functions

- **`package_builder.builder`**: assembles and verifies the replay package.
  - `build_run_package(...)`: writes `artifacts/package.zip`, verifies it before
    atomic publication, then fsyncs the file and containing directory.
  - `verify_package(path)`: independently checks membership, typed ownership,
    generation cross-links, required kinds, and all hash closures.
  - Raises `PackagingError` for missing assets, stale/mixed generations,
    unregistered bytes, unsafe paths, or any incomplete closure.

## Usage

```python
from package_builder import build_run_package
from common.rundir import RunDir

zip_path = build_run_package(
    RunDir("runs/run-001"),
    design_run,
    state_store,
    evidence_generation=design_run.final_version,
)
print(f"Shipped: {zip_path}")
```

## Testing

Run the focused package contract:
```bash
uv run pytest -q packages/package-builder/tests
```

# common

Lattice common utilities: base errors, deterministic JSON serialization, and run directory structure helpers.

## Public Modules & Functions

- **`common.errors`**: Exception classes for all expected engine failure modes:
  - `LatticeError` (base), `StateError`, `SolveError`, `GenerationError`, `ExecutionError`, `ValidationFailed`, `BudgetError`, `PackagingError`.
- **`common.jsonio`**: Same Python dict/list structures always serialize to identical bytes.
  - `dumps(data)`, `dump_file(path, data)`, `load_file(path)`.
- **`common.rundir`**: Helper to navigate paths inside the standard runs directory.
  - `RunDir(root)`: `.state`, `.artifacts`, `.events_file`, `.attempt(part_id, n)`, `.attempts_for(part_id)`.

## Usage

```python
from common.rundir import RunDir
from common.jsonio import dump_file

run_dir = RunDir("runs/run-001")
dump_file(run_dir.state / "meta.json", {"run_id": "run-001"})
```

## Testing

```bash
uv run pytest packages/common/tests -q
```

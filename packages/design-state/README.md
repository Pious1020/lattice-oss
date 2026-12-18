# design-state

Canonical mechanical design-run entities represented as Pydantic models, and file-based state storage with content-hash versioning.

## Public Modules & Functions

- **`design_state.models`**: Pydantic entities defining the data model (Z-up, mm, quaternions):
  - `Project`, `Requirement`, `Component`, `Interface`, `Frame`, `Transform`, `AssemblyNode`, `Mate`, `PartSpec`, `BOMItem`, `ValidationResult`, `DesignRun`, `Version`, `DirtyNode`, `Attempt`, `RepairAction`, `Artifact`, `ExportPackage`, `UserIteration`, `Assumption`.
  - `parse_entity(data)`, `ENTITY_TYPES` mapping.
- **`design_state.store`**: Local filesystem state store.
  - `StateStore(root)`: `.save(entity)`, `.load(id)`, `.exists(id)`, `.all_entities()`, `.state_hash()`, `.commit(msg, changed)`, `.head()`.
- **`design_state.history`**: canonical project-local Git commits, branches,
  compare/merge preview, verified restore, and remote-tracking ref primitives.
- **`design_state.remote_history`**: bounded provider-neutral remote
  configuration, isolated verified fetch, initial publication, leased push,
  safe pull, exact status, cancellation, and durable operation records. File
  transport requires a controlled Lattice history repository; HTTPS and SSH
  configurations fail closed until their noninteractive trust capabilities are
  supplied.

## Usage

```python
from design_state import StateStore, Component

store = StateStore("runs/run-001/state")
component = store.load("cmp-0001")
print(component.name)
```

## Testing

```bash
uv run pytest packages/design-state/tests -q
```

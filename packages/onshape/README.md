# onshape

Onshape integration client and packages packaging for import.

## Public Modules & Functions

- **`onshape.client`**: Transport-agnostic client targeting the Onshape REST API.
  - `OnshapeClient(transport, base_url)`: Provides `.create_document(name)`, `.import_step(doc_id, step_path)`, and `.push_package(name, step_paths)`.
  - `MockTransport`: Default mock transport recording calls and generating simulated API responses without credentials.
- **`onshape.package`**: Compiles files with Onshape import instructions.
  - `build_package(out_zip, project_title, run_id, step_files, extra_files, units=...)`: Formats every supplied STEP/STP file and metadata into a deterministic, verified import ZIP.
  - `verify_package(path)`: Verifies exact membership, units, per-file SHA-256 identities, and the import-plan closure.
- **`onshape.manifest`**: Builds hash-bound import plans and receipts.
  - `build_import_receipt(...)`: Records the exact local STEP hashes and corresponding Onshape translation IDs/states.
  - `validate_import_receipt(...)`: Validates the receipt schema and hash closure. This validates the record, not the physical design.

Package verification and a completed Onshape translation are delivery facts
only. Neither is physical validation, manufacturing approval, or human release;
the lifecycle records keep those stages explicitly `not_evaluated`.

## Usage

```python
from onshape import OnshapeClient

client = OnshapeClient()
res = client.push_package("my-camera-mount", ["mount.step"])
print(res["document"]["href"])
```

## Testing

```bash
uv run pytest packages/onshape/tests -q
```

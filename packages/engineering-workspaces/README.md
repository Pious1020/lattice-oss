# engineering-workspaces

Governed, immutable engineering workspaces for tools 37–45:

- real capability-gated static stress through Gmsh and CalculiX;
- deterministic offline technical PNG rendering; and
- neutral, permanently unapproved CAM planning and stock-removal simulation.

Model-facing contracts use opaque artifact IDs and full hashes. Host paths,
executables, arbitrary scripts, raw postprocessor code, and mutable workspace
state are never tool arguments. External solver capabilities fail closed when
their contained backend is unavailable.

CAM output is planning evidence, not manufacturing approval. A generated
toolpath remains `machine_ready=false` and `approval_state=unapproved` until a
separate human-controlled promotion boundary exists.

## Testing

```bash
uv run pytest -q packages/engineering-workspaces
```

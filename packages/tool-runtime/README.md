# Governed tool runtime

`tool_runtime` deterministically discovers trusted installed providers from the
`lattice.cad_tools.v1` entry-point group and executes only host-registered
handlers. Model text never supplies an import path, shell command, filesystem
path, network target, or process invocation. Automatic entry-point discovery
requires a host-owned exact `name -> value` allowlist before any installed
provider is imported; application composition can instead pass explicit,
trusted entry-point objects.

`ToolRuntime.run_turns()` is the model/tool entrypoint: it calls
`model_router.Router.call_tool_turn()`, presents only an explicitly
context-selected, capability-filtered schema subset, validates calls and
results, enforces rounds/timeouts/idempotency/generation checks, and writes a
hash-chained local audit. `list_capabilities()` retains a small schema-free
discovery mechanism.

Tool descriptors are versioned and include strict parameter/result schemas,
risk/approval/containment requirements, and time/retry limits. A planning tool
may run without prior approval only when its result contract permanently marks
the output unapproved and not machine-ready. Actual manufacturing promotion or
execution requires a separate explicit human approval boundary.

Artifacts returned to the model are opaque references only:
`id`, `kind`, `media_type`, `generation`, full `sha256`, and `size_bytes`.
Each field uses a strict grammar, and `generation` must equal the active tool
invocation. Host paths are never part of a tool result. Handlers that launch solvers must own a contained
subprocess/process-group and honor cancellation; the generic timeout regains
runtime control and suppresses stale output, but cannot safely kill arbitrary
in-process work.

The `fixture_registry()` helper supplies deterministic descriptors for tool
numbers 1–45 while provider packages are landing. It is test-only evidence,
not a production CAD capability registry.

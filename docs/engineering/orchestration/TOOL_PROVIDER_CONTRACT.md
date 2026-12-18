# Tool provider and runtime integration contract

## Discovery descriptor

The orchestration discovery group is exactly:

```text
lattice.cad_tools.v1
```

Each admitted tool is normalized to one `ProviderDescriptor` containing:

- protocol version, provider ID, tool ID, and semantic version;
- deterministic input and output JSON schemas;
- description, category, and normalized risk class;
- required containment and host capabilities;
- produced artifact types and required evidence;
- timeout and cancellation behavior; and
- optional deterministic sequence, approval requirement, and bounded retry
  count.

IDs, semantic versions, strict JSON, schema structure, risk, timeout, and
cancellation fields are validated. Duplicate tool IDs, incompatible protocols,
malformed schemas, unknown fields, and nondeterministic aggregate order are
rejected. The canonical sorted descriptor set has a SHA-256 fingerprint that is
persisted with every plan; a changed registry invalidates execution/resume.

## Safe discovery

Automatic installed-entry-point discovery requires a non-empty, exact
host-owned mapping of entry-point name to entry-point value. Unknown providers
are ignored, and a missing, duplicate, or mismatched allowlisted provider fails
closed before it can be used. Explicit entry-point objects are reserved for
trusted host composition and deterministic tests.

The assistant never imports a filesystem path or module named by a user or
model. The model receives only the filtered tool ID, description, and model-owned
argument schema. Provider workspace/generation lifecycle fields are removed
from the model projection and supplied by the host/runtime.

## Three provider shapes in the concurrent goals

Goal 2 deliberately supports metadata adaptation without pretending that
incompatible execution protocols are interchangeable.

### Goal 6 aggregate provider (tools 1–21)

The `feature_kernel` entry point returns one aggregate provider whose
`descriptors()` method yields 21 deterministically ordered mappings. Those
mappings use `artifact_types` and `evidence_requirements`; Goal 2’s explicit
legacy aggregate adapter normalizes them to `produced_artifact_types` and
`required_evidence` and adds conservative containment/timeout/cancellation
defaults.

The aggregate provider’s direct execution envelope is not Goal 8’s
`RegisteredTool`/`ToolResult` protocol. Discovery compatibility therefore does
not authorize direct execution from `AssistantCoordinator`.

### Goal 7 per-tool entries (tools 22–36)

Goal 7 publishes per-tool `(descriptor mapping, handler)` entries. Goal 2 can
admit the mapping form. Goal 3 must still register each handler in Goal 8 and
preserve Goal 8’s argument, result, cancellation, containment, approval, and
generation checks.

### Goal 8 native descriptors (tools 37–45)

Goal 8’s native `ToolDescriptor` is narrower than Goal 2’s discovery record.
The adapter preserves its schemas, capabilities, risk, containment, timeout,
approval, retry, and deterministic tool number. It deliberately leaves
produced artifact types and required evidence empty rather than inventing
claims that the native descriptor does not state.

## Goal 3 integration requirements

Goal 3 is the integration sentinel. Its host composition must:

1. construct one Goal 8 `RegisteredTool` per admitted tool;
2. adapt Goal 6’s aggregate provider and Goal 7 handlers to Goal 8’s exact
   invocation/result envelope, without calling them directly from the
   coordinator;
3. install the exact entry-point allowlist before automatic discovery;
4. ensure the Goal 8 registry and Goal 2 capability registry describe the same
   tool ID/version/schema set;
5. supply a generation function that returns the active coordinator turn
   generation for the complete call lifetime;
6. supply human-approved tool IDs only from a trusted transport boundary;
7. keep research disabled unless the user/host explicitly enables it; and
8. translate provider artifacts into opaque, hash-bound Goal 8 references—no
   host path may enter a model result or coordinator state.

If a provider cannot satisfy Goal 8’s result, cancellation, containment, or
generation contract, it must remain `unsupported` or `unavailable`; Goal 3 must
not bypass the runtime to make it appear integrated.

## Generation and retry rules

- The plan’s registry fingerprint must still match immediately before
  execution.
- Every call carries the persisted plan/node idempotency key.
- A crash resumes the persisted plan and skips only complete `pass` calls whose
  artifacts/evidence records still exist and whose provider/tool/version match.
- A failed or incomplete call is re-executed conservatively.
- A runtime result whose generation changed is suppressed by Goal 8.
- Coordinator repair is bounded to zero through five retries and always returns
  to the governed router; it never fabricates a local tool call.
- Planning is limited to eight calls per round even if a transport advertises a
  larger ceiling.

## Integration proof expected from Goal 3

The sentinel proof should use installed provider entry points and the real Goal
8 runtime to cover at least:

- one Goal 6 sketch-to-solid chain;
- one Goal 7 assembly/inspection chain;
- one Goal 8 engineering-workspace chain;
- cancellation and stale-generation suppression;
- a hidden research-call rejection;
- a malformed/duplicate provider rejection; and
- artifact, measurement, capability-tier, and approval state persisted through
  the Goal 2 coordinator.

Until that proof exists, metadata discovery and deterministic fakes demonstrate
the Goal 2 contract, not end-to-end provider interoperability.

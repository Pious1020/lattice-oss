# Protocol and provider contract

## Namespace

The public import is `lattice.cad_tools.v1`. It exposes protocol version 1, the
provider singleton, descriptors, requests, executions, contexts, and structured
errors. `AdvancedCadProvider` is also constructible directly for isolated tests.
The package additionally declares one installed entry point per tool in the
`lattice.cad_tools.v1` group used by Goal 6's governed runtime.

Each descriptor supplies:

- a stable integer ID and operation name;
- category and honest capability tier;
- an object input schema with required keys and no undeclared properties;
- result type, limitation text, and the protocol namespace.

`execute()` returns `ToolExecution` with either `success` and a typed result, or
`error` and deterministic diagnostics. Expected input failures do not escape the
provider. `execute_or_raise()` is available when exception-style control flow is
preferred. A request ID binds a successful result into the supplied
`ExecutionContext`, making DAG results available to later operations.

The provider checks required and unknown arguments before dispatch. Individual
typed operations then validate ranges, enum values, reference types, topology,
and geometric preconditions. JSON conversion preserves dataclasses, Pydantic
models, enums, mappings, sequences, and finite scalar values without hiding the
typed in-process result.

## Planner/provider spellings

The planning schema uses JSON-friendly names such as `two_sided`; the provider
normalizes that spelling to the surface kernel's `two-sided`. A patch may bind
either several point references or one reference resolving to a complete point
loop. Tool-node references in planner arguments must also appear in that node's
declared DAG dependencies.

## Execution context

An execution context is an explicit mapping from stable reference strings to
objects. It contains no filesystem lookup, network call, model call, or implicit
global scene. Operations resolve only the references their request supplies.
This keeps the provider usable by later integration work while remaining fully
testable in isolation.

Goal 6 entry-point handlers share a locked, generation-isolated bridge. A
successful call ID binds its typed in-process result for a later DAG node in the
same generation; switching generation clears those bindings. A trusted host may
seed imported bodies or an assembly through the bridge. Descriptors are returned
in Goal 6's dependency-free mapping form, with strict parameter/result schemas,
semantic versions, risk class, timeout, and containment fields. The governed
runtime converts and revalidates those mappings before registration.

## Error and evidence rules

- Unknown tool IDs, missing keys, undeclared keys, missing context references,
  bad reference types, invalid dimensions, and unsupported methods fail closed.
- Approximate operations carry topology, tolerance, downgrade, or collision
  method evidence rather than presenting a coarse result as exact.
- Inspection operations return `not_evaluated` when the requested fact cannot
  be proven from the supplied geometry.
- Construction entities set `is_reference` and never enter the solid-body set.

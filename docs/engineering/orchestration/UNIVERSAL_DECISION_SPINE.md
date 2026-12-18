# Universal engineering decision spine

## Scope and truth contract

The decision spine coordinates implemented typed tools; it does not claim that
every engineering domain is implemented. “Universal” means that eligibility is
defined by versioned capabilities and schemas rather than a product-family
allowlist. Camera mounts, enclosures, and adapter plates may remain optimized
strategies, but they are not the boundary of what can be planned.

Every engineering result uses one of these statuses:

| Status | Meaning |
| --- | --- |
| `pass` | The check or claim has current, persisted evidence. |
| `fail` | Current evidence disproves the acceptance condition. |
| `warning` | Evidence supports a reviewable concern, not a hard failure. |
| `not_applicable` | The check does not apply to the represented design. |
| `not_evaluated` | Required facts or evidence are missing. |
| `unsupported` | No implemented typed capability can perform the work. |
| `unavailable` | The capability exists but its required host resource is absent. |
| `execution_error` | An admitted operation failed to execute or publish valid evidence. |

Missing evidence never becomes `pass`. A declared dimension is an input, not a
measurement. Model text, tool success, and file existence are not approval.

## Turn flow

```mermaid
flowchart TD
    A["Persist text, AttachmentRefs, requirements, and contradictions"] --> B{"Material clarification open?"}
    B -- "yes" --> C["Persist questions; stop model and tool spend"]
    C --> D["Record immutable answer revision"]
    D --> B
    B -- "no" --> E["Discover a bounded capability-specific tool subset"]
    E --> F["Governed model-router call creates a typed DAG"]
    F --> G["Goal 8 ToolRuntime executes registered calls"]
    G --> H["Validate opaque artifact metadata and evidence bindings"]
    H --> I{"Required evidence passes?"}
    I -- "no" --> J["Bounded repair attempt or truthful failure"]
    J --> F
    I -- "yes" --> K["Atomically publish artifacts, evidence, capability tiers, and generation record"]
    K --> L["Human review gates remain separate"]
```

`AssistantCoordinator` is transport-neutral and exports:

- `start_turn(...)`
- `cancel_turn(...)`
- `replay_events(...)`
- `resume_turn(...)`
- `answer_clarification(...)`

All model planning goes through `model_router.Router.call_tool_turn`. The
coordinator never imports a module, resolves a path, runs a process, performs
research, or invokes an unregistered handler based on model text.

## Canonical records

`packages/design-state` schema version 2 adds family-neutral records for:

- conversations, turns, attachment references, requirements, assumptions,
  questions, and immutable answer revisions;
- components, features, interfaces, typed tool plans, calls, and dependency
  edges;
- artifacts, hashes, measured evidence references, and engineering validation;
- immutable approvals and named waivers;
- seven independent capability tiers; and
- generation ancestry, rerun/reuse provenance, source/reference hashes, tool
  versions, and validation policy versions.

Older schema versions are migrated on read. Migration adds structure and
provenance labels but never invents evidence.

## Clarification and modes

The intake workflow accepts arbitrary `ClarificationSchema` records. Built-in
schemas cover hinges, shaft/hub fits, brackets, enclosures, adapters, ergonomic
shells, fasteners, load cases, and CAM setups. Each question records the
missing or contradictory facts, materiality, rationale, affected tools and
entities, units/options, blocking state, provenance, generation, and answer
revision.

- Guided mode blocks on any material question.
- Autopilot may apply only an advisory default that is explicitly marked safe
  and reversible. It persists an unconfirmed assumption with provenance.
- Advanced mode accepts explicit host/user settings, but contradiction and
  unsafe-value checks still run before any model or tool spend.
- Research tools are invisible unless the trusted host explicitly enables
  research for that turn. A returned hidden research call is rejected even if
  a router adapter violates its allowlist.

CLI/service operations can inspect questions, answer or revise them, reject an
assumption, and report whether a generation is ready to resume. Answers bound
to another generation fail as stale.

## Planning, execution, and evidence

The registry deterministically filters descriptors by required host
capabilities, relevant tool IDs, and research policy. At most 16 schemas are
visible by default; the caller must narrow a larger set. A planning round can
return at most eight calls, matching Goal 8’s default runtime bound. An empty,
excessive, unknown, hidden, or disallowed call set is a bounded planning failure,
not an executable plan.

The persisted `ToolPlan` is a deterministic topological DAG. Runtime calls use
a stable plan/node idempotency key and the exact turn generation. Results are
accepted only through the Goal 8 envelope:

- structured `output`;
- opaque artifact metadata (`id`, `kind`, media type, SHA-256, size, and exact
  generation); and
- bounded evidence events (`kind` and SHA-256).

Host paths are rejected. Measurements become `MeasuredEvidence` only when they
bind a method, artifact ID, and matching artifact hash. Required tool events
pass only when their hash matches a current artifact. Validator findings must
target persisted/current entities, cite current-generation evidence, and match
artifact hashes where an artifact is referenced. Artifact validation status is
derived from those findings.

## Capability tiers

The seven tiers are independent and evidence-derived:

1. executable geometry;
2. geometry measured;
3. assembly checked;
4. simulation performed;
5. manufacturing plan generated;
6. physically validated; and
7. human released.

Producing geometry does not imply measurement. Simulation does not imply a
physical test. A manufacturing-plan artifact does not imply machine readiness.
Human release requires an effective final-release decision for the exact
reviewed generation and state hash. Fallback status may report failure,
unsupported, or unavailable, but cannot create an unevidenced pass.

## DFM/DFA

`packages/dfma` is the single structured DFM/DFA rules service. It evaluates
material/geometry/tolerance/process/volume/cost interaction, tolerance stacks,
standardization, minimum part count, assembly simplification, handling,
mistake-proofing, serviceability, automation suitability, and process
capability. Every finding is classified as deterministic,
measurement-backed, heuristic, or human/process evidence required.

The rules contain concise page-level paraphrases from the 15-page IELM 317
DFM/DFA lecture notes plus the owner-provided Quality-One requirements. The
source document itself and local source paths are not stored. Missing facts
produce `not_evaluated`. Boothroyd-style theoretical minimum count uses only
the three separation questions. Manual efficiency `3 * N_min / T_total` is
computed only when every operation supplies positive handling and insertion
times with an evidence reference; no empirical time or acceptance threshold is
invented.

## Public implementation locations

- State and migrations: `packages/design-state/design_state/engineering.py`,
  `schema.py`, and `migrate.py`
- Clarification: `packages/design-state/design_state/clarification_workflow.py`
  and `packages/agent-orchestrator/agent_orchestrator/clarification_service.py`
- Coordinator: `packages/agent-orchestrator/agent_orchestrator/coordinator.py`
- Discovery: `packages/agent-orchestrator/agent_orchestrator/tool_discovery.py`
- Capability derivation: `packages/agent-orchestrator/agent_orchestrator/capability_evidence.py`
- Durable progress: `packages/agent-orchestrator/agent_orchestrator/event_journal.py`
- Formal approvals: `packages/agent-orchestrator/agent_orchestrator/approval_gates.py`
- Partial regeneration: `packages/generation-loop/generation_loop/partial.py`
- DFM/DFA: `packages/dfma/dfma/`

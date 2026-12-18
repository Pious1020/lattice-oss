# model-router

Cost-aware LLM routing, durable budget enforcement, prompt-secret rejection,
append-only call auditing, and structured output validation.

## Public Modules & Functions

- **`model_router.router`**: Manages LLM client routing based on task cost-tiers and budget limits.
  - `Router(ledger, models)`: Resolves and executes `.call(task, prompt, attempt, max_tokens)`.
  - `Ledger(cap_usd)`: Enforces non-commercial $25 run caps.
  - `MockModel`: Deterministic mock completion engine.
  - `BudgetExceeded`: Raised before provider invocation if the conservative
    reservation exceeds the durable budget.
  - Every `Router.call()`/`call_with_usage()` rejects recognizable credentials,
    reserves worst-case request cost atomically, audits the call, invokes the
    provider, and settles against reported usage.
  - `Router.call_tool_turn()` governs structured messages, context-filtered
    function descriptors, streamed tool-call fragments, call-ID binding, strict
    usage bounds, and one durable reservation/audit lifecycle per model round.
  - `Router.call_external_provider()` is the required boundary for non-model
    provider operations such as web search and reader fetches. It performs
    secret checks, a durable admission reservation, byte bounds/accounting, and
    hash-only started/succeeded/failed audit events without inventing token cost.
- **`model_router.clients.zai_client`**: Z.AI OpenAI-compatible client.
  - Reads credentials only from `ZAI_API_KEY`.
  - Routes cheap and mid tiers to `glm-5.2`.
  - Uses `LATTICE_STRONG_MODEL` for the strong tier, defaulting to `glm-5.2`.
  - Falls back to `MockModel` when `ZAI_API_KEY` is absent.
- **`model_router.clients.cerebras_client`**: Cerebras OpenAI-compatible client.
  - Reads credentials only from `CEREBRAS_API_KEY`.
  - Routes the `cad_authoring` role exclusively to `gpt-oss-120b`.
  - Fails closed without that key; it never falls back to Z.AI, Anthropic, or
    `MockModel`.
- **`model_router.structured`**: Guarantees model outputs match a JSON schema.
  - `complete_json(model, prompt, schema, max_retries)`: Re-prompts model on JSON validation failures.
  - `StructuredOutputError`: Raised when valid JSON cannot be obtained.
- **`model_router.calllog`**: Local execution history tracker.
  - `CallLog(path)`: locked, fsynced, monotonic append-only log of model calls
    and token totals. It stores SHA-256 digests, never prompt/output bodies.
- **`model_router.governance`**: versioned, atomic budget state shared across
  Router instances, processes, and restarts.

## Usage

```python
from model_router.router import Router

router = Router()
response = router.call("requirements_extraction", "Extract hardware specs:")
```

## Durable governance files

By default macOS stores the versioned files below
`~/Library/Application Support/Lattice/model-governance/` (other Unix systems
use `$XDG_STATE_HOME/lattice/model-governance/` or `~/.local/state/...`):

- `budget-v1.json`: authoritative committed spend plus in-flight reservations.
- `model-calls-v1.jsonl`: started/succeeded/failed audit events with hashes and
  usage metadata only.
- sibling `.lock` files: advisory locks used for cross-process serialization.

Configuration accepts absolute local paths only:

- `LATTICE_MODEL_GOVERNANCE_DIR` moves both default files.
- `LATTICE_MODEL_LEDGER_PATH` sets the budget file explicitly.
- `LATTICE_MODEL_AUDIT_PATH` sets the audit file explicitly.
- `LATTICE_MAX_RUN_COST_USD` selects the cap when creating a new ledger.

The cap is part of the ledger schema. Changing the cap for an existing path
fails closed; point `LATTICE_MODEL_LEDGER_PATH` at a new file to begin a new
budget scope, and retain the old JSON/JSONL files as the migration audit trail.
An in-flight reservation left by a process crash is intentionally not reclaimed
automatically because the provider-call outcome is indeterminate.

`Ledger.spent_usd` and `Ledger.calls` remain run-local for compatibility with
orchestrator reporting. `Ledger.total_spent_usd` is the durable cumulative
value used together with reservations for authoritative admission decisions.

## Testing

```bash
uv run pytest -q packages/model-router
```

# Lattice runbook

This runbook covers the committed local product. It does not authorize a live
provider call, untrusted execution without an honest capability check, or
destructive cleanup.

## 1. Setup

Use Python 3.12 and `uv`:

```sh
uv sync --extra cad
```

A bare sync may omit CadQuery/OpenCascade. The `cad` extra is required for
local geometry execution.

## 2. Deterministic verification

Run without model-provider credentials:

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  uv run ruff check .

env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  uv run pytest -q
```

Goal 4's status/proof check is:

```sh
python3 docs/status/status_tool.py check
```

It verifies the exact product commit, the status-relevant runtime inventory,
input/result hashes, historical-evidence separation, and byte-for-byte
`PROOF_REPORT.md` rendering.

After status-relevant runtime or gate inputs change, first commit and rerun the
commands whose results the manifest records. Then refresh through temporary
files so a failed command cannot truncate the authoritative source:

```sh
anchor=$(git rev-parse HEAD)

status_tmp=$(mktemp docs/status/product-status.v1.json.XXXXXX)
python3 docs/status/status_tool.py refresh --commit "$anchor" > "$status_tmp"
chmod 0644 "$status_tmp"
mv "$status_tmp" docs/status/product-status.v1.json

proof_tmp=$(mktemp PROOF_REPORT.md.XXXXXX)
python3 docs/status/status_tool.py render > "$proof_tmp"
chmod 0644 "$proof_tmp"
mv "$proof_tmp" PROOF_REPORT.md

python3 docs/status/status_tool.py check
```

`refresh` rebinds hashes; it does not run tests or manufacture a passing result.
Update descriptive claims and recorded results only from evidence actually
reproduced at `anchor`. Never redirect either generator directly onto its input
or committed output path.

## 3. Build and operate experimental ContextFish

ContextFish is a standalone Rust crate. Build and test it without provider
credentials:

```sh
cargo build --release --manifest-path crates/contextfish/Cargo.toml
cargo test --manifest-path crates/contextfish/Cargo.toml
./crates/contextfish/target/release/contextfish --help
./crates/contextfish/target/release/contextfish bench \
  --corpus packages/evals/fixtures/contextbench/v1 \
  --repeat 2 --nodes 4096
```

The exact CEI hello smoke test is:

```sh
printf '%s\n' \
  '{"command":"hello","protocol":"contextfish.cei.v1","request_id":"runbook-hello"}' \
  | ./crates/contextfish/target/release/contextfish cei
```

It must emit one `ready_for:"hello"` response with engine version `0.1.0` and
`max_line_bytes:1048576`. Before a position is installed, that ready response
must not contain position, world, policy, or pack hashes.

Repository compilation is read-only and emits a validated pack to stdout. To
exercise acquisition, first save a body-free descriptor file such as this at
`/tmp/context-descriptors.json`:

```json
{
  "schema_version": "contextfish.repository-descriptors.v1",
  "descriptors": [
    {
      "descriptor_id": "inspect:failing-contract",
      "source_sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "square": {"lane": "C", "maturity": 3},
      "role": "bishop",
      "side": "builder",
      "mandatory": null,
      "authority": "direct",
      "trust": "trusted",
      "admission_priority": 500,
      "estimated_bytes": 512,
      "estimated_tokens": 80
    }
  ]
}
```

Compile, display, and analyze the resulting action-bearing pack:

```sh
./crates/contextfish/target/release/contextfish compile \
  --repo . --task "Orient to the current failing test" \
  --task-class failing_test --descriptors /tmp/context-descriptors.json \
  > /tmp/context-pack.json
./crates/contextfish/target/release/contextfish display \
  --pack /tmp/context-pack.json
./crates/contextfish/target/release/contextfish analyze \
  --pack /tmp/context-pack.json --mode acquisition --nodes 4096 \
  --action-limit 1 --searchmove inspect:failing-contract
```

Each descriptor deterministically adds a bounded, forecastless `Inspect` action
with its stable descriptor ID, exact source-hash precondition, one action of
cost, and the exact declared `estimated_tokens`. The result can recommend
`inspect:failing-contract`, but ContextFish does not execute that inspection.
With no descriptor file the repository pack has no actions, so a truthful stop
is expected and is not a failed repository capture.

The default production setting is `LATTICE_CONTEXTFISH_MODE=off`; no observer
or subprocess is created. To make one deliberately local advisory comparison,
configure the only other accepted mode and an absolute executable path before
constructing the API/coordinator:

```sh
export LATTICE_CONTEXTFISH_MODE=shadow
export LATTICE_CONTEXTFISH_BIN="$(pwd)/crates/contextfish/target/release/contextfish"
uv run lattice api --port 8000
```

Shadow defaults are bounded to 4,096 nodes, 64 actions, 250 ms soft time,
1,000 ms hard time, a 256 KiB request line, and 1 MiB aggregate subprocess
output. The adapter uses no shell and passes only a minimal allowlisted
environment. The ordinary plan is durable before analysis. Missing executable,
protocol/schema mismatch, malformed or oversized output, timeout, and ordinary
process failures become an advisory `contextfish_shadow_compared` state while
the baseline plan and tool execution continue unchanged. Cancellation or an
already terminal turn suppresses a late comparison.

Inspect the durable assistant turn events for `plan_created` followed by at
most one `contextfish_shadow_compared`. That record is a comparison, not a plan,
tool authorization, validation result, or release claim. To roll back, set the
mode to `off` (or unset both variables) and reconstruct/restart the local
composition; the original path has no ContextFish process or event.

Windows v1 shadow subprocess transport is unsupported and returns diagnostic
`platform_pipe_io` before spawn. Do not interpret that advisory state as a
failed baseline turn. Standalone Rust CLI support and Windows Python shadow
transport are separate claims.

## 4. Run a bounded deterministic example

```sh
uv run lattice run examples/camera_mount
```

Inspect the emitted run directory rather than assuming success from command
completion:

- `state/` contains versioned design state;
- `attempts/` contains generation/repair attempts;
- `artifacts/` may contain STEP/STL, BOM, report, scene, and package;
- `events.jsonl` is the durable event record.

A package exists only when the run's package projection serves a registered
artifact. It is not physical or downstream approval.

`LATTICE_DEMO` is limited to explicitly labeled deterministic demo behavior;
do not use it as a production or release setting.

## 5. Start the local API

```sh
uv run lattice api --port 8000
curl -s http://127.0.0.1:8000/health
```

The browser companion is served at `http://127.0.0.1:8000/` and uses only
local assets. `LATTICE_API_SYNC=1` is a test/debug mode.
`LATTICE_RUNS_INDEX` overrides the durable job index.

The typed runtime configuration uses `LATTICE_API_BIND_HOST`,
`LATTICE_API_BIND_PORT`, `LATTICE_API_BEARER_TOKEN`, and
`LATTICE_API_CORS_ORIGINS`. Non-loopback binds require a strong bearer token.
Workload, shutdown, store, and retention controls are documented in
[api.md](api.md).

Recovery is durable startup/checkpoint behavior. It appears through
`GET /runs/{run_id}` and `GET /runs/{run_id}/status`; there is no separate
recovery POST. Run SSE replays persisted events and closes, so poll status for
live completion.

Inspect `GET /assistant/capabilities` before using assistant routes. The local
protocol, durable transport, and bounded attachment validator are always
present. With `ZAI_API_KEY`, the default composition retains lazy factories for
the governed Goal 2 coordinator and Goal 8 search client; their first actual
turn/search performs construction and any authorized provider work. Without the
key, assistant coordination and search report unavailable. The older
assistant-protocol HTML reader remains unavailable with or without a key until
connected-peer attestation is implemented; the additive `/research/v1` PDF lane
below is separate.

## 6. Operate reliable research

Inspect the additive service independently of assistant protocol v1:

```sh
curl -s http://127.0.0.1:8000/research/v1/capabilities
```

Keyless startup makes no provider, model, search, network, or parser call.
Durable replay remains configured; live search/model modes report unavailable.
Local or remote PDF modes report operational only if the exact parser and the
dedicated `strong_untrusted_document` containment probe are both operational.
OCR and assistant HTML reading remain unavailable. Do not use
`LATTICE_DEV_UNCONTAINED=1` for PDFs: the escape hatch deliberately cannot
enable untrusted-document parsing.

`LATTICE_RESEARCH_RUNTIME_DIR` may select an absolute operator-owned directory
for the durable research journal, model governance records, and bounded worker
state. When unset, the API uses `deep-research-v1` beside its configured runs
index. The journal fails closed when its hard storage ceilings are reached; it
does not silently delete completed research runs.

`ZAI_TIMEOUT_S` may lower or raise the configured per-attempt model read timeout
for authorized keyed operation. It must be a positive number. Deep research
always caps the actual attempt by the smaller remaining absolute run deadline,
so this setting cannot extend a run's epoch-wide wall-clock budget.

Run the complete provider-free research gate with all provider variables
removed:

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  uv run pytest -q packages/research-tools \
  packages/agent-orchestrator/tests/test_deep_research_contracts.py \
  packages/agent-orchestrator/tests/test_deep_research_journal.py \
  packages/agent-orchestrator/tests/test_deep_research_coordinator.py \
  packages/agent-orchestrator/tests/test_deep_research_production.py \
  packages/agent-orchestrator/tests/test_research_documents.py \
  apps/api/tests/test_deep_research_api.py \
  apps/api/tests/test_deep_research_backend.py \
  apps/api/tests/test_deep_research_main.py \
  packages/model-router/tests \
  packages/cad-runner/tests/test_containment.py
```

For a separately authorized live search smoke test, use a key already exported
in the shell; never print it or place it in JSON. Start a fresh local API, then:

```sh
test -n "${ZAI_API_KEY:-}" || { echo "ZAI_API_KEY is not exported" >&2; exit 1; }
curl -sS -X POST http://127.0.0.1:8000/research/v1/runs \
  -H 'Content-Type: application/json' \
  --data '{
    "protocol_version":"lattice.research/v1",
    "idempotency_key":"manual-search-smoke-0001",
    "workspace_id":"manual-smoke",
    "mode":"quick_search",
    "question":"Find the current official Lattice test source.",
    "freshness":"current",
    "allow_web_search":true,
    "allow_external_model":false,
    "allow_attachment_content_to_external_model":false,
    "domain_filters":[],
    "known_url":null,
    "attachment":null,
    "budgets":{"max_search_queries":2,"max_attempts_per_query":1,"max_search_results":5,"max_wall_seconds":30}
  }'
```

The response is acceptance, not completion. Follow its `Location`, inspect the
terminal projection, then retrieve `/events`, `/report`, `/citations`, and
`/documents`. Confirm provider/model governance records without copying prompt
or credential material. No live call was authorized for this research snapshot,
and no live provider output is accepted as evidence. During development, two
pre-existing model-router test invocations accidentally inherited an ambient
`ZAI_API_KEY` and completed Z.AI calls before the keyless gate was enforced. One
audit was reviewed before pruning and recorded 162 input and 63 output tokens
with an audited cost estimate of USD 0.001431; the other call's usage and cost
are unknown. Pytest's automatic temporary retention subsequently pruned both
original audit artifacts despite a preservation instruction. The outputs were
discarded. A diagnostic `env` filter also emitted the credential value into an
internal Codex tool-result transcript at approximately 2026-07-18 05:07:23 CDT.
It was not written to the repository or shell history, and repository hygiene
found zero credential findings, but the exposed Z.AI key must be rotated.
Always use the provider-free command above unless the owner separately
authorizes a live test.

## 7. Launch the canonical native app

On macOS 26:

```sh
apps/macos/scripts/run-app.sh
```

The launcher packages the SwiftUI `Lattice.app` and executes the exact bundle
executable from the repository root. That cwd is what allows the Rust bridge to
discover and start the repository-local loopback backend when no configured
endpoint is healthy; it stops only a backend process group it owns. Finder does
not provide this shell cwd or shell environment, so a Finder launch should use
an already-running API or the URL saved in Settings. `LATTICE_API_BASE_URL` is
the developer-launch override; it contains an endpoint, never a key. Launching,
browsing, polling, and downloading do not submit generation work. An explicit
Create/Retry/assistant action is required.

## 8. Optional live generation

Set `ZAI_API_KEY` only when a live call is intended and authorized:

```sh
export ZAI_API_KEY=...
uv run lattice api --port 8000
```

`LATTICE_STRONG_MODEL` selects the model. Budget/governance state uses
`LATTICE_MAX_RUN_COST_USD`, `LATTICE_MODEL_GOVERNANCE_DIR`,
`LATTICE_MODEL_LEDGER_PATH`, and `LATTICE_MODEL_AUDIT_PATH`.
Never paste keys into a brief, document, log, fixture, or evidence record.

## 9. Recipes

Recipe functionality is default-off. Explicit CLI use requires both
`--enable-recipes` and a recipe store. `LATTICE_RECIPES_DB_PATH` selects the
learning database; selection metadata is not permission to execute source.

## 10. Signup deployment

The static page defaults to unavailable. Set its `data-endpoint` only to a
same-origin route backed by `apps/signup/handler.js`, a real rate-limit hook,
and a durable storage adapter. A successful HTTP status without the expected
JSON schema and request ID must remain a failure in the UI.

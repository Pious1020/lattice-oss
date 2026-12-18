# Troubleshooting

## CadQuery or OCP is missing

A bare dependency sync may omit the CAD extra.

```sh
uv sync --extra cad
```

Use Python 3.12; supported OCP wheels may be unavailable on other Python
versions.

## A deterministic command says `ZAI_API_KEY` is missing

`ZAI_API_KEY` is optional and is used only for authorized live generation.
Deterministic examples/tests should run with it unset. If a deterministic path
requires a live key, treat that as a contract failure rather than inventing a
credential.

## ContextFish shadow configuration is rejected

`LATTICE_CONTEXTFISH_MODE` accepts only `off` or `shadow`; unset means `off`.
Shadow mode requires `LATTICE_CONTEXTFISH_BIN` to be an absolute path. Build the
binary and verify both settings from the repository root:

```sh
cargo build --release --manifest-path crates/contextfish/Cargo.toml
test -x "$(pwd)/crates/contextfish/target/release/contextfish"
LATTICE_CONTEXTFISH_MODE=shadow \
LATTICE_CONTEXTFISH_BIN="$(pwd)/crates/contextfish/target/release/contextfish" \
uv run lattice api --port 8000
```

The executable is checked lazily. A syntactically valid absolute path that is
missing or not executable therefore constructs the coordinator but later
records advisory `unavailable`/`spawn_failed`; it does not fail the baseline
turn. Use `off` to restore the exact non-ContextFish path.

## ContextFish records `invalid`, `unsupported`, or `timed_out`

Inspect the bounded `diagnostic_code` in the `contextfish_shadow_compared`
event. Common meanings are:

- `protocol_mismatch`, `cei_unsupported`, or `line_limit_incompatible`: the
  configured executable does not implement the expected CEI v1 contract;
- `malformed_json`, `ready_schema_invalid`, `info_schema_invalid`, or
  `bestmove_schema_invalid`: stdout did not contain the strict response schema;
- `snapshot_hash_mismatch` or `position_hash_mismatch`: the response was not
  bound to the snapshot/position that was sent;
- `line_too_large` or `output_too_large`: the subprocess exceeded adapter
  bounds; and
- `hard_timeout`: analysis exceeded the 1,000 ms default hard deadline.

These states are advisory fail-open behavior with respect to the pre-existing
baseline: they do not edit the durable `ToolPlan`, authorize a tool, enter
repair, or turn a failed validation into a pass. Stderr is drained but never
retained in the event; reproduce the standalone CEI hello locally when
diagnosing an operator-controlled binary:

```sh
printf '%s\n' \
  '{"command":"hello","protocol":"contextfish.cei.v1","request_id":"troubleshoot-hello"}' \
  | "${LATTICE_CONTEXTFISH_BIN}" cei
```

The initial response must have exactly `protocol`, `request_id`, `response`,
`ready_for`, `engine_version`, and `max_line_bytes`; hashes appear only after a
position is installed.

## ContextFish shadow says `platform_pipe_io` on Windows

That is the truthful v1 behavior. The Python selector/pipe transport returns
`state=unsupported` before spawning on Windows, and the baseline turn
continues. Do not work around it by wrapping or spoofing platform detection.
The standalone Rust CLI is a separate interface; Windows shadow transport is a
future implementation task.

## ContextFish repository compilation or analysis has no recommendation

`compile --repo` requires a Git repository whose exact root object set can be
captured with bounded, read-only Git commands. An unborn repository, unsafe Git
path, non-UTF-8 metadata, command timeout, or oversized metadata/diff fails
compilation rather than producing a weak identity.

The default repository pack contains the mandatory owner/task/Git/status/diff/
safety spine but no action. A validated
`contextfish.repository-descriptors.v1` file adds each body-free candidate and
a same-ID, forecastless `Inspect` action. The action is bound to the exact
descriptor source hash and charges one action plus the declared
`estimated_tokens`; it does not inspect anything itself. Active candidates bind
their piece ID, while a collision-omitted candidate keeps a source-less but
legal action. Use `--searchmove <descriptor-id>` to isolate one generated root.
A truthful stop from a pack compiled without descriptors is not a process
failure.

## ContextBench signature or acceptance changed

Re-run the pinned configuration and inspect identities before comparing
metrics:

```sh
cargo run --release --manifest-path crates/contextfish/Cargo.toml -- \
  bench --corpus packages/evals/fixtures/contextbench/v1 \
  --repeat 2 --nodes 4096 > /tmp/contextbench-report.json
jq '{corpus_sha256,config_sha256,repeat_signatures,stable_signature,acceptance,metrics}' \
  /tmp/contextbench-report.json
```

Different `repeat` or `nodes` intentionally changes `config_sha256` and the
stable signature. Wall-clock fields do not. For the same configuration, first
check manifest byte/digest errors, noncanonical JSON, symlinks, corpus/config
hashes, and repeat stability. Do not change an oracle or baseline to regain a
pass; a false gate is a visible engine/policy regression until explained or
fixed.

## The API refuses to start on a non-loopback host

Literal loopback may be token-free. Any non-loopback
`LATTICE_API_BIND_HOST` requires a strong `LATTICE_API_BEARER_TOKEN`.
Configure `LATTICE_API_CORS_ORIGINS` explicitly for allowed browser origins.
`Host` and forwarding headers do not change the exposure decision.

The port setting is `LATTICE_API_BIND_PORT` (with
`LATTICE_API_PORT` as a compatibility alias).

## A CAD subprocess timed out

The default is the code constant `DEFAULT_TIMEOUT_S = 120` in
`cad_runner.runner`. `CAD_RUNNER_TIMEOUT_SECONDS` is not a supported
setting. Complex work should pass an explicit bounded timeout through the
calling API rather than relying on an undocumented environment variable.

For untrusted source, check
`cad_runner.containment.detect_capabilities()`. On a deliberate single-user
local development host only, `LATTICE_DEV_UNCONTAINED=1` permits the explicit
degraded path while keeping the probe honest. Never use it on shared, CI, or
production systems.

## `/autofill` rejects a document

The endpoint supports narrowly validated PDF, text, Markdown, JSON, and CSV
documents. It checks suffix/MIME/signature, base64/decoded size, aggregate
limits, hashes, UTF-8/JSON validity, extracted text bounds, prompt-secret
content, and output schema.

PDF extraction uses `AUTOFILL_PDF_TIMEOUT_SECONDS = 15` and
`AUTOFILL_PDF_CPU_SECONDS = 5`. A missing `pdftotext`, timeout, malformed
PDF, truncated output, or empty extraction fails closed.

## A recovered run remains `recovering` or becomes an error

Recovery resumes only an immutable, recoverable checkpoint. Inspect
`GET /runs/{run_id}/status` for `recovery_reason`,
`recovery_generation`, resume metadata, partial/refusal, and structured error.
There is no recovery POST to retry blindly.

## Run SSE closes before the run finishes

`GET /runs/{run_id}/events` replays the events currently on disk and then
closes. It is not a live tail. Poll `GET /runs/{run_id}/status` for
authoritative live state.

Assistant SSE is a different contract:
`GET /assistant/turns/{turn_id}/events` replays turn-bound durable events and
accepts its documented replay cursor.

## The assistant or research endpoint returns capability unavailable

Assistant coordination, attachment validation, search, and reader capabilities
are injected independently. `GET /assistant/capabilities` is the truthful
availability source. The default API lazily enables assistant coordination and
search only when `ZAI_API_KEY` is present; construction does not make a live
call. Keyless operation and the research reader return a bounded 503 and must
not fall back to hidden network activity.

## Signup says storage is not connected

That is the default. Configure the form only with a same-origin handler backed
by a rate limiter and durable storage adapter. A readable JSON response must
contain `success: true`, status `accepted` or `duplicate`, and a nonempty
request ID. A timeout, 429, opaque response, or storage failure remains failure.

## Recipe retrieval returns disabled

Recipe functionality is default-off. The CLI requires `--enable-recipes` and
a recipe store. `LATTICE_RECIPES_DB_PATH` selects learning storage but does
not enable retrieval by itself.

## Product status or proof drift fails

Run:

```sh
python3 docs/status/status_tool.py check
```

If status-relevant runtime code changed, create a new product anchor and
rerun every command whose pass result will remain in the manifest. Refresh and
render through temporary files; direct redirection to the source JSON would
truncate it before the tool can read it:

```sh
anchor=$(git rev-parse HEAD)
status_tmp=$(mktemp docs/status/product-status.v1.json.XXXXXX)
python3 docs/status/status_tool.py refresh --commit "$anchor" > "$status_tmp"
chmod 0644 "$status_tmp" && mv "$status_tmp" docs/status/product-status.v1.json

proof_tmp=$(mktemp PROOF_REPORT.md.XXXXXX)
python3 docs/status/status_tool.py render > "$proof_tmp"
chmod 0644 "$proof_tmp" && mv "$proof_tmp" PROOF_REPORT.md

python3 docs/status/status_tool.py check
```

If only `PROOF_REPORT.md` differs and the anchor remains valid, rerender it from
the status source through the same temporary-file pattern. Never hand-edit the
generated report or treat `refresh` as proof that recorded test commands ran.

# ContextFish

ContextFish is Lattice's experimental, clean-room, deterministic context
engine. It models a bounded active frontier as a typed 8-by-8 board and exposes
two search modes:

- `verification` searches admitted Builder/Skeptic arguments with iterative
  deepening PVS, exact-digest transpositions, MultiPV, repetition handling, and
  forcing-item quiescence;
- `acquisition` ranks unknown-outcome actions with bounded integer
  value-of-information search and requires replanning after a hash-bound
  observation.

The Rust library is authoritative. The `contextfish` executable is a CLI and a
strict JSON-lines Context Engine Interface (CEI) adapter over the same validated
types. Results are advisory: they never authorize a read, command, model or
provider call, tool invocation, file or Git mutation, skipped gate, approval,
or final claim. The Lattice coordinator integration is experimental,
shadow-only, and default-off.

The normative contract is [CONTRACT.md](../../docs/engineering/contextfish/CONTRACT.md).

## Build and test

The crate uses Rust 1.88 or newer and is intentionally independent of the
application Cargo workspaces.

```sh
cargo fmt --manifest-path crates/contextfish/Cargo.toml --check
cargo clippy --manifest-path crates/contextfish/Cargo.toml --all-targets -- -D warnings
cargo test --manifest-path crates/contextfish/Cargo.toml
cargo build --release --manifest-path crates/contextfish/Cargo.toml
```

The resulting executable is
`crates/contextfish/target/release/contextfish`. Use an absolute version of that
path for the Python shadow integration.

## CLI

Print the implemented top-level syntax before scripting a command:

```sh
./crates/contextfish/target/release/contextfish --help
```

The implemented commands are:

```text
contextfish cei
contextfish compile --repo PATH [--task TEXT] [--task-class CLASS]
  [--owner-policy-sha256 HASH] [--capability-sha256 HASH]
  [--status-sha256 HASH] [--descriptors FILE]
contextfish analyze --pack FILE [--mode verification|acquisition] [--nodes N]
  [--action-limit N] [--searchmove ACTION_ID ...]
contextfish display --pack FILE
contextfish bench --corpus PATH [--repeat N] [--nodes N]
contextfish ledger --snapshot FILE
```

For example, save this body-free descriptor metadata as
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

Then compile the repository snapshot, inspect its board, and run an acquisition
search restricted to the generated inspect action:

```sh
CF=./crates/contextfish/target/release/contextfish
"$CF" compile --repo . --task "Find the failing contract" \
  --task-class failing_test --descriptors /tmp/context-descriptors.json \
  > /tmp/context-pack.json
"$CF" display --pack /tmp/context-pack.json
"$CF" analyze --pack /tmp/context-pack.json \
  --mode acquisition --nodes 4096 --action-limit 1 \
  --searchmove inspect:failing-contract
"$CF" bench --corpus packages/evals/fixtures/contextbench/v1 \
  --repeat 2 --nodes 4096
```

`compile` performs bounded, read-only Git metadata inspection. It hashes the
tracked diff but does not emit its body; the untracked identity is
metadata-only. Input validation excludes unsafe repository paths, followed
symlinks, `.git` internals, ignored files, and secret-like names. CLI JSON is
written to stdout by `compile`, `analyze`, `bench`, and `ledger`; `display`
writes a human-readable 64-square board. Diagnostics go to stderr, so redirect
only stdout when creating a pack.

Each optional `contextfish.repository-descriptors.v1` record adds body-free
candidate metadata and a bounded, forecastless `Inspect` action with the same
stable ID and an exact `source_sha256` precondition. If its candidate is active,
the action binds `source_piece_id`; an omitted/off-board candidate keeps a
source-less action that is still legal against the exact precondition. Its cost
is one action, the descriptor's exact `estimated_tokens`, and zero spend. The
action is a recommendation only: ContextFish does not perform the inspection.
A repository pack compiled without descriptors has no legal search action, so
`analyze` truthfully returns a stop outcome rather than inventing one.

## CEI v1

`contextfish cei` reads one UTF-8 JSON object per line from stdin and emits one
JSON object per line on stdout. Every request has exactly the fields allowed by
its command; unknown or misplaced fields are rejected. The protocol is
`contextfish.cei.v1`, request IDs are bounded ASCII identifiers, and an encoded
line is limited to 1,048,576 bytes.

The exact hello exchange before a position is installed is:

```json
{"command":"hello","protocol":"contextfish.cei.v1","request_id":"hello-1"}
{"protocol":"contextfish.cei.v1","request_id":"hello-1","response":"ready","ready_for":"hello","engine_version":"0.1.0","max_line_bytes":1048576}
```

The request has exactly `command`, `protocol`, and `request_id`. The ready
response has exactly the six fields shown. After `position`, ready responses
also include `position_sha256`, `world_sha256`, `policy_sha256`, and
`pack_sha256`; those optional hashes do not appear in the initial hello.

Install a compiled pack without constructing a second compiler schema:

```sh
jq -c '{command:"position",protocol:"contextfish.cei.v1",request_id:"position-1",pack:.}' \
  /tmp/context-pack.json
```

The alternative `position` form replaces `pack` with exactly one
`shadow_snapshot` in the closed `contextfish-shadow-request.v1` schema. Supplying
both or neither is invalid. A bounded acquisition request is:

```json
{"command":"go","protocol":"contextfish.cei.v1","request_id":"go-1","mode":"acquisition","limits":{"action_limit":16,"hard_time_ms":1000,"node_limit":4096,"soft_time_ms":250},"searchmoves":[]}
```

`limits` requires all four fields shown. `searchmoves` is an allowlist of
unique root action IDs. Persistent search defaults can be changed one at a time
before `go`, for example:

```json
{"command":"setoption","protocol":"contextfish.cei.v1","request_id":"option-1","name":"multipv","value":2}
```

Supported option names are `max_depth`, `quiescence_depth`, `multipv`,
`tt_entries`, `beam_width`, `acquisition_horizon`,
`max_forecasts_per_action`, `repetition_threshold`, and `cancel_poll_nodes`.
The remaining request forms are:

```json
{"command":"display","protocol":"contextfish.cei.v1","request_id":"display-1"}
{"command":"bench","protocol":"contextfish.cei.v1","request_id":"bench-1","corpus":"packages/evals/fixtures/contextbench/v1","repeat":2,"nodes":4096}
{"command":"stop","protocol":"contextfish.cei.v1","request_id":"stop-1","target_request_id":"go-1"}
```

A `go` emits zero or more `info` records followed by one `bestmove`; outcomes
are tagged `actions` or `stop`. `stop` targets only the named in-flight request.
Protocol output contains bounded IDs, hashes, integer score components, PV
steps, threats, and counters. It does not contain task/source bodies,
credentials, provider prompts, absolute paths, or chain-of-thought.

## Forecastless shadow acquisition

The metadata-only Python shadow snapshot does not invent outcome branches. Its
Rust compiler creates forecastless inspect actions. Acquisition ranks each such
action from the single bound candidate's declared metadata prior (authority,
relevance, maturity, risk, and cost) without projecting the candidate onto the
board or claiming an observation occurred. Forecastless results therefore have
no fabricated conditional continuation. Only a real, exact-hash observation
can advance the evidence epoch, after which callers must search again.

## Performance and limitations

Node-bounded runs, canonical identities, and stable tie-breaking are
deterministic. Wall-clock limits and timings are operational safety data and
are excluded from stable benchmark signatures. ContextBench measures board
compilation, search nodes, full identity/evaluator recomputation, observed
outcome apply/revert, MultiPV, TT probe/store, cancellation, and the full
twelve-case run. The separate `incremental_identity` microbenchmark reports
advisory signature-delta work and authoritative full SHA-256 work:

```sh
cargo bench --manifest-path crates/contextfish/Cargo.toml --bench incremental_identity
```

The pinned release run (`--repeat 2 --nodes 4096`) has corpus SHA-256
`d611b79488c7a22a68831778e869bda3f0ecc68df234d2d7190604b0ab5e50f7`,
manifest-contract SHA-256
`bfe2f4bd15d5083d605080a90f93048ac77bc9b0a26d97712221f7b175eeeb37`,
and configuration SHA-256
`c54def0e1029e7c9fb390023917dfb5a5143ca04d171dbc6bad1d9c0247bae15`.
Both detached repetitions have signature
`a8c2b53db694b3fc609708065aeff81cc15612e734f793ffd3e0e4512fcb1038`;
the stable report signature is
`aad5357caadb1f20fed52ef30250bebae5116f747a52e6a35e01241d5c346a1c`.
Two independently invoked reports, normalized only by the declared unstable
fields, both hash to
`42bfffa41d8942babc798084b4bf954c074a538dd461d188c700dc0139865c35`.

That run passes all preregistered gates: 12/12 exact action sets, 17/17
mandatory items, 9/9 forcing items, 9/9 required threats, 16/20 relevant items,
zero irrelevant items, and zero unsupported stale-forbidden selections. Its one
search-attributed exact win is a causal MultiPV win. Quiescence depth changes
the forcing-line search as designed, but produces zero oracle-exact causal wins
in this corpus; it is not credited as an improvement. The fixed baselines score
10/12 (`authority-first`), 7/12 (`shortest-first`), 10/12 (`task-keyword`),
and 11/12 (`transparent-greedy`). Exact ledger reuse occurs once, with five
stale rejections, one signature-collision rejection, and one loop detection.
The real exact-digest TT sample reports 9 probes, 5 stores, 4 hits, 5 misses,
zero collisions, 14 probe/store operations, and 13 search nodes. Host timing is
diagnostic only and is not an acceptance result.

The canonical SHA-256 is intentionally a full recomputation and can dominate a
transition. The first ContextBench corpus is small, synthetic, and
provider-free; it is a deterministic regression suite, not evidence of broad
AI-quality or cross-machine throughput. Search sees only admitted descriptors,
the ledger is local and unsynchronized, and no active-control policy or native
board UI ships in this slice.

## Clean-room boundary

ContextFish was independently designed with the public architecture and
behavior of official Stockfish `sf_18` at commit
`cb3d4ee9b47d0c5aae855b12379378ea1439675c` as a reference. It does not copy,
translate, link, bundle, or adapt Stockfish source, constants, tables, comments,
tuning data, bitboards, or NNUE weights. Stockfish is not a build, runtime,
benchmark, or correctness dependency, and this repository contains no literal
Stockfish sidecar or adapter.

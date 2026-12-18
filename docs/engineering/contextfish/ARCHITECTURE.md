# ContextFish architecture

Status: implemented experimental, local-first vertical slice; production
integration is default-off and shadow-only.

ContextFish compiles a bounded repository/task snapshot into a semantic 8x8
board, searches the position for the next evidence action, and returns a
ranked, inspectable recommendation. The board is an attention budget, not a
claim that a repository has only 64 relevant facts. Everything outside the
active frontier remains a candidate or a content-addressed ledger record.

The engine is advisory in this slice. It cannot authorize a read, a command, a
model or provider call, a tool invocation, a file or Git mutation, a skipped
gate, or a final claim. The existing Lattice coordinator creates and durably
records its ordinary plan before optional shadow analysis runs. Turning shadow
analysis off restores the exact pre-ContextFish path.

The normative wire, board, identity, search, shadow, and benchmark contracts
are pre-registered in [CONTRACT.md](CONTRACT.md). This document explains why
the parts fit together and records the implementation boundary.

## Layers

```text
repository + task descriptors
           |
           v
  deterministic compiler  ---> bounded exact-provenance ledger
           |
           v
  ContextPack / 64-square active board
           |
      +----+----+
      |         |
 verification  acquisition
 Builder/Skeptic  value of information
      |         |
      +----+----+
           |
           v
 library result -> CEI/CLI -> optional coordinator shadow comparison
```

The standalone Rust crate is intentionally outside the native application Cargo
workspace. It has no network client, provider SDK, credential access, native UI
dependency, or CAD execution capability. Its library API is authoritative; the
CLI and JSON-lines Context Engine Interface (CEI) are adapters around the same
validated types.

## Semantic chess state

Files A through H are semantic lanes: authority, task/hypothesis, source,
evidence, runtime, Git, safety, and external/untrusted information. Ranks one
through eight are evidence maturity from discovered through exact-world locked.
Ranks describe evidence state, not confidence percentages.

Pieces describe the job an item performs:

- King: the owner goal and constraints that cannot be traded away.
- Queen: the current plan or leading hypothesis.
- Rook: direct authoritative structure.
- Bishop: cross-layer evidence or dependency.
- Knight: a nonlocal or speculative high-information lead.
- Pawn: raw or unresolved detail that may mature or be promoted.

White is the Builder argument and Black is the Skeptic argument. Color does not
mean trusted/untrusted or good/bad. A black authoritative failing test can be
more important than a white speculative source clue.

One active piece occupies exactly one lane/maturity square. The compiler places
mandatory authority, safety, current-diff, failing-test, and forcing items
first. A mandatory collision fails compilation; it is never silently pruned.
Optional collisions remain off-board with a stable omission reason. An
aggregate is legal only when it retains recoverable member IDs and an exact
member-set digest.

Moves are domain actions rather than decorative chess geometry. They include
inspect, follow, run-test, verify-Git, challenge, corroborate, mature, relane,
resolve-contradiction, evict, promote, switch-hypothesis, ask-owner, and stop.
Apply/revert is exact. Capture displaces active context but does not delete the
ledger evidence. Promotion preserves source identity. Acquisition never
pretends that an unknown observation has happened: only an exact-hash observed
outcome advances the evidence epoch and permits a new position.

## Compilation and exact identity

Compilation is read-only and proceeds as an anytime sequence:

1. capture exact Git/tree/dirty/task/policy facts;
2. admit the mandatory authority and safety spine;
3. rank source, test, failure, dependency, diff, and Git candidates; and
4. admit eligible exact-bound summaries from the local ledger.

The compiler can hash tracked diff bytes but does not retain or emit them.
Untracked bodies are not read by default. Ignored files, `.git` internals,
secret-like names, followed symlinks, absolute paths, and unrelated untracked
content are excluded. Candidate and omission explanations use stable IDs,
classes, sizes, and hashes rather than source bodies.

Every position has two deliberately unequal identities:

- an incrementally maintained 64-bit signature used to choose a table bucket
  and detect possible repetition; and
- a canonical SHA-256 digest that gates every authoritative hit, persisted
  reuse, and externally visible result.

The SHA-256 identity binds the Git state, task and policy, all active and
candidate identities, hypotheses, forcing items, evidence epoch, budgets that
change legality, and compiler/evaluator/engine/protocol versions. A 64-bit
match with a different exact digest is counted as a collision and is a miss.

The ledger is bounded per project. Exact source records may survive an
unrelated world change only when every source and dependency binding still
matches and all producer/policy scope checks pass. Position and search records
require the exact world and position digests. Invalid, stale, corrupt, torn,
oversized, or unsupported records fail closed and are cheap to rebuild.

## Two search semantics

Verification is an explicit alternating game over admitted evidence. Builder
tries to support the current conclusion; Skeptic chooses an admitted
contradiction, missing prerequisite, stale binding, or counterexample. Because
there is a real opponent and deterministic transitions, ContextFish can use an
independently implemented negamax principal-variation search with alpha-beta
bounds. The claim is still limited: an admitted Skeptic cannot prove an unread
file harmless.

Acquisition has uncertain outcomes. ContextFish therefore uses bounded
best-first/beam value-of-information planning, not adversarial alpha-beta. It
ranks information gain, authority, task/dependency proximity, contradiction
resolution, safety, and integer cost. Only the first action is actionable; when
an action has declared outcome branches, later plies are labeled conditional
forecasts. After an observed exact-hash outcome, the engine advances the
evidence epoch and replans.

The production shadow compiler deliberately creates forecastless inspect
actions: descriptor metadata does not justify inventing outcome probabilities
or effects. For one unambiguous candidate binding, acquisition uses a
deterministic metadata information prior without projecting that candidate onto
the active board or mutating the position. Such a result has no fabricated
conditional continuation. Only an explicit exact-hash observation can advance
the epoch and trigger a new search.

Both modes share validated state, the transparent integer evaluator, budgets,
MultiPV result formatting, cancellation, exact identities, repetition state,
and stable tie-breaking. Implemented search machinery includes iterative
deepening, last-completed-iteration recovery, distinct MultiPV roots, bounded
transposition storage with exact/lower/upper bounds for verification, legal
cached-move revalidation, history-informed deterministic ordering, forcing-item
quiescence, no-progress repetition detection, guarded reductions, and hard
node/action/token/spend/time limits.

The evaluator is deliberately reviewable. It publishes named integer terms for
authority, relevance, freshness, evidence, maturity, contradiction, forcing,
hypothesis support/opposition, cost, redundancy, untrusted exposure, safety,
information gain, and stability. ContextFish does not contain or claim NNUE.

## CEI and CLI

CEI v1 is strict UTF-8 JSON Lines. The maximum request line is 1 MiB, unknown
fields are rejected, collections and strings are bounded, and protocol
negotiation is explicit. The engine emits IDs, hashes, integer score terms,
threat IDs, statistics, and action-ID PVs. It never emits task/source bodies,
provider prompts, credentials, chain-of-thought, or absolute paths.

The implemented CLI operations are:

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

The optional closed `contextfish.repository-descriptors.v1` input creates one
deterministic forecastless `Inspect` action per body-free descriptor. Its stable
ID and source hash become the action ID and exact precondition; token cost is
the descriptor's declared estimate. An active candidate binds its piece ID,
while an off-board collision remains source-less but legal. This makes
repository compile→analyze useful without making a recommendation executable.
A compile with no descriptors remains a passive pack and truthfully stops.

A CEI session loads either a compiled pack or the closed metadata-only shadow
snapshot that the Rust compiler deterministically converts into a pack. The two
inputs are a strict tagged choice; arbitrary raw compiler input is rejected.
Normal CLI/library consumers use `pack`, while the Python shadow bridge uses
`shadow_snapshot` so it does not duplicate Rust board logic. The initial hello
has an exact three-field request and six-field ready response:

```json
{"command":"hello","protocol":"contextfish.cei.v1","request_id":"h1"}
{"protocol":"contextfish.cei.v1","request_id":"h1","response":"ready","ready_for":"hello","engine_version":"0.1.0","max_line_bytes":1048576}
```

No position/world/policy/pack hashes are present before installation. The
`position` ready response adds all four. A strict `go` request supplies all four
limit fields:

```json
{"command":"go","protocol":"contextfish.cei.v1","request_id":"g1","mode":"acquisition","limits":{"action_limit":64,"hard_time_ms":1000,"node_limit":4096,"soft_time_ms":250},"searchmoves":[]}
```

The command set is exactly `hello`, `position`, `setoption`, `go`, `stop`,
`bench`, and `display`. `position` accepts exactly one of `pack` or
`shadow_snapshot`; `go.searchmoves` is a unique root allowlist. Search defaults
such as `multipv`, depth, quiescence, beam width, acquisition horizon, TT size,
forecast cap, repetition threshold, and cancellation polling are changed with
one bounded `setoption` request at a time. A search emits zero or more `info`
records and one terminal `bestmove`; a targeted `stop` can cancel the named
in-flight search without stopping the CEI input loop. The stop is acknowledged
only when it atomically claims that matching request while it is still running;
a wrong, already completed, or already claimed target receives a bounded error.
Once acknowledged, the named search terminates with a canceled `bestmove` and
no recommendations.

## Shadow integration

Production composition recognizes only `LATTICE_CONTEXTFISH_MODE=off|shadow`;
`off` is the default. Shadow mode requires an absolute operator-configured
`LATTICE_CONTEXTFISH_BIN` and starts no process at import or coordinator
construction. The adapter invokes no shell, uses a minimal credential-scrubbed
environment, sends bounded canonical CEI requests, enforces snapshot,
line/output, node/action, time, and cancellation limits, and normalizes missing,
malformed, incompatible, canceled, and timed-out analysis into advisory states.
The v1 selector/pipe transport is truthfully unsupported on Windows and returns
`platform_pipe_io` before spawn; this does not stop the baseline turn.

The coordinator commits its ordinary `ToolPlan` and appends `plan_created`
before calling the observer outside the state lock. It then rechecks
cancellation and terminal state before appending one hash-chained
`contextfish_shadow_compared` event. The event holds request/world/policy/result
hashes, action IDs, agreement, threat IDs, budget facts, and a bounded diagnostic
code. It does not alter planning, execution, repair, resume, validation,
capabilities, generation state, or router messages.

A future active policy must be a separate, measured, reviewed change. It would
need explicit authority boundaries, rollout/rollback controls, broader held-out
evaluation, and proof that recommended reads/actions still pass existing tool,
approval, source-policy, containment, validation, and product-truth gates. A
future native UI can render the public board/trace schema without moving search
or repository reads into the UI process.

## Clean-room reference and GPL boundary

The implementation was designed independently after inspecting the public
architecture and behavior of official Stockfish `sf_18` at exact Git commit
[`cb3d4ee9b47d0c5aae855b12379378ea1439675c`](https://github.com/official-stockfish/Stockfish/commit/cb3d4ee9b47d0c5aae855b12379378ea1439675c).
It does not copy, translate, link, bundle, or adapt Stockfish source, constants,
tables, comments, tuning data, magic bitboards, or NNUE weights. Stockfish is
not a build, runtime, benchmark, or correctness dependency.

General techniques such as iterative deepening, principal-variation search,
alpha-beta bounds, transposition tables, move ordering, and quiescence were
implemented against ContextFish's own state, rules, evaluator, and tests. An
external literal-Stockfish negative control is not implemented: there is no
literal sidecar, adapter, bundled binary, or runtime lookup in this slice. Any
future comparison must remain separately installed, research-only and
default-off, record exact binary provenance, and satisfy applicable GPL
obligations without entering the core dependency graph.

## Current limitations

- The first corpus is small, synthetic, and provider-free; it cannot establish
  broad AI-quality improvement or statistical significance.
- Verification covers admitted challenges only. Declared acquisition forecasts
  after the first action are conditional, while production shadow actions are
  forecastless metadata-prior rankings rather than outcome predictions.
- The engine advises action IDs; it does not perform repository reads or tools.
- Ledger storage is local per project and deliberately has no synchronization.
- Stable benchmark signatures exclude wall time. Diagnostic throughput varies
  by machine, and authoritative canonical SHA-256 recomputation may dominate a
  transition even when the advisory 64-bit signature delta is cheap.
- Active control, a native board UI, a learned evaluator, Windows shadow pipe
  transport, and a literal Stockfish comparison are not included in this
  vertical slice.

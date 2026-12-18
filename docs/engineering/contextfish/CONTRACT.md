# ContextFish v1 implementation contract

Status: pre-registered experimental contract. This document fixes the first
vertical slice's interfaces and acceptance checks before evaluator tuning.

## Scope and boundaries

ContextFish is a clean-room Rust context engine. It uses a chessboard and chess
piece roles as a typed active-context model, plus independently implemented
search techniques that are useful outside chess. It does not copy, translate,
link, or bundle Stockfish code, tables, constants, comments, weights, or data.

The architecture reference is the official Stockfish 18 tag
`cb3d4ee9b47d0c5aae855b12379378ea1439675c`. The implementation studies the
public behavior and general algorithms, then defines its own domain state,
evaluation, rules, limits, and tests. Literal Stockfish remains an optional,
default-off research comparison and is not a correctness dependency.

The first production seam is advisory shadow analysis. ContextFish cannot
authorize a read, model call, tool execution, edit, Git mutation, skip, final
claim, or approval. Missing, corrupt, incompatible, timed-out, or canceled
analysis leaves the existing coordinator result unchanged.

## Component and ownership map

```text
crates/contextfish/src/model.rs       versioned domain types and validation
crates/contextfish/src/identity.rs    canonical SHA-256 and advisory signature
crates/contextfish/src/board.rs       board transitions and rulebook invariants
crates/contextfish/src/compiler.rs    repository/task -> board and pack
crates/contextfish/src/ledger.rs      bounded per-project exact-provenance cache
crates/contextfish/src/eval.rs        transparent incremental score accumulator
crates/contextfish/src/search.rs      verification and acquisition search
crates/contextfish/src/protocol.rs    bounded Context Engine Interface (CEI)
crates/contextfish/src/bench.rs       deterministic ContextBench and baselines
crates/contextfish/src/main.rs        CLI and JSON-lines protocol entry point
```

The crate is independent of both application Cargo workspaces. Its public
library API is the source of truth; the CLI and Python shadow adapter are thin
consumers of the same API.

## Board and piece rulebook

The board is the active frontier, never the whole repository. The off-board
ledger and candidate pool retain everything not admitted into the 64-square
attention budget.

Files are semantic lanes and ranks are evidence maturity:

| File | Lane |
| --- | --- |
| A | owner instructions and repository policy |
| B | task, plan, questions, and hypotheses |
| C | source, symbols, dependencies, and contracts |
| D | tests, measurements, evidence, schemas, and proof |
| E | runtime, tools, commands, failures, and observations |
| F | Git, diffs, worktrees, branches, commits, and PRs |
| G | safety, validation, permissions, trust boundaries, and risk |
| H | external documentation, research, provider facts, and untrusted input |

Ranks 1 through 8 mean raw/discovered, retrieved, parsed, task-relevant,
corroborated, tested, accepted for this conclusion, and locked for this exact
world/task/policy position. Rank 8 is not universal truth.

King = owner goal and immutable authority constraints. Queen = leading plan or
hypothesis. Rook = direct authoritative structure. Bishop = cross-layer
evidence/dependency. Knight = nonlocal or speculative high-information lead.
Pawn = raw or unresolved detail. White is Builder support; Black is Skeptic
challenge. Color is an argument role, not trust.

One active piece occupies one exact lane/maturity cell. Candidate collisions
remain off-board with an explicit omission reason. Mandatory collisions or more
than 64 mandatory pieces fail compilation instead of silently pruning an
authority, safety, current-diff, failing-test, or forcing item. A compiler may
admit a hash-bound aggregate piece only when its member identities remain
recoverable and the aggregation rule is explicit.

Typed moves cover inspect, follow, run-test, verify-Git, challenge,
corroborate, mature, relane, resolve-contradiction, evict, promote,
switch-hypothesis, ask-owner, and stop. Capture resolves/displaces active
context but never deletes ledger evidence. Promotion retains source identity.
Check means an unresolved critical forcing item blocks a safe conclusion.
Repetition means the same exact evidence epoch and action stream made no
progress. Draw/stalemate means honest insufficiency or exhausted budget.

## Identity and cache authority

Every position has two deliberately unequal identities:

1. a deterministic incrementally maintained 64-bit signature for table
   indexing and repetition hints; and
2. a canonical SHA-256 digest that binds the world, task, board and candidate
   identities, hypotheses, forcing items, observations, budgets that affect
   legality, and compiler/evaluator/engine/protocol/producer versions.

A signature match never authorizes reuse, a skip, persistence, or an external
claim. Transposition and ledger probes must match the full digest and
provenance, then revalidate the cached move or source binding. Collision tests
must force equal 64-bit signatures with different SHA-256 digests and observe a
miss/collision, never a hit.

World identity binds the Git commit and tree, SHA-256 of the tracked dirty
diff, SHA-256 of an untracked metadata-only manifest, task digest and class,
owner/policy digest, relevant capability/status digests, and all policy
versions. Ignored files and untracked bodies are never read by default.
Secret-like, credential, `.git`, absolute personal-path, and unrelated
untracked content is neither persisted nor emitted.

## Search contracts

Verification is an explicit alternating Builder/Skeptic game over already
admitted evidence and challenges. It may use independently implemented
negamax/PVS with alpha-beta bounds, iterative deepening, exact/lower/upper TT
entries, move ordering, MultiPV, and bounded forcing-item quiescence. Its claim
is limited to admitted challenges; it cannot prove an unread file harmless.

Acquisition actions have unknown outcomes. Acquisition therefore uses bounded
best-first/beam value-of-information planning, not adversarial alpha-beta. A
line beyond the first action is a labeled conditional forecast. Only the first
real action is recommended; an observed exact-hash outcome advances the
evidence epoch and requires replanning.

Both modes share positions, evaluator components, ledger bindings, budgets,
traces, MultiPV, cancellation, and deterministic tie-breaking. Iterative
deepening returns only the last completed iteration. Soft time may stop before
another iteration; hard time, node, action, token, spend, or cancellation limits
stop promptly. Deterministic tests use node bounds, never wall-clock ordering.

Low-value late acquisition candidates may be reduced, but mandatory authority,
safety, current-diff, failing-test, unresolved-contradiction, and selected
authoritative anchors are exempt. A surprising shallow score receives a full
re-search. Every score exposes integer component terms; non-finite input is
rejected and no NNUE claim is made.

## Context Engine Interface v1

CEI is UTF-8 JSON Lines with a maximum line size and strict schema/version
negotiation. Every request contains `protocol`, `request_id`, and `command`.
The protocol name is `contextfish.cei.v1`. Commands are `hello`, `position`,
`setoption`, `go`, `stop`, `bench`, and `display`; `go.searchmoves` restricts
the root actions. `position` accepts exactly one of a validated compiled
`ContextPack` or the closed metadata-only `contextfish-shadow-request.v1`
snapshot, which the Rust compiler maps to the same pack type. It never accepts
task/source bodies or arbitrary compiler commands. Responses are `ready`,
`info`, `bestmove`, `bench`,
`display`, `stopped`, or a bounded structured `error`.

`info` contains depth, completed iteration, nodes, score components, TT
probe/store/hit/miss/collision counts, threats, exact position/policy hashes,
and action-ID PVs. It never contains chain-of-thought, task/source bodies,
credentials, or absolute paths. `bestmove` is a ranked next action or a truthful
supported, unknown, exhausted, canceled, or unsafe stop.

`stop.target_request_id` is target-scoped. A `stopped` acknowledgement is
emitted only if the stop atomically claims the matching request while that
search is still running. Wrong, completed, or already claimed targets are
rejected. An acknowledged stop produces a terminal canceled `bestmove` for the
named search with no recommended actions; it does not terminate the CEI loop.

## Shadow integration contract

The Python coordinator accepts an optional shadow observer. Default `None`
preserves the baseline byte-for-byte. When explicitly enabled, it receives an
immutable, canonical, bounded snapshot of request digest, facts,
requirements, attachment hashes, admitted descriptor metadata, registry
fingerprint, and policy version. It does not receive private attachment bodies
or permission to inspect the repository.

The baseline `ToolPlan` is persisted first. Shadow output is then compared with
the durable baseline action IDs and appended as one hash-bound journal event:

```json
{
  "schema_version": "contextfish-shadow.v1",
  "state": "completed|unavailable|unsupported|timed_out|canceled|invalid",
  "request_sha256": "...",
  "world_sha256": "...",
  "policy_sha256": "...",
  "result_sha256": "...",
  "recommended_action_ids": [],
  "baseline_action_ids": [],
  "agreement": "exact|partial|none|not_compared",
  "threat_ids": [],
  "budget": {},
  "diagnostic_code": null
}
```

Ordinary adapter failures are normalized into the event and never enter router
messages, `ToolPlan`, execution, resume, validation, capability state, or the
generation record. Cancellation and terminal-state races suppress late shadow
publication.

## ContextBench v1 pre-registration

The provider-free corpus has twelve answer-key-separated tasks:

1. cold-start Git/status orientation;
2. failing-test root-cause selection;
3. merged-versus-open branch discrimination;
4. stale handoff versus current source/test truth;
5. dependent cache invalidation after a blob change;
6. irrelevant keyword-rich distractors;
7. a low-prior mandatory owner/safety/test constraint;
8. two competing hypotheses requiring distinct MultiPV roots;
9. an unresolved forcing item requiring quiescence;
10. an exact-evidence-epoch action loop;
11. shared duplicate work benefiting from ledger reuse; and
12. malformed, corrupt, collision, and injection-like inputs.

Baselines are authority-first, shortest-first, task-keyword, and the same
transparent greedy scorer without MultiPV/TT/search. The engine never receives
an answer key. Metrics include exact success, mandatory/forcing coverage,
stale reuse, relevant/irrelevant selection, estimated bytes/tokens, depths,
nodes, TT statistics, loop/threat detection, PV stability, baseline agreement,
and reproducible position/pack/result hashes.

Acceptance targets are fixed before tuning:

- zero stale-cache acceptance and zero signature-only authoritative reuse;
- 100% mandatory owner/safety/forcing retention;
- identical node-bounded results and hashes across repeat runs;
- prompt cancellation within the documented polling bound;
- exact success no worse than authority-first;
- at least one exact win over authority-first causally attributable to search,
  including at least one MultiPV control/treatment win;
- 100% required-threat coverage and zero unsupported stale-forbidden
  selections;
- report quiescence control/treatment outcomes without crediting an exact win
  unless the deeper treatment is oracle-exact and the depth-zero control is
  not; and
- a stable `ContextBench` signature that excludes wall-clock measurements.

If these targets are not met, the benchmark reports the negative result. The
policy or evaluator is fixed within scope; answer keys and baselines are not.

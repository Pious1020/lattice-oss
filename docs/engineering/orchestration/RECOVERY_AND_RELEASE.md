# Recovery, selective regeneration, and release

## Replayable progress and cancellation

Each assistant turn has an append-only JSONL journal. Events have monotonic
stable cursors, the previous event hash, their own SHA-256, the turn/generation,
and strict-JSON payloads. Appends flush the file and containing directory.

On append, only a torn final line may be repaired; a complete malformed record,
broken sequence, changed payload, or hash mismatch is corruption and fails
closed. `replay_events(..., after_event_id=...)` supports transport reconnects.
If a process commits terminal state and crashes before appending the terminal
event, `resume_turn` appends `terminal_state_recovered` without replanning or
rerunning tools.

Cancellation and result publication share one coordinator lock. The
cancellation token is set while that lock is held, and every start, failure,
artifact publication, and plan-completion boundary rechecks it under the same
lock. A non-cooperative runtime may return late, but its result cannot publish
after cancellation wins the boundary.

## Verified partial regeneration

`PartialRegenerationEngine` executes a deterministic topological `NodeSpec`
DAG. Dependency inputs are classified as feature, interface, assembly,
evidence, policy, or tool-version facts. A changed node dirties its full
downstream closure, so topology/interface edits naturally invalidate assembly
solve, interference/contact, cross-part validation, BOM, scene, and package
nodes when those nodes are represented in the DAG.

A parent node is reused only when all of the following verify:

- node specification and complete input fingerprint;
- upstream artifact hashes;
- executor and verifier IDs/versions;
- validation policy version and `pass` status;
- feature/assembly source hashes;
- interface/reference hashes;
- required evidence hashes; and
- every artifact’s path containment, regular-file status, size, and SHA-256.

Unproven reuse falls back to execution. Reused bytes are copied into the child
generation, rehashed before and after the copy, and published by atomic rename;
repository artifacts are never hardlinked. The result records exact
`reran_nodes`, `reused_nodes`, source generation, and artifact hashes.

Each node attempt has a generation, lease epoch, unpredictable worker token,
and input fingerprint. Late or stale workers cannot publish. Cancellation
discards the attempt directory. A process crash leaves a partial manifest;
restart verifies completed records, skips only valid work, and resumes with the
same plan. A previously published generation is idempotent only if its manifest
and artifacts still verify.

`iterate_design` uses this path when supplied a typed execution plan and parent
generation. When no reusable DAG exists, it performs the conservative full
controller run. The legacy `would_skip_part_specs` field remains only as an
always-empty compatibility field; actual work is reported by rerun/reuse
records.

## Formal approval records

`ApprovalGateService` persists terminal `ApprovalDecision` records in the
canonical state store. Every decision:

- is made by a human actor;
- binds to one verified immutable `Version` generation and its canonical state
  hash;
- contains rationale, affected entity/artifact bindings, and a decision hash;
- is immutable by ID;
- permits exact idempotent replay; and
- can change only through a new decision that explicitly supersedes the active
  decision with the same gate/check identity.

The formal gates are:

1. design review;
2. manufacturing review;
3. supplier release;
4. physical validation;
5. named waiver/deviation records; and
6. final release.

An approved final release cannot be recorded until design, manufacturing,
supplier, and physical gates all have explicit active approvals. A new
generation or state hash makes every prior decision ineffective.

Waivers name the checks they cover. They remain visible metadata but never
rewrite evidence, satisfy an approval gate, replace physical validation, or
make `can_release` true. Overlapping active waivers and duplicate active gate
decisions are rejected.

The older in-memory pending-request helpers remain for compatibility only. They
are not release authority and are not consulted by `ApprovalGateService` or
capability-tier derivation.

## Release-state interpretation

There are two intentionally separate truths:

- `CapabilityState` says which engineering evidence tiers are currently
  demonstrated.
- `ApprovalGateService.release_status` says whether the exact reviewed immutable
  generation has all required human decisions.

The coordinator’s initial capability record therefore leaves `human_released`
as `not_evaluated`. A transport must present the immutable generation for human
review, record decisions through `ApprovalGateService`, and derive/display the
release state for that reviewed generation. It must not mutate the original
generation to insert an approval or treat a later state hash as the same
reviewed snapshot.

## Rollback

All schema and service changes are additive/versioned. No destructive data
migration is required. Code rollback uses ordinary revert commits in reverse
order. Runtime rollback selects an earlier verified immutable generation or
reruns from its parent; it never edits a published generation in place.

A Git-native history restore follows that same rule: it verifies an earlier
design commit, forks a fresh run and named design branch, restores authored
intent only, and recomputes geometry, checks, artifacts, evidence, packaging,
and approval applicability. It never rewinds an operational run or treats the
selected commit's derived evidence as current.

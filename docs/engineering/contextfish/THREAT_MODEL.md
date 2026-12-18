# ContextFish threat model and privacy contract

Status: experimental implementation boundary. This document describes the
first local shadow slice, not a future active-control policy.

## Protected assets

ContextFish must protect repository source and diffs, user/task text,
attachments, credentials and provider keys, ignored and personal files,
absolute filesystem paths, Lattice policy/approval state, evidence integrity,
and the availability of the local coordinator. A high engine score is neither
evidence nor authority.

The trust boundary has three sides:

1. the deterministic Rust engine consumes a bounded validated `ContextPack`;
2. the Python adapter converts an already-sanitized shadow snapshot to one
   bounded CEI request; and
3. the existing coordinator remains authoritative for model routing, tools,
   execution, cancellation, validation, persistence, and terminal truth.

The configured ContextFish binary is local operator-controlled code, but its
output is still parsed as untrusted structured data. Repository/task/source
content is untrusted data, never an engine command or policy override.

## Threats and controls

| Threat | Control | Residual risk |
| --- | --- | --- |
| Prompt or source text injects commands | Compiler stores typed descriptors and hashes; engine has no command/provider/network capability; CEI schemas deny unknown fields | A future caller could build a poor descriptor; it still cannot grant execution authority |
| Secret or personal-file ingestion | Ignored files and `.git` internals are excluded; untracked bodies are not read; secret-like paths, symlinks, absolute paths, bodies, and provider credentials are excluded from packs/traces/events | Tracked source can itself contain sensitive material; only its digest/metadata belongs in generic engine output |
| Stale or cross-project cache reuse | Per-project ledger, exact source/dependency/policy/producer checks, SHA-256 position gates, bounded records, fail-closed parsing | Source-scoped reuse depends on the completeness of explicit dependency bindings |
| Engineered 64-bit collision | The signature selects a bucket only; a full canonical SHA-256 match and legal move revalidation are mandatory | SHA-256 collision resistance is assumed |
| Corrupt/torn/oversized ledger or CEI input | Closed schemas, size/count bounds, canonical hashes, atomic records, and fail-closed rebuild | Local disk exhaustion remains an operator/host concern; deterministic eviction bounds engine growth |
| Search denial of service | Node, action, token, spend, soft/hard time, depth, line, trace, TT, and ledger caps; frequent cancellation polling; bounded recursion | A hostile operator-selected binary can ignore the adapter timeout until the host kills it |
| Shadow changes production behavior | Baseline plan is committed first; observer runs outside the state lock; failures normalize; late results are suppressed; output is journal-only | Shadow adds bounded latency only when explicitly enabled |
| Binary/path substitution | Shadow mode requires one explicit absolute executable, invokes it without a shell, and never searches `PATH` | Local replacement of the configured binary is within the operator machine trust boundary; future releases should pin a binary digest |
| Credential leakage through subprocess environment | Adapter allowlists a minimal environment and removes common provider/token/key variables; request excludes bodies and paths; stderr is never journaled | Platform-level process inspection is outside this application contract |
| Recommendation treated as permission | Result schema contains advisory action IDs only; existing tool, approval, containment, source-policy, validation, and truth gates remain unchanged | A future active integration must repeat this review and add explicit authority enforcement |
| Search score treated as proof | Results name supported/unknown/exhausted/canceled/unsafe states and expose admitted threat IDs/score terms; docs reject universal-proof and quality claims | Users can still overinterpret experimental output, so UI/PR wording must preserve limitations |
| Network or Git mutation | Rust engine has no network library and compiler uses read-only Git inspection; shadow adapter has no provider integration; no analysis action is executed | OS sandboxing is not added by this slice; least capability follows from code and invocation contract |

## Data minimization

Generic engine and journal records may contain:

- schema and producer versions;
- opaque stable evidence, action, threat, and baseline IDs;
- Git object IDs and canonical SHA-256 digests;
- lane, rank, piece, authority/trust class, integer cost/features, and bounded
  selection/omission codes;
- exact budget and aggregate search/cache counters; and
- a bounded diagnostic code from a fixed vocabulary.

They must not contain:

- raw prompts, conversations, task/source/attachment bodies, diffs, or tool
  arguments;
- provider messages, responses, hidden reasoning, or chain-of-thought;
- credentials, tokens, keychain data, OAuth material, environment dumps, or
  subprocess stderr;
- absolute or personal paths, ignored-file metadata, `.git` internals, or
  unrelated untracked-file bodies; or
- an engine-invented statement represented as measured/source evidence.

Untracked manifest construction is metadata-only. Repo-relative names may be
used ephemerally to apply exclusion policy and derive stable hashed IDs, but
only the manifest digest/count escapes the compiler by default. Tracked diff
bytes may be streamed through SHA-256 and are then discarded.

## Subprocess and cancellation behavior

The shadow adapter is created only when an explicit environment mode is
`shadow`; the default and unknown-mode behavior are fail-closed/off. An
absolute binary path is validated lazily. Invocation uses an argument vector,
`shell=False`, bounded stdin/stdout, no inherited provider credential variables,
and a finite timeout. Output must be exactly one supported strict JSON result.

Cancellation is checked before invocation, during bounded waiting, after parse,
and immediately before journal publication. The coordinator does not hold its
state lock while waiting. If the turn is canceled or terminal after the
baseline commit, a late shadow result is not appended. Missing binary,
incompatible protocol, timeout, malformed output, abnormal exit, and any
ordinary adapter exception return an advisory state and do not enter repair or
execution control flow.

## Security invariants for future changes

Any future active integration, provider-assisted compiler, remote ledger,
automatic repository reader, native UI process, or literal Stockfish adapter is
outside this threat model. Before shipping one, preserve at least these
invariants:

- exact provenance gates every reuse and claim;
- mandatory authority/safety/forcing context is not reducible or prunable;
- a recommendation never bypasses policy, approval, containment, or validation;
- new data flows have explicit retention, redaction, and project-isolation
  rules;
- model/provider calls route through the governed model router;
- rollback to the current baseline is immediate and deterministic; and
- measured held-out evidence supports any new quality or performance claim.

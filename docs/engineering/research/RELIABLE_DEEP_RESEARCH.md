# Reliable deep research protocol v1

Status: shipped, experimental v1
Protocol: `lattice.research/v1`
Search policy: `lattice.search-policy/1.0.0`
Search ranker: `lattice.search-ranker/1.0.0`
Document policy: `lattice.document-policy/1.0.0`
Evidence schema: `lattice.research-evidence/v1`
Team protocol: `lattice.deep-research-team/v1`
Prompt suite: `lattice.deep-research@1.0.0`

This document describes the implemented additive deep-research subsystem. It does not change
assistant protocol v1 or the native-client contract. Retrieved content is untrusted evidence,
never control input. A research result is not measured geometry, physical validation,
manufacturing approval, or a safety decision.

Experimental means the API and durable contracts are versioned and deterministic tests cover the
provider-free path, but this repository records no live Z.AI search, reader, or model call as release
evidence. Operators must use capability discovery instead of assuming that a configured dependency
is operational on a particular host.

No live call was authorized for this work. Two pre-existing model-router test invocations
accidentally inherited an ambient `ZAI_API_KEY` and completed before the provider-free environment
guard was applied. Their provider output was discarded and is not product evidence. One audit was
reviewed before pruning and recorded 162 input and 63 output tokens with a local audited
estimate of USD 0.001431; the other call's usage and cost are unknown. Pytest's automatic temporary
retention subsequently pruned both original audit artifacts despite a preservation instruction.
A diagnostic environment filter also emitted the credential into an internal Codex tool-result
transcript at approximately 2026-07-18 05:07:23 CDT. It was not written to the repository or shell
history, and repository hygiene found zero credential findings, but the exposed Z.AI key requires
rotation. All remaining acceptance commands explicitly remove supported provider credentials.

## Implemented product modes

| Mode | Required input and permission | Implemented work | Normal terminal projection |
|---|---|---|---|
| `quick_search` | A question and `allow_web_search=true` | Reliable-search v1 builds and discloses a small query plan, executes bounded provider attempts, enforces filters locally, ranks, and deduplicates | Ranked untrusted discovery records, attempts, failures, and partial reasons |
| `document_read` | One `known_url` using public HTTPS and `allow_web_search=true` | The document lane attests and hashes PDF bytes, then invokes the contained PDF parser when that capability is operational | One page-preserving PDF document, citation metadata, or a typed unavailable/failed result |
| `deep_research` | A question, `allow_web_search=true`, and `allow_external_model=true` | Strategist, scout, document analyst, verifier, at most one targeted follow-up round, and synthesizer operate over one admitted evidence ledger | A coordinator-rendered report containing only admitted, resolvable claims and explicit gaps/conflicts |
| `local_attachment` | One canonical-base64 PDF attachment and `allow_web_search=false` | The run-scoped local vault verifies exact bytes and the contained parser extracts page evidence; this v1 mode has no model stage | Local document/citation metadata plus the coordinator's evidence-only report projection |
| unavailable or partial | A valid request whose required provider, model, acquisition, parser, or budget capability is missing or stops | Preflight and completed evidence are preserved | Typed `unavailable`, `partial`, `failed`, or `canceled`; never a fabricated success |

Quick search does not read its results. The shipped deep-research document analyst attempts selected
URLs through the PDF-only document service. It does not use the repository's separate provider
reader, so an HTML landing page or ordinary HTML result is reported as unavailable/not-PDF rather
than converted into evidence. PDF-embedded links are not followed.

The public API accepts an attachment only for `local_attachment`; it does not accept attachments in
`deep_research`. `allow_attachment_content_to_external_model` is retained as an explicit permission
bit, is valid only with external-model permission, and defaults false in trusted clients. The v1
local-attachment plan invokes no external model even when both bits are true, so attachment bytes
and extracted text remain local in this implementation.

## Public request and permissions

The HTTP request is strict and rejects unknown fields:

```json
{
  "protocol_version": "lattice.research/v1",
  "idempotency_key": "caller-unique-token",
  "workspace_id": "opaque-workspace-id",
  "mode": "deep_research",
  "question": "The exact research question",
  "freshness": "current",
  "allow_web_search": true,
  "allow_external_model": true,
  "allow_attachment_content_to_external_model": false,
  "domain_filters": ["example.org"],
  "known_url": null,
  "attachment": null,
  "budgets": {}
}
```

Identifiers, text, URLs, filters, attachment metadata, canonical base64, and decoded bytes are
bounded before provider, model, or parser work. An attachment contains one display filename,
`application/pdf`, caller-provided SHA-256, and bytes. Filesystem paths and implicit local-file
access are rejected; the service decodes the payload and verifies the digest itself.

All three permission fields are required strict booleans:

- `quick_search`, `document_read`, and `deep_research` structurally require web permission;
- `deep_research` additionally requires external-model permission at preflight;
- `local_attachment` structurally denies web permission; and
- attachment-to-model permission cannot imply external-model permission or authorize any network
  operation by itself.

Selecting a mode never grants a permission. Idempotency is scoped to the authenticated principal
and workspace, and the same key cannot be reused for a different canonical request hash.

## Capability and keyless behavior

`GET /research/v1/capabilities` reports configured and operational state separately for reliable
search, attested public-HTTPS document acquisition, HTML extraction, contained PDF parsing, OCR,
local attachments, external-model roles, durable replay, cancellation, and interrupted-only resume.
It also returns the prompt-suite hashes and server budget ceilings. Keys are never returned.

Construction and capability discovery perform no provider, DNS, model, acquisition, or parse call.
When `ZAI_API_KEY` is absent, the factory constructs no `Router`, `ZAIModel`, Z.AI research
provider, or reliable-search engine. Search and external-model roles then report unconfigured and
`quick_search` and `deep_research` finish `unavailable` after durable preflight, with zero provider
calls. A key is not required for direct `document_read` or `local_attachment`; those modes can run
only when the exact parser dependency and specialized containment probe pass. The local document
service is composed without reading a document.

The provider-free capability probe recorded on the current Darwin development host on 2026-07-18
reports:

- Darwin sandbox network denial, filesystem-write denial, and resource limits are available;
- `strong_untrusted_document=false`, so contained PDF parsing, remote PDF read, and local attachment
  parsing are not operational on this host;
- OCR and HTML text extraction are unavailable; and
- with `ZAI_API_KEY` intentionally absent, reliable search, planner, verifier, and synthesizer are
  unconfigured.

The specialized document capability is not inferred from generic CAD containment. The
`LATTICE_DEV_UNCONTAINED=1` CAD development escape hatch does not enable untrusted-document
parsing. No live provider result is claimed by that probe.

## Budgets and absolute deadlines

Clients may lower but never raise protocol-v1 ceilings. The current core defaults are the ceilings
except for one follow-up:

| Budget | Default | Hard ceiling |
|---|---:|---:|
| Workers / concurrent workers | 5 / 3 | 5 / 3 |
| Tasks / dependency depth | 20 / 2 | 20 / 2 |
| Follow-up requests | 1 | 2 in the request schema; one round is executed by v1 |
| Search queries / attempts per query / total attempts | 12 / 3 / 12 | 12 / 3 / 12 |
| Search results retained | 50 | 50 |
| Document reads / PDFs | 12 / 6 | 12 / 6 |
| Exact bytes across document work | 64 MiB | 64 MiB |
| PDF pages | 300 | 300 |
| Extracted characters | 1,000,000 | 1,000,000 |
| Model tokens | 50,000 | 50,000 |
| Messages / evidence records | 512 / 512 | 512 / 512 |
| Wall time per execution epoch | 300 seconds | 300 seconds |

Individual worker reservations are smaller than these run ceilings. Before a worker invocation the
coordinator durably appends the task, a worst-case reservation, and invocation intent. A definitely
uninvoked operation may be released; an invoked operation with an ambiguous timeout or crash is
indeterminate and remains consumed. Search attempts and retries are counted separately. External
provider/model work also passes through model-router governance; run budgets supplement that
ledger.

Once an execution epoch begins, the coordinator computes one absolute monotonic deadline from the
run's `wall_seconds` budget and passes that same deadline through every worker, reliable-search
attempt, PDF acquisition, parser process, and model call. Per-operation timeouts can only shorten
it. Cancellation checks and retry backoff also honor it. Queue time before worker dispatch and
downtime before an interrupted run is resumed are not charged to the next execution epoch.
The default synchronous Z.AI HTTP transport owns each model request in a short-lived spawned
process, so cancellation or deadline expiry terminates and joins the local socket owner instead of
leaking an unkillable thread. That proves local quiescence only: a provider may already have
accepted an interrupted request and may still bill it. The router therefore records the failure
and consumes the full reservation when actual usage is indeterminate.

## Reliable search and intentional PDF discovery

Reliable-search v1 preserves the normalized exact question and emits only inspected variants:
explicit phrases or synonyms supplied by the caller, a hard-domain variant, or `filetype:pdf` and
official-domain PDF variants when PDF intent is selected. Every query has a stable ID and disclosed
purpose. Retry count, deterministic jitter, provider-call count, candidate count, failures, and
partial reasons are bounded and recorded.

Hard domain and recency filters are enforced locally even if the provider ignores them. A result
outside a requested domain, or without a usable in-window timestamp under a hard recency filter,
is rejected. Ranking is deterministic and exposes reason codes for provider rank, exact/title term
fit, requested or institutional domain, primary-source intent, freshness, PDF fit, multiple-query
discovery, and domain diversity. Authority is a ranking prior, not evidence verification.

The provider candidate URL remains fetch authority. Provider canonical and landing URLs are
unverified discovery metadata until acquisition proves a relationship. A separate dedupe key
removes only allowlisted tracking parameters and is never cited. Search `metadata_sha256` and
`snippet_sha256` bind discovery metadata, not remote content bytes. Exact URL aliases may be merged;
title similarity alone does not prove byte identity.

PDF discovery records independent signals from URL suffix, provider MIME metadata, title, and query
purpose. Acquisition adds content disposition, declared response MIME, and PDF magic. No single
discovery signal is sufficient. HTML landing pages and PDF bytes remain distinct records.

## Attested PDF acquisition and contained parsing

Remote acquisition accepts only uncredentialed public HTTPS on port 443. For every hop it:

1. canonicalizes the destination and rejects credentials, private/local/metadata addresses, unsafe
   hosts, fragments, and ambiguous syntax;
2. resolves a bounded public address set under the absolute deadline;
3. connects directly to one validated address while preserving TLS hostname verification;
4. verifies the connected peer is in the validated set and records a hash of that set;
5. re-resolves after response headers and again after the body to detect rebinding; and
6. validates each manual redirect before following it, with loop and count bounds.

Requests send no cookies or credentials, disable compression for exact-byte identity, do not use a
provider reader or ambient proxy, and do not follow document links. Content length and streaming
bytes are both bounded. Bytes are written mode `0600` to a private temporary directory while
SHA-256 is computed, and are removed when the document service closes the handle.

MIME admission records declared MIME, URL suffix, disposition filename/suffix, and PDF magic
separately. HTML bytes fail as a landing page, missing magic fails as not-PDF, contradictory MIME
fails closed, and PDF magic with missing/generic binary MIME is admitted with a warning.

The supported parser is exactly `pypdf==6.14.2`. It runs only through the
`untrusted_document` child-process boundary. That boundary denies network, denies writes, grants
read access only to the staged input and narrow interpreter/package runtime, uses one process, and
applies CPU, address-space, output, open-file, process-count, and wall-time limits. The parser does
not render or execute JavaScript, actions, forms, annotations, links, or embedded files. Parser
availability is feature-detected and fails closed when specialized containment is unavailable.

There is no HTML reader in this deep-research lane and no OCR backend. Empty/image-only pages carry
`no_text` and `ocr_unavailable` limitations; the service never invents OCR text. A PDF with some
extractable pages may be partial, while a document with no usable text is unavailable or failed
according to the requested OCR mode.

Typed outcomes cover unsafe URL, DNS rebinding, redirect errors, HTTP/read/deadline failure, byte
limit, unsupported encoding, MIME mismatch, landing page/not-PDF, truncation, cancellation,
password protection, malformed/object/page/output/resource limits, parser unavailable/timeout/
failure, no text, and OCR unavailable.

## Document and citation identity

The document service's acquisition provenance binds remote requested/final URL or run-owned
attachment identity, exact source-byte SHA-256 and byte count, retrieval time, redirect hops, peer
addresses/resolved-set hashes, and independent MIME evidence. Parsing validates citations against
that provenance before projecting the result into collaboration records.

The durable coordinator `DocumentRecord` retains remote requested/final URL plus discovery identity
or attachment identity, exact source-byte SHA-256, retrieval time, detected media type,
parser name/version/policy, normalization/chunk policy versions, 1-based physical pages, normalized
page text/hashes, text source/OCR state, and bounded page-local chunks. Protocol v1 does not carry
the acquisition byte count, redirect-hop attestations, resolved-set hashes, or full MIME evidence
into that coordinator record or its public metadata endpoint; those fields are enforced during
acquisition but are not available for later API inspection.

An admitted PDF citation resolves to the exact document SHA-256, extraction SHA-256, parser policy,
physical page number, page-text hash, chunk ID/hash, normalized offsets, bounded excerpt, and
excerpt hash. The coordinator rebuilds and validates citation metadata against admitted canonical
page text. Printed page labels are not used as physical-page authority. Search snippets cannot be
promoted into exact-byte document citations.

## Bounded collaboration and evidence admission

Deep mode runs a fixed, non-recursive plan:

1. The strategist proposes at most four bounded, distinct query objectives.
2. The scout runs the reliable-search policy and hands exact discovery records forward.
3. The document analyst attempts bounded PDF targets and proposes citation-bound claims.
4. The verifier reviews claims, records challenges/conflicts/gaps, and may request one follow-up.
5. If requested and budgeted, one scout -> analyst -> verifier follow-up round consumes the latest
   request. There is no second round and workers cannot create workers.
6. The synthesizer selects admitted IDs; the coordinator validates and renders the final report.

The coordinator owns task, operation, worker, message, sequence, and epoch identity. Workers return
strict role-specific drafts through `lattice.deep-research-team/v1`; they cannot stamp trusted
identity or directly publish a report. Messages contain concise results and decisions, never
private chain-of-thought.

The ledger keeps discovery sources, exact documents, evidence excerpts, claims, reviews, conflicts,
gaps, and report drafts distinct. Search snippets are weak discovery evidence. Duplicate URLs or
bytes do not count as independent corroboration. A model verdict can propose support/challenge but
cannot bypass deterministic schema, citation, and ledger admission. The final renderer rejects
unknown IDs, unsupported claims, claims without resolvable citations, and unreported selected
conflicts.

## Versioned prompt suite

The shipped suite is `lattice.deep-research@1.0.0`. Its manifest records an aggregate content
SHA-256 plus individual hashes for `lead`, `strategist`, `source_scout`, `document_analyst`,
`verifier`, and `synthesizer`. The loader recomputes all hashes and fails closed on a missing,
oversized, renamed, or changed prompt.

| Prompt material | SHA-256 |
|---|---|
| Aggregate suite | `53d7726a6e8832bc4d6ba2f4b8002cb771b8dfe92dbdc67d2e9d60e6176cff9b` |
| `lead` | `6abaaef08f626031e48553252b61d5ec087cf465bf1392add2bb3402687399b6` |
| `strategist` | `1bb327dcc0d206b4461b2dc7dbf03188343894e16b5fd5d14d8de89c83c7bc92` |
| `source_scout` | `6efcb4104b86defabed70bf99bfe2c64e4a6494c0fb04b2cc331fed06be62ee2` |
| `document_analyst` | `22a49dbe08221f446a1b62a0fe2977dc554c19df915d96a9e5ab2729b9fd3bae` |
| `verifier` | `457ffd41132f392773928e590cf87c271225be8f7e0c418ea90cc7245e270307` |
| `synthesizer` | `1998a75b4cdf37a62b6f34dbe20da1e0ad63ca263fabf0dfc17e868db78a11b8` |

Every run captures the suite ID, semantic version, aggregate hash, and role hashes before work.
Every task carries the same reference. Resume requires exact equality with the currently loaded
suite, preventing a persisted run from silently changing prompt policy across epochs. Prompts
delimit retrieved text as untrusted JSON data and require strict role output, citation, injection,
conflict, negative-evidence, budget, and no-private-reasoning behavior. Host permissions, budgets,
and evidence admission remain authoritative over prompt text.

## Durability, storage saturation, cancellation, and resume

A run is durably created before provider or model spend. Public states are `created`, `planning`,
`researching`, `verifying`, `synthesizing`, `canceling`, `interrupted`, `completed`, `partial`,
`unavailable`, `failed`, and `canceled`. Terminal projections are immutable and have one terminal
event.

The local journal is one append-only, sequence-checked, hash-chained JSONL file per run with
process/thread locks and epoch/cursor compare-and-swap. Only an incomplete final line may be
repaired; any other corruption fails closed. Public event replay is a separate allowlisted
projection that omits evidence excerpts, attachment text/bytes, prompts, provider bodies, parser
stderr, credentials, and local paths.

Journal defaults are hard capacity limits:

- 256 run files;
- 16 MiB per run file; and
- 4 GiB aggregate JSONL bytes.

The journal performs **no automatic deletion, age retention, compaction, or eviction**. It fails
closed when run-count, per-run, or aggregate capacity is reached. New-run saturation is returned as
the safe `capacity_exhausted` API error; a run that cannot safely append also fails rather than
silently discarding durable state.

Operators must treat `LATTICE_RESEARCH_RUNTIME_DIR` as lifecycle-managed durable state. Monitor run
count and bytes before saturation. To reclaim capacity, stop the API and prove research workers are
quiescent, then archive the complete runtime root if audit/replay continuity is required and start
with a new empty absolute root. Protocol v1 has no online deletion endpoint; never delete or rotate
individual journal files while the service is running. Rotating the root intentionally removes old
idempotency and replay visibility from the active service, so the archive decision belongs to the
operator.

Local attachment bytes are kept only in a bounded, memory-only, run-scoped vault. Registration
re-verifies size and SHA-256, derives an opaque ownership token, and releases the run's bytes after
execution, cancellation, dispatch failure, or safe shutdown. Temporary staged PDF files are private
and deleted after extraction. Raw attachment bytes are never journaled. Extracted page/chunk text
and bounded evidence excerpts **are** private durable ledger data so recovery can reconstruct the
run; operators must therefore protect and archive the runtime root as sensitive workspace data.
Public events and the document/citation metadata endpoints expose hashes and locators rather than
that extracted text. The journal does not retain local paths, credentials, cookies, provider bodies,
prompt contents, or chain-of-thought.

Cancellation moves an active run to `canceling`, sets the run token, and waits a bounded interval
for run-owned work. A result is published as `canceled` only after work is quiescent. If quiescence
cannot be proven, outstanding operations become consumed/indeterminate and the run ends safely as
`failed` with `cancellation_failed`, never false-canceled. Epoch and terminal fences reject late
results.

Backend shutdown closes the dispatch gate before canceling queued Futures, durably terminalizes
unstarted runs, signals every active run through bounded reserved control lanes, and prevents any
queued provider work from starting after shutdown begins. A shutdown that cannot prove active work
quiescent fails explicitly; it never publishes a false successful stop.

Startup recovery marks persisted nonterminal work `interrupted` (or safely fails an unresolved
cancellation). Only `interrupted` runs may resume. Resume checks principal ownership and the exact
prompt-suite reference, increments the durable epoch, reuses already completed stages, and does not
blindly retry indeterminate invoked operations. Canceled, failed, completed, unavailable, and
budget-partial runs are not resumable.

## API surface

The additive router exposes:

- `GET /research/v1/capabilities`
- `POST /research/v1/runs`
- `GET /research/v1/runs/{run_id}`
- `GET /research/v1/runs/{run_id}/events`
- `POST /research/v1/runs/{run_id}/cancel`
- `POST /research/v1/runs/{run_id}/resume`
- `GET /research/v1/runs/{run_id}/report`
- `GET /research/v1/runs/{run_id}/citations`
- `GET /research/v1/runs/{run_id}/documents`

Start returns `202 Accepted`, a request hash, and a `Location`; it does not claim completion. Report
retrieval is terminal-only. Completed/partial runs can contain admitted claims; canceled, failed,
or unavailable runs can contain a coordinator-generated report preserving whatever work was
admitted before the stop condition (often only gaps and limitations). Responses and event pages are
size/count/depth bounded and use `no-store`. Errors use stable codes and safe messages and never
return keys, provider bodies, prompts, attachment content, local paths, or parser stderr.

## Acceptance evidence and remaining limitations

Deterministic tests use injected providers, resolvers, clocks, sleepers, model gateways, parsers,
workers, and hostile PDF fixtures. They cover exact query disclosure, local hard filters, ranking,
deduplication, retry/partial behavior, PDF intent signals, attested acquisition, exact-byte and page
hashes, page citations, local attachment isolation, strict cross-role handoff, the single follow-up
round, conflict disclosure, unsupported-claim rejection, prompt hashes, replay, recovery,
cancellation, storage saturation, and keyless zero-call construction.

Those fixtures establish exact assertions for their fixed corpus; they are not live precision,
recall, latency, availability, or provider-cost measurements. No LLM-only judge is an acceptance
oracle. Current limitations are therefore explicit:

- no live provider/model quality or availability evidence is recorded;
- HTML text extraction is not wired into this deep-research lane;
- no OCR backend exists;
- current-host specialized PDF containment is unavailable, so document modes are unavailable there;
- image-only PDFs cannot produce text evidence; and
- full redirect/MIME acquisition attestations are not retained in the durable coordinator record;
- raw attachment bytes are ephemeral, but extracted pages, chunks, and admitted excerpts remain
  sensitive principal-scoped journal state for replay and recovery; and
- durable storage requires operator-managed offline rotation before hard saturation.

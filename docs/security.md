# Security posture

Lattice treats uploaded documents, model text, generated code, research
content, and downloaded artifacts as untrusted at their respective boundaries.
The product-status source records capability and evidence state; it does not
override runtime security probes.

## Secrets and model calls

Secrets come from the process environment only. Never commit them, copy them
into prompts, persist them in status/evidence records, or log them.

- `ZAI_API_KEY` is the active credential for live orchestration, vision, and search.
- `CEREBRAS_API_KEY` is the separate credential for full-plan CAD code authoring;
  whole-part generation requires both keys and has no provider fallback.
- Deterministic generation and all Goal 4 gates require no provider key.
- `LATTICE_STRONG_MODEL` selects the strong model identifier.
- `LATTICE_MAX_RUN_COST_USD` is the model budget cap.
- `LATTICE_MODEL_GOVERNANCE_DIR`, `LATTICE_MODEL_LEDGER_PATH`, and
  `LATTICE_MODEL_AUDIT_PATH` select durable governance files.

The model router performs prompt-secret checks, reserves budget durably, and
stores content hashes/metadata rather than secret values.
Deep-research model calls use the versioned bounded Router/Z.AI path. Each
blocking stdlib HTTP request is owned by a short-lived spawned process that can
be terminated and joined when the run is canceled or its absolute deadline
expires. This proves local socket-owner quiescence, not provider-side recall: a
request already accepted remotely may still complete or be billed. Indeterminate
failures consume the full reservation instead of reporting invented token or
cost usage.

## API exposure and authentication

The API defaults to literal loopback. A literal loopback bind may be token-free;
a non-loopback `LATTICE_API_BIND_HOST` fails closed unless
`LATTICE_API_BEARER_TOKEN` is a strong token. `LATTICE_API_BIND_PORT`
(or legacy `LATTICE_API_PORT`) selects the port.
`LATTICE_API_CORS_ORIGINS` is an explicit allowlist; request `Host`,
forwarding headers, and peer claims never relax the configured exposure policy.

Run-state responses are no-store. Hash-addressed immutable bytes may use a
private immutable cache policy and an ETag bound to their SHA-256 digest.

## Generated-code containment

Generated CAD code must not execute in the API/orchestrator process. It is sent
through `cad-runner`, strict source policy, an OS subprocess boundary, resource
limits, and the active containment backend.

The default CAD runner timeout is the code constant `DEFAULT_TIMEOUT_S = 120`;
there is no `CAD_RUNNER_TIMEOUT_SECONDS` environment setting. Strong-untrusted
execution must fail closed when `cad_runner.containment.detect_capabilities`
cannot prove the active host posture.

`LATTICE_DEV_UNCONTAINED=1` is allowed only for deliberate single-user local
development. It does not change the capability probe, still applies the strict
source policy and available network/filesystem controls, prints a warning, and
must never be used on shared, CI, or production hosts.

## `POST /autofill`

`/autofill` validates upload count, filename, suffix, MIME, base64, decoded
size, aggregate size, hash, and provenance before either deterministic or live
parameter extraction. Supported document input is narrowly limited to PDF,
plain text, Markdown, JSON, and CSV.

PDF extraction runs through the containment boundary with
`AUTOFILL_PDF_TIMEOUT_SECONDS = 15` and
`AUTOFILL_PDF_CPU_SECONDS = 5`, a sanitized environment, bounded output,
address space, files, and process count. Parser timeout, failure, truncation,
malformed content, prompt-like document content, secret-like text, excessive
model output, and unsupported output keys fail closed. The Raspberry Pi demo
mapping remains deterministic but still passes the same intake and prompt-secret
checks.

`LATTICE_DEMO` enables deterministic demo-only behavior in explicitly marked
paths. It is not a production capability or evidence override.

## Assistant and research transport

Assistant turns are bounded, idempotent, durably replayable, and
capability-gated. Their SSE endpoint replays stored events with a turn-bound
cursor. Attachment uploads are content-addressed and require the injected upload
validator. With `ZAI_API_KEY`, the default composition lazily installs the
governed Goal 2 coordinator and Goal 8 web-search adapter without making a call
at import. Keyless assistant/search remains unavailable. URL reading remains
unavailable until the provider can attest the actual connected peer for every
hop; retrieved search text remains explicitly untrusted and cited.

The additive `/research/v1` service has a separate PDF-only document lane. A
remote document must be public HTTPS; every redirect is validated manually,
DNS is checked around the connection, the connected TLS peer must match the
validated public address set, and byte, MIME, magic, redirect, connect, read,
and total limits are enforced while hashing exact bytes. Credentials, cookies,
ambient proxy configuration, compression, authentication challenges, embedded
URLs, PDF actions, scripts, forms, annotations, and embedded files are never
followed or executed. The older assistant HTML reader remains unavailable and
is not bypassed by this PDF lane.

PDF parsing requires `ContainmentCapabilities.strong_untrusted_document`, a
separate live-probed profile that exposes only the staged input and exact parser
runtime as read-only, denies network and process creation, and permits writes
only in a private stage. It never inherits the recipe profile's repository-wide
read grant. `LATTICE_DEV_UNCONTAINED=1` cannot enable this document profile.
Parser CPU, address-space, file, output, page, character, process, and absolute
wall-clock limits fail closed. The exact supported parser is `pypdf==6.14.2`;
OCR is not bundled, and image-only pages report that limitation without
inventing text.

Research runs are principal-scoped, hash-chained, epoch-fenced, and admitted to
bounded work/control pools before provider or parser work. Worker identifiers,
message identifiers, evidence, citations, and reports are coordinator-stamped
and schema-validated. Retrieved text—including fake system messages, tool
requests, and citation instructions—is delimited untrusted data. Local
attachment bytes live only in a bounded run-scoped memory vault, are never
persisted in the journal, and are released after the run. By default they are
not transmitted to a model; both external-model and attachment-transmission
permissions are required. Extracted page/chunk text and admitted evidence
excerpts are different: they are sensitive, principal-scoped durable journal
state needed for replay and recovery. Public API projections redact private
text, and the journal has hard per-run and aggregate ceilings but no automatic
retention deletion; operators must rotate its root offline before saturation.

No live provider output is admitted as evidence for this snapshot. Two local
test invocations accidentally inherited an ambient Z.AI credential and
completed before the provider-free environment guard was applied. Their output
was discarded. One audit was reviewed before pruning and recorded 162 input and
63 output tokens with a USD 0.001431 local cost estimate; the other call's usage
and cost are unknown. Pytest's automatic temporary retention subsequently
pruned both original audit artifacts despite a preservation instruction.
A diagnostic environment filter also emitted the credential value into an
internal Codex tool-result transcript at approximately 2026-07-18 05:07:23 CDT.
It was not written to the repository or shell history, and repository hygiene
found zero credential findings, but the exposed Z.AI key requires rotation.
Remaining acceptance commands explicitly unset every supported model-provider
variable.

## Recipes

Recipe functionality is default-off: `RecipeFeatureConfig.enabled` is `False`.
The CLI requires both a
recipe store and the explicit `--enable-recipes` flag. Retrieval metadata does
not authorize recipe-source execution.

## Signup

The signup page has no hardcoded production endpoint. It defaults to
unconfigured, accepts only a same-origin handler, bounds request/response data,
and reports success only after a readable `accepted` or `duplicate` response
with a request ID. The handler must confirm `{ durable: true }` from its storage
adapter. A storage failure is a user-visible failure, and email addresses are
never logged.

## Physical and downstream evidence

Digital artifacts never self-approve physical use. The import schema in
[docs/evidence/schemas/downstream-evidence.v1.schema.json](evidence/schemas/downstream-evidence.v1.schema.json)
requires an independent evaluator plus exact generation, input, procedure,
result, and artifact hashes. All six downstream evidence classes are currently
missing.

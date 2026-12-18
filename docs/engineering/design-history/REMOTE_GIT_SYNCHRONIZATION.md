# Provider-neutral remote design-history synchronization

Status: **implemented experimental remote-history vertical slice**. Controlled
`file` transport is proven provider-free end to end; HTTPS and SSH remain
capability-gated on explicit noninteractive authentication policy.

This document extends
[`GIT_NATIVE_DESIGN_HISTORY.md`](GIT_NATIVE_DESIGN_HISTORY.md). It describes
remote product history, not the Git repository containing the Lattice source.
The existing run index, immutable `StateStore` generations, and controller
checkpoints remain execution and recovery authority.

## Trust and threat model

A configured remote is an untrusted transport peer that may be unavailable,
malformed, corrupt, malicious, stale, or controlled by somebody other than the
recorded commit actor. Git object identity proves that received object bytes
match their object IDs. It does **not** prove who authored, reviewed, served, or
hosted those bytes. Lattice therefore uses `remote` and `recorded actor`, never
`trusted collaborator`, unless a separate signature and trust system is added.

The remote may attempt to:

- inject refs outside `refs/heads/design/**`, symbolic refs, revision syntax,
  replace refs, grafts, shallow history, alternates, unexpected configuration,
  custom upload/receive-pack commands, hooks, or a mismatched object format;
- provide canonical-looking commits for another project, malformed trees or
  manifests, oversized objects/graphs/output, or corrupt and interrupted packs;
- race fetch, push, or pull; rewind a published branch; defeat a stale lease;
  or return success before the advertised remote tip is durable;
- trigger a credential helper, terminal prompt, pager, editor, URL rewrite,
  shell command, insecure protocol, disabled TLS validation, or disabled SSH
  host verification; or
- place credentials or hostile diagnostics in persisted state, API responses,
  logs, fixtures, or native project documents.

Lattice's controls are:

1. parse remote names, branch names, object IDs, URLs, and refspecs as closed
   values; never accept a raw Git argument or revision expression;
2. invoke one resolved Git executable without a shell, with system/global
   configuration, helpers, prompts, pagers, editors, replace refs, lazy fetch,
   optional locks, URL rewrites, and hooks disabled;
3. allow only `file`, `https`, and explicitly capable `ssh` transports; reject
   `git`, SCP-like, `ext::`, bundle, descriptor, helper, and local-command
   ambiguity;
4. receive untrusted objects only into a newly initialized, same-format staging
   repository, then apply the complete existing Lattice checkout and graph
   verifier before the local repository can see them;
5. transfer verified staging objects into the admitted local repository and
   update only a constructed remote-tracking namespace with atomic/CAS ref
   operations;
6. verify the complete bounded ancestry and transfer size before publication,
   require an exact expected remote tip, reject non-fast-forward publication,
   and read the remote tip back before reporting success;
7. fetch before pull, fast-forward a local branch only when the verified remote
   tip is its descendant and the expected local tip still matches, and mutate
   nothing on divergence; and
8. bound wall time, cancellation latency, stdin/stdout/stderr, staged object
   growth, aggregate admitted object storage, refs, commits, JSON, operation
   records, and concurrent work.

Client-side hook suppression does not disable server-side policy. Git's file
transport starts local upload/receive-pack machinery and can execute server
hooks; an argv-only Python parent does not change that. Lattice therefore
admits `file` synchronization only for a controlled Lattice history repository
whose closed config and hook directory are revalidated before transport. A
custom/executable hook or upload/receive-pack override makes the capability
unavailable. This is a deterministic development/proof seam, not a sandbox for
an arbitrary same-user path. A future hosted service remains responsible for
its own server-side policy.

## Remote configuration

Each project history root has an optional, additive `REMOTES.json` sidecar:

```text
<history-root>/<project-id>/
├── FORMAT.json
├── REMOTES.json
├── REMOTE_OPERATIONS.json
└── repository.git/
```

`REMOTES.json` uses schema `lattice.design-history-remotes/v1`, is bounded,
canonical JSON, mode `0600`, singly linked, non-symbolic, fsynced, and replaced
atomically under a per-project mutation lock. It binds the project ID and Git
object format and contains at most 16 remotes. Each remote contains only:

- a canonical lowercase name;
- a normalized credential-free URL and transport;
- an explicit nonsecret authentication mode/capability;
- a monotonically increasing configuration revision; and
- bounded last-attempt and last-success metadata with operation ID, time,
  result class, and branch count. Exact verified tips remain authoritative in
  the admitted remote-tracking refs and operation result rather than being
  duplicated into configuration metadata.

Replacing a remote URL increments the revision and clears the previous URL's
attempt/success metadata, so status cannot accidentally present one endpoint's
result as evidence about another endpoint.

Userinfo, passwords, query strings, fragments, percent/control ambiguity, URL
rewrite configuration, custom commands, and credential material are rejected.
API projections return a redacted display URL; they never return an askpass
path, agent socket, authorization header, query value, or raw Git diagnostic.

`file:///absolute/path/to/repository.git` is the deterministic development and
provider-free proof transport. The path is an explicit local user choice, is
never interpreted relative to the API process, and is passed through Git's
pack protocol rather than local clone/hardlink optimization. HTTPS retains Git
and the platform TLS verifier. SSH is accepted as configuration but is
operation-capable only when the host runtime supplies both a trusted
known-hosts policy and an explicit noninteractive agent/credential seam; the
default build neither reads macOS Keychain nor inherits arbitrary user SSH or
Git credential configuration.

The official Git contracts behind prompt precedence, protocol allowlists,
hooks, refs/refspecs, fetch, push, leases, atomic push, and object formats are:

- <https://git-scm.com/docs/gitcredentials>
- <https://git-scm.com/docs/git-config>
- <https://git-scm.com/docs/git-fetch>
- <https://git-scm.com/docs/git-push>
- <https://git-scm.com/docs/git-ls-remote>
- <https://git-scm.com/docs/git-update-ref>
- <https://git-scm.com/docs/git-fsck>
- <https://git-scm.com/docs/protocol-v2>
- <https://git-scm.com/docs/hash-function-transition>
- <https://git-scm.com/docs/githooks>

## Ref and object contract

Remote product refs are exactly `refs/heads/design/<branch>`. A fetch stages
only those refs. A push publishes exactly one fully constructed source and
destination refspec and never accepts a caller-supplied refspec.

Verified remote tips are projected locally under:

```text
refs/remotes/lattice/<remote>/design/<branch>
```

There is no symbolic `HEAD` in this namespace. Prune can remove only a stale
ref below the selected remote's exact prefix, with its previously observed OID
as a CAS condition. It never deletes or rewrites `refs/heads/design/**`.

The staging repository is initialized with the local repository's immutable
object format. SHA-256 and SHA-1 histories are not translated. A transport
that cannot serve the selected format reports `object_format_mismatch` or
`capability_unavailable`; it is never presented as compatible.

Before promotion, every reachable staged commit must satisfy all current
Lattice invariants: bounded graph and refs; commit and tree modes; exact root
and entity tree shape; canonical manifest/entity JSON; project, format,
parentage, and digest bindings; stable entity identities; and exact artifact
and input pointers. Staging config, unexpected refs, alternates, replace refs,
grafts, shallow boundaries, symbolic refs, links, and hardlinks are rejected.
Derived STEP/STL, measurements, evidence, packages, approvals, and external
input bytes are not fetched. Only authored snapshots and immutable hash
pointers become locally available.

The private `0700` staging root is crash-reaped before each new transfer. Only
validated operation/reap directory names are eligible, and each scan, size
walk, rename, and removal remains subject to the same deadline and cancellation
checks. Promotion also refuses to take the admitted object store beyond 8 GiB;
the per-transfer limit is therefore not an aggregate-storage bypass.

## Operation contract

Remote work is explicit. Opening a project, launching the app, selecting a
version, or navigating history issues no fetch, push, pull, or generation.

Every long-running action creates a bounded durable operation resource with a
globally unique ID, a bounded caller idempotency key, project/run identity,
remote, action, selected branches,
the exact remote-configuration revision, expected local/remote tips,
creation/update times, `queued|running|succeeded|failed|cancelled` state, and a
structured result or error. A queued operation cannot be redirected by
reconfiguring the same remote name or publish a local tip that moved after
admission. Operations from an interrupted API process are recovered as
`interrupted`, never success. Completed records are bounded and pruned
oldest-first without touching product history.
Within that retained operation horizon, an exact idempotency-key replay returns
the same durable operation and schedules no second transport action. Reusing a
key with another run, action, remote, branch, revision, or tip contract fails as
`idempotency_conflict`. The key is internal correlation metadata and is omitted
from public operation resources.

Only one mutating remote operation for a project/remote pair runs at a time.
Configuration mutation and fetch/push/pull take the same per-project remote
lock. Local branch publication still uses the existing Git CAS, so a process
race cannot turn serialization failure into a lost ref update.
The process admits at most 64 queued/running remote operations. API shutdown
stops admission, requests cancellation, drains every submitted operation to a
truthful terminal record, and retains the process lock if quiescence cannot be
proven.

### Configure and inspect

- List configured remotes with redacted URL, transport, auth capability,
  object-format capability, configuration revision, and last sync state.
- Add or replace one validated remote with an expected configuration revision.
- Removal is serialized against running transport work. It deletes the
  configuration and may CAS-delete only its own remote-tracking refs; local
  branches and objects remain. Any already queued operation retains the old
  revision and fails closed when it later starts.
- Inspect local/tracking tips and return `unpublished`, `remote_only`,
  `up_to_date`, `ahead`, `behind`, `diverged`, or `absent` with exact
  ahead/behind counts whenever both tips exist.
- Enumerate the bounded union of local and admitted tracking branches without
  contacting the remote.

### Fetch

1. Resolve the configured remote and capability without exposing credentials.
2. Create a clean same-format staging repository.
3. Fetch one validated branch or all bounded design branches with no tags,
   submodules, `FETCH_HEAD`, auto-maintenance, prompts, or implicit refmap.
4. Verify the complete staged repository and selected graph.
5. Transfer only verified objects to the admitted local repository.
6. Verify the exact post-fetch union of existing local and tracking refs,
   including the combined reachable graph, before exposing any staged object.
7. Atomically/CAS publish exact remote-tracking refs. With `prune=true`, CAS
   delete only selected stale tracking refs. A full replacement may perform at
   most twice the 1,024-ref repository ceiling in update-plus-prune changes,
   while the resulting repository must remain within the 1,024-ref ceiling.
8. Persist success only after read-back of every promoted tracking ref.

Failure or cancellation before step 7 changes no admitted ref. Failure after
step 7 is reconciled by read-back; retry is idempotent. Unreachable verified
objects may remain after a losing CAS, but cannot become visible product
history and remain subject to later bounded maintenance.

### Initial publication and push

Initial publication requires the destination branch to be absent and an empty
expected remote tip. Ordinary push requires the exact expected remote OID.
Before either action, Lattice verifies the full bounded local ancestry and
preflights a complete reachable pack against the outbound byte budget,
fetches/verifies the current remote state, proves the expected remote tip, and
proves a fast-forward from that tip to the local tip.

For the controlled file proof transport, the source and destination mutation
locks are both held while Lattice revalidates the destination, constructs a
fresh same-format projection containing every destination design ref plus the
proposed update, and runs the complete repository verifier there. This catches
destination-wide ref or graph overflow before the real receive-pack runs. The
destination lock is cooperative: another same-user writer that deliberately
ignores Lattice's lock remains outside this development seam's trust contract.

The push names one exact source/destination ref, uses atomic protocol support
where available and an exact lease to close the final race, never exposes an
ordinary force-push operation, and reads the remote ref back. A remote that
moves returns `remote_moved`/`stale_lease` with no false success. A single-ref
transport without multi-ref atomic capability may use its exact leased ref
update while reporting `atomic_transport: false`; it may not silently broaden
the push.

### Safe pull / synchronization

Pull is not ambient `git pull` and never invokes Git's content merge:

1. perform the full staging fetch and promotion above;
2. calculate exact local/tracking ancestry and ahead/behind state;
3. return without mutation for `up_to_date` or `ahead`;
4. for `behind`, CAS fast-forward the local branch only if the verified remote
   tip is a descendant and the caller's expected local tip still matches; and
5. for `diverged`, change no local branch or authored state and expose semantic
   compare/merge-preview identities with `requires_regeneration: true`.

Creating a missing local branch from a verified remote-tracking tip is a
separate explicit operation. Merge publication remains unavailable; a clean
preview is not executable geometry or measured validation.

## Error taxonomy

Public failures use a closed code and bounded safe message:

- `invalid_configuration`
- `capability_unavailable`
- `authentication_required`
- `remote_unreachable`
- `remote_ref_missing`
- `timeout`
- `cancelled`
- `object_format_mismatch`
- `project_mismatch`
- `hostile_or_corrupt_remote`
- `oversized_transfer`
- `remote_moved`
- `stale_lease`
- `non_fast_forward`
- `diverged`
- `verification_failed`
- `local_storage_failure`
- `operation_conflict`
- `idempotency_conflict`
- `interrupted`

Raw stderr, URLs with secrets, helper output, server banners, and local paths
never cross the API boundary. Local-only generation, history, compare, restore,
and application launch remain usable for every remote failure class.

## HTTP boundary

The API keeps current local authorization, CORS, request-body, and no-store
behavior. Mutations use bounded closed POST bodies because the current runtime
intentionally allows only `GET`, `POST`, and `OPTIONS` across its CORS boundary.
The remote surface consists of:

- list/configure/remove remotes;
- authoritative no-fetch branch/status listing and remote/local semantic
  compare/merge preview;
- start fetch, publish, push, and safe-pull operation resources;
- explicitly create a local branch from one verified tracking tip; and
- get/cancel an operation by exact ID.

Responses bind the URL run, project, repository object format, remote, branch,
operation, configuration revision, and tips. A start POST requires a bounded
idempotency key. The first acceptance returns a unique durable operation ID and
`Idempotent-Replay: false`; an exact retained replay returns that same operation
and `Idempotent-Replay: true`. Callers retain and poll the operation identity.
A genuinely new action uses a new key, remains serialized, and exact revision,
local-tip, and remote-tip leases prevent it from changing the intended target.
Cancellation means the local Git process group and staging work stopped; it
never claims that an already accepted remote server update was rolled back.
Push cancellation therefore performs remote read-back and may truthfully finish
as `succeeded` when the exact leased tip was already published.

## Native client and bridge boundary

The native application consumes the HTTP surface through `lattice-core`; Swift
never constructs a history URL or parses an unbounded server object. The Rust
client exposes closed enums for transport, authentication, capability, branch
state, remote action, durable-operation state, and public error codes. It also
uses typed selectors, operation requests, sync stamps, results, and exact
run/project/object-format identities. Response collections and bodies are
bounded before they cross the Rust boundary, and endpoint-specific selector,
branch, operation, request, result, and acceptance-header echoes must match the
request.

Bridge protocol v3 carries the typed client through workspace/request/run-
scoped `history_result`, `history_error`, and
`history_operation_observed` events. Work and durable-operation observation run
off-main. Closing a workspace cancels only local observation and drains its
callbacks; it never kills an external backend or implies that an accepted
server operation stopped. Stale completions cannot mutate a newer workspace,
run, selection generation, request target, or operation identity. Restore
acceptance remains correlated to the URL `context_run`, separately carries the
commit-derived `source_run` and `source_commit`, and starts ordinary observation
of the fresh regenerating run.

Swift reduces only the bridge's allowlisted wire shape into validated native
history values. The History surface keeps local branches and commit inspection,
branch-or-commit compare, merge preview, remotes, remote-tracking status, and
durable operations distinct. Publication requires explicit confirmation and an
expected tip/revision; divergence offers compare and preview rather than an
automatic merge. The UI labels remotes as unsigned transport peers, does not
persist entered URLs or credentials, and never treats a fetched commit as
executable geometry, measured evidence, or approval.

Protocol v3 does not add a second compare implementation for remote-tracking
refs. To inspect a fetched peer tip, the native surface creates a local preview
branch from the exact tracking tip under a lease and then uses the ordinary
read-only compare and merge-preview contract. The preview must leave the local,
tracking, and remote tips unchanged; merge publication remains out of scope.

The native gate includes a provider-free localhost/file-remote vertical. It
verifies that runtime creation and launch issue no POST or synchronization,
then performs explicit local history and durable remote actions, restores into
a fresh run, downloads the regenerated STL through the opaque transfer ABI,
and loads those real bytes through the linked native Metal viewport. Its
evidence transcript contains bounded identifiers and result classes only; raw
URLs, absolute paths, credentials, server diagnostics, and artifact bytes do
not enter JSON or project restoration state.

## Data migration and rollback

Existing local-only project repositories need no migration and have no remote
sidecar until a person configures one. Removing or rolling back the feature
stops new synchronization but leaves local design refs, verified tracking refs,
canonical commits, and run generations auditable. `REMOTES.json` and operation
records contain no credentials and can be archived independently. Runtime data
rollback remains verified restore into a fresh regenerating run; it is never a
remote ref rewind.

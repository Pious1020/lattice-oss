# Git-native design history

Status: **implemented experimental local/remote engine, API, and native workflow**.

Lattice records verified terminal design generations in a separate Git graph so
one project can have named, divergent lines of design work. This is product
history, not the source repository that contains the Lattice application. It is
also additive: the existing run index, immutable `StateStore` generations, and
controller checkpoints remain the authority for execution and crash recovery.

The slice provides canonical commits, content-bound artifact and input
pointers, named branches, compare-and-swap ref movement, semantic comparison,
three-way authored-state merge behavior, verified inspection, and restore by
fresh regeneration. The HTTP product surface publishes branch, log, compare,
merge-preview, commit-inspection, restore, and explicit remote synchronization
operations. The native Design Map currently presents validated branch and
commit identity, and the native History workspace exposes typed branch,
inspection, compare, merge-preview, restore, remote, and durable-operation
controls through the Rust client and bridge protocol v3.

## Authority and terminology

Three identities stay deliberately distinct:

- A **generation** is an immutable `StateStore` snapshot used by a run
  controller and its recovery protocol.
- A **design-history commit** is a verified Git commit containing one canonical
  design snapshot plus its bindings. It has zero parents at a graph root, one
  for an ordinary generation-bound commit, or two for a semantic merge.
- A **source-code commit** is an ordinary commit in the Lattice development
  repository and has no product-history authority.

A terminal run is reconciled against its pinned generation before Lattice tries
to record history. Failure to record history never rewrites a valid terminal run
as an execution failure. Instead, the durable run projection reports exactly
one of `recorded`, `conflict`, or `unavailable` with a bounded error code. A
finished legacy run is imported lazily only after the same generation checks.

## Per-project storage and object format

The API stores history outside individual run directories so run-retention code
cannot mistake a repository for an old run:

```text
<runs-index-parent>/design-history/<project-id>/
├── FORMAT.json
└── repository.git/
```

Each project gets one bare repository. `FORMAT.json` binds the directory to its
project ID, Git version, and object format. Initialization prefers SHA-256 via
`git init --object-format=sha256`; it falls back to SHA-1 only when Git returns a
recognized unsupported-format diagnostic. Other initialization failures remain
failures. The chosen format is immutable for that repository and is exposed to
clients as `sha256` with 64-character object IDs or `sha1` with 40-character
object IDs. SHA-256 repositories are not represented as SHA-1 interoperable.

Product branches live only under `refs/heads/design/`. User-facing names are
lowercase, bounded path components such as `main`, `mounting/right`, or
`iteration/a1b2c3`. Independent parentless roots use `run/<run-id>` when `main`
already belongs to another root. A project repository admits at most 1,024
refs and history verification walks at most 200 commits in this slice.

## Canonical commit contract

Every design commit has an exact two-entry tree:

```text
MANIFEST.json
entities/
  <stable-entity-id>.json
```

Entity files and the manifest are canonical UTF-8 JSON with sorted keys and a
terminal newline. IDs must be path-safe and unique. Before hashing or writing,
every supplied entity is parsed again through the current model rather than
trusted as a preconstructed Python object. Every snapshot contains exactly one
`Project`, and its stable ID must equal the repository's project ID. Bounds are
1,024 entities, 1 MiB per entity, 32 MiB aggregate entity JSON, and 8 MiB for
the manifest.

`MANIFEST.json` is a closed schema. It binds:

- project ID, object format, operation, parents, actor, engine version, and a
  timezone-bearing creation time (writers emit UTC);
- source generation, canonical state hash, source run metadata, and hash
  algorithm;
- exact entity paths, types, classifications, Git blob IDs, and raw SHA-256
  payload hashes;
- a full-snapshot digest and normalized authored-state/entity digests;
- immutable artifact and input pointers, including content SHA-256 values;
- unsealed artifact IDs and derived bindings invalidated by merge or restore.

Git object IDs identify Git objects. Artifact `sha256` fields identify artifact
bytes. They are different namespaces even when the repository itself uses
SHA-256. Artifact bytes are not copied into the Git repository; their exact
pointers remain auditable while byte availability follows the run-retention
contract.

Checkout does not trust a commit merely because Git can read it. Lattice checks
the commit/tree modes and types, exact tree shape, manifest key set and parent
list, every entity blob ID and raw digest, reparsed entity identity/type,
aggregate digests, project/object-format bindings, and recomputed artifact and
input pointers. API terminal import additionally requires one terminal
`DesignRun` that binds the durable run ID, project, result, and exact generation;
metadata cannot relabel a generation owned by another run.

## Authored intent and derived truth

Ordinary commits preserve the full verified snapshot for audit. Semantic
compare, merge, and restore operate on a conservative authored projection.
Unknown future entity types default to derived, so a new model cannot silently
become mergeable design intent.

| State | History behavior |
|---|---|
| Project, design brief, requirement wording, component/catalog choice, interface, frame, assembly node, mate, part specification, source citation, feature, input artifact, assumption, clarification, and user answer | Authored and keyed by stable entity ID. |
| Project linear run/head fields | Preserved in the full snapshot; cleared from authored intent. |
| Requirement generation, evaluation status, and evidence IDs | Preserved for audit; reset to unevaluated for merge/restore. |
| Generated geometry paths/bounds, component mass, derived height, and part code/geometry artifact links | Preserved for audit; removed from authored intent and invalidated. |
| Solver-derived transforms | Preserved for audit; restored as identity and unsolved. |
| Validation, measured evidence, artifacts, packages, approvals, and other unreviewed types | Derived. They are never promoted through semantic merge or restore. |

Stable entity IDs are the merge keys for the authored types explicitly listed
above, including today's frame, feature, and interface records. The partner
profile contract reserves stable document/body/sketch/entity identities for
future authored models, but unknown types remain derived until they are added
to this allowlist. Derived topology names and mappings are never merge keys. If
the same authored entity changes differently on both sides, or one side
deletes it while the other changes it, Lattice reports a real conflict rather
than guessing at geometric intent.

## Branch updates and crash behavior

Branch creation and advancement use Git's atomic compare-and-swap ref update:
the new tip is installed only when the current tip equals the expected object
ID (or the all-zero object ID for creation). A stale writer receives a conflict
containing expected, actual, and attempted identities. Repeating a completed
same-tip update is treated as idempotent realization, not a false conflict.
Reflogs are created for design refs. Symbolic design refs are rejected, and
updates use Git's no-dereference mode so a tampered alias cannot redirect a CAS
write to another branch.

Before publishing a named branch, Lattice performs a full canonical checkout of
its source commit. New-ref admission is serialized across local processes with
a per-project file lock, so the 1,024-ref ceiling is enforced before the CAS
rather than discovered after repository poisoning. The lock and reflogs must be
singly linked regular files. If Git completes a ref write at the overall
deadline, a fresh bounded read-back adopts the exact published tip, reports an
exact conflict, or leaves the outcome explicitly indeterminate; it never reports
a known successful write as absent.

Lineage is never inferred from an ambient ref. A child uses either the exact
source commit admitted for a history operation or its parent's recorded
commit; otherwise its non-fatal history projection is
`parent_history_unavailable`. Parentless runs create root commits. When sibling
children race or import in different orders, the first may advance the shared
parent branch and later siblings receive deterministic divergent branches from
that same parent.

Objects are written before the ref update. A crash or losing CAS race can leave
unreachable objects, but cannot publish a partially written branch tip. This
slice intentionally performs no automatic garbage collection; repository
maintenance and a retention policy for unreachable objects are follow-up work.
For a newly named restore/iteration branch, creation at the verified source tip
and advancement to the regenerated commit are two CAS operations performed
only after the controller reaches terminal truth. A crash between them can
leave the branch safely at that source commit; retry recognizes the state and
continues without treating it as regenerated output.

## Semantic compare and three-way merge

Compare resolves each closed selector as either a validated branch or a full
object-format commit ID, verifies both tips, reports their merge bases, and
keeps four result classes separate: authored-state changes, derived-state
changes, artifact-pointer changes, and measurement/evidence changes. Merge
preview accepts the same typed selector kinds while preserving branch selectors
as the backward-compatible default.

Log and semantic-operation responses bind the URL run, project, and object
format. Log entries expose a source run only when the recorded metadata is a
bounded path-safe run ID. Commit inspection returns normalized authored values
separately from derived values/IDs and invalidations. Artifact and input records
remain content-hash pointers: their availability explicitly says that bytes are
not embedded in Git and whether an exact local backing run is merely retained
for later verification.

Three-way merge requires two different branches and exactly one best common
ancestor. It merges normalized authored entities by stable ID:

- a one-sided add, edit, or delete is accepted;
- identical changes on both sides are accepted once;
- different edits to the same entity are `both_modified` conflicts;
- delete/change pairs are `deleted_vs_modified` conflicts.

The core library can publish a clean two-parent merge with CAS on the target
branch, and it marks all derived bindings from base/ours/theirs invalid. The
current HTTP API intentionally exposes **merge preview only**. It returns the
base and tips, conflicts or merged entity IDs, authored-state hash when clean,
the invalidation set, and `requires_regeneration: true`. Publishing a product
merge needs a run path that regenerates geometry and evidence; the API does not
pretend a clean JSON merge is validated CAD.

## Verified restore is fork plus regeneration

Restore never rewinds a run, mutates an immutable generation, or makes old
derived evidence current. The API:

1. treats the URL run as a context run, resolves its verified project and
   object format, and verifies the selected commit and canonical tree anywhere
   in that same project repository;
2. derives the source run and terminal generation from the commit manifest and
   embedded terminal `DesignRun`; when a retained run with that ID exists it
   must bind the exact commit, generation, project, and terminal result;
3. permits a fetched self-contained commit whose source run is not retained to
   regenerate only at the honest `mockup` tier, never by promoting unsigned
   transport history to proven local execution;
4. requires a new, unused design branch name without publishing the ref;
5. resolves and hashes exact retained backing input bytes before job admission
   when authored input artifacts exist; missing bytes remain a conflict;
6. creates a fresh run/controller from normalized authored entities and
   rechecks any input bytes during materialization;
7. regenerates geometry, checks, artifacts, evidence, and packaging; and
8. only after a verified terminal result, creates the branch at the source tip
   using CAS and then advances it to the new commit with a second CAS.

The HTTP response and native protocol keep `context_run`, commit-derived
`source_run`, `source_commit`, project, and object format separate. The fresh
run cannot alias either historical identity. This lets a later run in the same
project restore an arbitrary verified earlier commit without pretending the
URL run authored that commit.

If content-bound external input bytes are no longer retained, restore returns a
conflict even though the historical authored record remains inspectable. Clean
merge commits currently have no backing-run input mapping, which is another
reason merge publication is not exposed through the API yet. Restore creates no
`UserIteration` provenance: its trigger and commit operation are explicitly
`history_restore`/`restore`.

## Git execution and repository admission

Lattice resolves one absolute Git executable and invokes it without a shell.
Every call receives a fixed, scrubbed environment; controlled author/committer
identity; explicit bare `GIT_DIR`; the expected `GIT_COMMON_DIR`; disabled
system/global config; a disabled hooks path; and no pager, prompt, replace refs,
alternate object database, or optional locks. The per-project storage root,
repository root, and required object/ref directory chains may not be symlinks.
Commondir, worktree, alternates, grafts, shallow state, replacement refs,
symbolic or non-commit design refs, unexpected configs, object formats, or refs
cause admission or integrity failure. Design reflog entries and the ref-admission
lock must also be regular, singly linked files, preventing an append or lock
alias from affecting a hard-linked path outside the repository. Repository-local
hook files are inert because every Git invocation overrides the hook path.

Git calls have bounded input, stdout, stderr, and wall time. Reader threads
enforce output limits while the child is still running; an over-limit or timed
out process group is terminated. Repository-wide verification has a 60-second
overall deadline.

These choices implement the compare-and-swap behavior described by
[Git `update-ref`](https://git-scm.com/docs/git-update-ref) and treat SHA-256 as
the distinct storage format documented by Git's
[hash-function transition](https://git-scm.com/docs/hash-function-transition).

## Explicit remote synchronization

Remote product history is an additive, human-triggered transport layer over
this same canonical commit contract. It uses isolated same-format staging,
complete Lattice verification before object promotion, a separate
`refs/remotes/lattice/<remote>/design/**` namespace, atomic/CAS tracking refs,
leased fast-forward publication, and safe pull without Git content merging.
Opening a project never synchronizes. The complete trust model, URL and
transport boundary, operation resource, error taxonomy, cancellation behavior,
and rollback contract are specified in
[`REMOTE_GIT_SYNCHRONIZATION.md`](REMOTE_GIT_SYNCHRONIZATION.md).

## Migration, retention, and rollback

There is no destructive schema migration. Existing projects and `ProjectManifest`
documents remain readable; finished runs acquire history lazily when a history
endpoint needs them. Parent-first import preserves sibling divergence even when
legacy endpoints are visited in different orders. Native persisted projections
are optional, and malformed or unknown history identities degrade to
`unavailable` rather than being shown as trusted attribution. Native clients
also reject status or terminal payloads whose run ID differs from the run they
requested, so a valid history shape cannot be attached to the wrong run.

Run retention may remove generated artifact bytes according to its existing
policy. It does not delete the separate project history repository. A later
restore therefore may be blocked by missing external inputs while log, compare,
and commit inspection remain available.

Code rollback is an ordinary source revert. Runtime data rollback means
selecting a verified earlier design commit and creating a new restoring run; it
never edits published generations or refs in place. Repositories created by the
feature may remain on disk as additive audit data and can be archived after the
service is stopped. Do not reinterpret a SHA-256 repository as SHA-1.

## Explicitly out of scope

- provider-specific hosting, pull-request APIs, credential/keychain plumbing,
  signatures, or multi-user authorization (provider-neutral controlled file
  synchronization is implemented; HTTPS/SSH remain capability-gated);
- automatic garbage collection or cross-repository deduplication;
- automatic topology reconciliation or merging derived geometry/evidence;
- HTTP merge publication before regeneration is wired;
- claims of physical validation, manufacturability, supplier acceptance, or
  human release from a design commit alone.

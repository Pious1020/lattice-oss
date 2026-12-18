# Lattice for macOS

The packaged SwiftUI `Lattice.app` is the sole canonical macOS product. Its
native SwiftUI/AppKit shell uses the Rust `lattice-swift-bridge` runtime and the
Rust-owned Metal viewport. The former `lattice-macos-app` Rust/AppKit crate is
removed from the workspace and is not a supported launch path.

## Requirements

- macOS 26 or newer with the macOS 26 SDK
- Rust 1.88 or newer
- `uv` when the application needs to start the repository-local API backend

The configured backend may already be running. The supported developer launcher
starts from the repository root, allowing `BackendManager` to discover and start
the repository-local API when needed, and stops only the child it started.
Merely launching the application or leaving the backend idle does not submit a
run or consume model tokens. A generation request is created only by an explicit
**Send** or **Retry** action.

## Launch locally

From the repository root, use the supported launcher:

```sh
apps/macos/scripts/run-app.sh
```

The launcher packages the app and then executes the exact
`Lattice.app/Contents/MacOS/Lattice` executable while keeping the repository as
the process cwd. Set `LATTICE_API_BASE_URL` for a developer-only endpoint
override, or configure the endpoint in Settings; this value is an HTTP(S) URL,
not an API key. Finder launches do not inherit shell environment or repository
cwd, so use an already-running API or the URL saved in Settings when opening
`Lattice.app` from Finder.

## Assistant behavior and configuration

The Studio has one Assistant composer in the right inspector. It discovers
`GET /assistant/capabilities` after connecting and treats backend health and
assistant readiness as separate states. A healthy keyless API leaves local
project, viewport, evidence, and history work available while disabling Send
with an actionable unavailable state. The app never stores provider keys and
never substitutes mock text for a missing coordinator.

For a configured workflow, start the API from a shell that already contains
the authorized provider environment, then point the app at that HTTP(S)
endpoint in Settings. Finder only needs the saved endpoint; credentials remain
in the separately managed backend process. The native app submits through
assistant HTTP protocol v1 over bridge command protocol v3, streams durable
events with replay, and supports truthful cancellation and clarification when
the capability response advertises them.

The user transcript and staged attachments change only after the API admits the
turn. Ordinary text conversation does not create a design version or Git
history record. A version appears only from an explicit validated run binding
or a verified, exact-hash STEP/STL artifact.

## Package a local application bundle

```sh
apps/macos/scripts/package-app.sh
```

The command creates an unsigned `apps/macos/dist/Lattice.app`, embeds the
compiled Rust bridge library, compiles the SwiftUI sources, and requires the
exported Swift-owned canonical-surface marker. It does not sign or notarize the
bundle. Open it with `open apps/macos/dist/Lattice.app`.

## Package an unsigned DMG

```sh
apps/macos/scripts/package-dmg.sh
```

This repeatably builds the application bundle and creates
`apps/macos/dist/Lattice-<version>-unsigned.dmg`. The DMG and bundled app are
unsigned and not notarized.

## Product truth

The native inspector reports only states exposed by the API: submission,
running, finished, and error. It does not invent phase progress or typing. A
finished run can still be partial, fail checks, contain a refusal, or have no STL
artifact; the interface preserves those distinctions.

When the API supplies a valid history projection, the Design Map and History
workspace show its named branch and abbreviated Git object ID. The persisted
record validates the project, object format, and full ID before presenting
attribution; missing, conflicted, malformed, or unavailable history is never
shown as a recorded commit. Bridge protocol v3 exposes typed native controls
for branch creation, commit inspection, branch-or-commit comparison, semantic
merge preview, arbitrary verified historical restore, remote configuration and
status, explicit fetch/publish/push/pull, tracking-branch creation, durable
operation observation, and cancellation. Opening or navigating a project never
synchronizes, and fetched peers are labeled unsigned transport sources rather
than trusted collaborators.

**AI-generated — verify dimensions and measured checks before manufacturing.**

# Goal 09 — Native Autopilot and Advanced UX handoff

Status: historical completion handoff for the original Goal 09 delivery. The
canonical product now uses one Studio and one Assistant composer; current
behavior and launch guidance live in `apps/macos/README.md`,
`apps/macos/HANDOFF_SWIFT_UI.md`, and `apps/macos/HANDOFF_RUST_BRIDGE.md`.
The original work below remains native SwiftUI/AppKit/Metal over the Rust
runtime and viewport. It added no web presentation dependency and did not
change the default-OFF recipe feature flag.

## Commits

- `abe1f1b` — `feat(macos): bridge native assistant transport`
- `7bdd0ca` — `feat(macos): secure assistant attachment handoff`
- `152708f` — `feat(macos): build shared autopilot workspace`
- `2e15d31` — `test(macos): prove packaged native UX states`
- This document is the completion-marker commit.

No history was rewritten and nothing was pushed.

## Delivered experience

- Project Hall uses native document semantics for recent `.latticeproject`
  documents, New Design, Open, and model import.
- A new workspace persists a one-time Autopilot/Advanced choice. Both modes use
  the same `ProjectManifest`, `WorkspaceStore`, conversation, attachments,
  selection, versions, and artifacts.
- Autopilot is genuinely chat-only until a usable artifact and matching native
  geometry are both present. It then reveals a real Rust-owned Metal viewport,
  keeps chat primary, and presents bridge-backed save/package actions.
- Advanced is a balanced, resizable three-pane workspace: Design Map, native
  Model Stage, and an Assistant/Details/Evidence inspector. Its sidebar and
  inspector collapse adaptively and restore when width returns.
- The conversation supports streaming roles, bounded rendering/storage,
  selection and copy, Return/Shift-Return/Command-Return, retry/refine/cancel,
  accessible clarification choices, citations, artifacts, drag/drop/paste,
  native file panels, and draft recovery.
- Attachments are hash-deduplicated and bounded to eight files, 5 MiB each and
  20 MiB total. They remain local until Send, use security-scoped bookmarks,
  stage through opaque transfers, expose type/size/progress/error, and have
  independently operable cancel/remove controls.
- Search permission is visible and resets per turn. Query disclosure, progress,
  offline, provider-unconfigured, rate-limit, timeout, and unsafe-link states
  are explicit. Citation links are public HTTPS only and open in the default
  browser; retrieved claims are labeled separately from measured geometry and
  conflicting sources are flagged.
- Native semantic materials and Liquid Glass are confined to interactive and
  navigation chrome. Runtime presentation responds to Reduce Motion and Reduce
  Transparency; the deterministic accessibility fixture also exercises those
  branches with 1.35× text.

## State model

```mermaid
stateDiagram-v2
    [*] --> ProjectHall
    ProjectHall --> ModeChoice: New Design
    ProjectHall --> SharedWorkspace: Open or import
    ModeChoice --> AutopilotChat: Let Lattice figure it out
    ModeChoice --> Advanced: Advanced controls
    AutopilotChat --> AutopilotWorking: Send
    AutopilotWorking --> AutopilotChat: Clarify, fail, or cancel
    AutopilotWorking --> ResultReview: usable artifact + matching Metal geometry
    ResultReview --> AutopilotWorking: Refine
    AutopilotChat --> Advanced: switch mode
    AutopilotWorking --> Advanced: switch mode
    ResultReview --> Advanced: switch mode
    Advanced --> AutopilotChat: no usable result
    Advanced --> ResultReview: usable result remains
    state SharedWorkspace {
        [*] --> PersistentProject
        PersistentProject --> PersistentConversation
        PersistentProject --> PersistentEngineeringState
    }
```

Mode switching changes presentation only. Workspace ID, conversation ID,
event watermark, draft, attachments, artifacts, versions, selection, and camera
state remain shared. Assistant frames must match workspace, active turn, and a
strictly newer sequence before they can mutate visible state.

## Protocol and ownership

- C ABI version remains `1`.
- The legacy JSON bridge protocol remains accepted as v1; Swift negotiates JSON
  bridge protocol v2. Capabilities advertise `supported_protocol_versions:[1,2]`.
- Goal 1 assistant HTTP requests and SSE frames remain protocol v1 inside the
  bridge envelope. Future or malformed assistant frames become diagnostics,
  not crashes or state changes.
- Bridge v2 adds `assistant_start_turn`, `assistant_cancel_turn`, and
  `assistant_reconnect_turn`, plus `assistant_frame`,
  `assistant_attachment_state`, and `assistant_unavailable` events.
- `lattice_runtime_stage_transfer_for_workspace` assigns staged bytes to one
  workspace. A descriptor contains only transfer ID, SHA-256, basename, media
  type, size, and kind. On Send, Rust consumes it once, uploads to
  `/assistant/attachments`, verifies returned metadata exactly, then starts the
  turn with the server attachment reference.
- Payload, transfer, event, message, activity, workspace, request-history, and
  retry-archive bounds remain enforced in Rust. Swift keeps a 2,000-message
  transcript, a bounded activity list, and renders a 200-message window.
- Closing a workspace invalidates its epoch and local streams. Cancellation
  distinguishes confirmed cancellation from “server may continue.”

The authoritative wire details are in
`apps/macos/crates/lattice-swift-bridge/PROTOCOL.md` and the matching C contract
is in `apps/macos/crates/lattice-swift-bridge/include/lattice_swift_bridge.h`.

## Changed paths

- Rust assistant/core:
  `apps/macos/crates/lattice-core/src/{assistant.rs,client.rs,lib.rs}`
- Rust/C bridge:
  `apps/macos/crates/lattice-swift-bridge/{PROTOCOL.md,include/lattice_swift_bridge.h,src/abi.rs,src/protocol.rs,src/runtime.rs}`
- Swift application/state:
  `apps/macos/swift/Sources/App/{ChatModels.swift,LatticeApp.swift,NativeFileWorkflows.swift,ProjectModels.swift,WorkspaceCommands.swift,WorkspaceStore.swift,WorkspaceStore+Operations.swift,WorkspaceStore+RuntimeEvents.swift}`
- Swift bridge/viewport:
  `apps/macos/swift/Sources/Bridge/{BridgeModels.swift,BridgeProtocol.swift,LatticeRuntime.swift,MetalViewportRepresentable.swift}`
- Swift presentation:
  `apps/macos/swift/Sources/Views/{AdvancedInspector.swift,AutopilotWorkspaceView.swift,DesignMapSidebar.swift,ForgeShelf.swift,Goal9Fixtures.swift,MetalStage.swift,ProjectHall.swift,StudioView.swift}`
- Native tests:
  `apps/macos/swift/Tests/{Goal9StateFixtureSuite.swift,ViewportBridgeSmoke.swift}`
- Build, validation, AX, and capture scripts:
  `apps/macos/scripts/{audit-ax-fixtures.sh,capture-ui-fixture.sh,package-app.sh,scan-native-privacy.sh,test-package-fixture.sh,test-swift.sh,validate-package.sh}`
- Packaged visual/AX evidence: `apps/macos/proof/goal09/`
- Completion marker: `docs/handoffs/GOAL_09_NATIVE_UX.md`

## Exact gates and results

All provider variables were removed from the environment for every build,
test, package, audit, and capture command.

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  CARGO_TARGET_DIR=/tmp/lattice-goal-09-cargo \
  cargo fmt --manifest-path apps/macos/Cargo.toml --all -- --check
```

PASS — no formatting output.

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  CARGO_TARGET_DIR=/tmp/lattice-goal-09-cargo \
  cargo clippy --manifest-path apps/macos/Cargo.toml \
  --workspace --all-targets -- -D warnings
```

PASS — workspace/all-target Clippy completed with warnings denied.

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  CARGO_TARGET_DIR=/tmp/lattice-goal-09-cargo \
  cargo test --manifest-path apps/macos/Cargo.toml \
  --workspace --all-targets
```

PASS — zero failed tests. This includes 35 bridge tests, 20 viewport tests,
12 core tests, client/coordinator/application suites, backend-owned smoke,
viewport smoke, and native Metal smoke.

```sh
sdk="$(xcrun --sdk macosx --show-sdk-path)"
sources=("${(@f)$(find apps/macos/swift/Sources -type f -name '*.swift' -print | LC_ALL=C sort)}")
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  xcrun swiftc -typecheck -warnings-as-errors \
  -strict-concurrency=complete -warn-concurrency \
  -target arm64-apple-macosx26.0 -sdk "$sdk" \
  -import-objc-header apps/macos/crates/lattice-swift-bridge/include/lattice_swift_bridge.h \
  "${sources[@]}"
```

PASS — all Swift application sources typechecked with strict concurrency and
warnings as errors.

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  apps/macos/scripts/test-swift.sh
```

PASS — linked real bridge/Metal camera, selection isolation, rollback,
restoration fallback, and teardown smoke; Goal 9 state fixtures; protocol-v1
assistant replay/stale-frame guards; attachment/search/citation E2E; and native
Metal viewport smoke.

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  apps/macos/scripts/test-package-fixture.sh
```

PASS — native Swift executable, document UTIs, embedded bridge, rpath,
signatures, injected-failure rollback, successful replacement, personal-path
and credential rejection, architecture rejection, and empty-source rejection.

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  CARGO_TARGET_DIR=/tmp/lattice-goal09-target \
  BUNDLE_DIR=/tmp/lattice-goal09-package.app \
  apps/macos/scripts/package-app.sh

env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  apps/macos/scripts/validate-package.sh /tmp/lattice-goal09-package.app

env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  apps/macos/scripts/scan-native-privacy.sh /tmp/lattice-goal09-package.app
```

PASS — staged and installed bundle validation succeeded. The direct executable
and dylib scan found no personal paths, credential-shaped values, provider
keys, or web-presentation dependencies.

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  apps/macos/scripts/audit-ax-fixtures.sh \
  /tmp/lattice-goal09-package.app \
  apps/macos/proof/goal09/AX_AUDIT.txt
```

PASS — seven packaged fixtures, 7/7. All interactive elements were named,
clarification and attachment actions were independently navigable, transcript
reading order was sensible, and there was no duplicate sidebar control.

The global Python suite was intentionally not run because Goal 3 owns that
integration gate.

## Screenshot and visual findings

Every PNG below was recaptured from `/tmp/lattice-goal09-package.app` after the
final Swift build and visually inspected.

| Evidence | Finding |
| --- | --- |
| `01-mode-choice-medium-light.png` | Two clear native choices, concise copy, default Autopilot emphasis, no dashboard clutter. |
| `02-chat-empty-medium-light.png` | Truly chat-only empty state: transcript area, composer, attach, Search, Send, Refine, and mode menu only. |
| `03-attachments-medium-dark.png` | Dark appearance; filename, STEP type, 1 KB size, progress, and stop affordance remain readable. |
| `04-research-progress-medium-light.png` | Human-readable source-search activity and disclosed query without chain-of-thought. |
| `05-cited-research-large-light.png` | Title, domain, date, claim, query, and explicit “retrieved source — not measured geometry” truth label. |
| `06-clarification-medium-light.png` | One prompt with separate M4 and #10 accessible choices; no duplicated question. |
| `07-generation-progress-medium-dark.png` | Bounded activity, truthful cancellation state, and calm dark presentation. |
| `08-success-result-large-light.png` | First usable result reveals an actual Rust/Metal STL triangle, measured artifact truth, and native save action. |
| `09-warning-result-large-dark.png` | Same real Metal path with partial/warning truth, never represented as release-ready. |
| `10-advanced-three-pane-large-light.png` | Balanced resizable Design Map / Model Stage / inspector allocation with one sidebar toggle. |
| `11-chat-empty-small-light.png` | Small window remains usable; tertiary chrome yields before composer or transcript clips. |
| `12-accessibility-large-text-medium-light.png` | 1.35× text plus deterministic reduced-motion/transparency branches; no clipping. |
| `13-offline-medium-dark.png` | Offline state is explicit and preserves local project work. |
| `14-reconnect-medium-light.png` | Reconnect state exposes the last accepted event watermark. |
| `15-stale-switch-large-dark.png` | Advanced shared chat explicitly reports an ignored late result from the previous workspace. |
| `16-design-history-large-light.png` | A validated named design branch and abbreviated SHA-256 commit appear beneath the finished version without implying branch-management controls. |

Spacing, pane balance, semantic hierarchy, glass placement, light/dark contrast,
small-window behavior, large-text layout, and the real viewport result path were
accepted after inspection. `AX_AUDIT.txt` records the packaged accessibility
tree and named-control evidence.

## Truthful capability limits

- Deterministic assistant/search fixtures do not require a model or research
  provider. Live endpoint/provider integration remains Goal 3's integration
  responsibility; the native client already speaks the documented Goal 1/8
  contracts and exposes capability failures without fabricating results.
- Citations default conservatively to retrieved/unverified. Independent
  verification or conflict presentation becomes more specific only when the
  assistant frame supplies those fields; a citation is never treated as a
  geometry measurement.
- The screenshot STL is deliberately a one-triangle deterministic fixture. It
  proves the packaged Rust parser, opaque transfer, native Metal allocation,
  and render path—not production model quality.
- Section, interference, toolpath, and stress presentation consumes typed scene
  data when the runtime supplies it; the presentation layer does not invent
  absent analysis data.
- The package is ad-hoc signed for local verification. Distribution signing,
  notarization, and provider deployment are outside this goal.
- The implementation targets macOS 26 and does not add a compatibility web UI.

# Native SwiftUI studio handoff

## Status

The native macOS 26 presentation slice is complete in the current tree. It is a
real SwiftUI/AppKit application backed by the Rust runtime and Rust-owned Metal
viewport. It contains no web-rendered UI, no production mock project tree, and
no automatic or test-time live model request.

The packaged SwiftUI executable is the sole macOS product surface. The former
Rust/AppKit application shell has been removed; the supported developer
launcher packages and executes this same bundle binary.

The application entry point is
`apps/macos/swift/Sources/App/LatticeApp.swift`. The source is intentionally
maintained as a direct Swift source tree; packaging compiles it with `swiftc`
instead of checking in an Xcode project.

## Build and package

Strict Swift 6.3.2/macOS 26 typecheck (zsh):

```sh
sdk="$(xcrun --sdk macosx --show-sdk-path)"
sources=("${(@f)$(find apps/macos/swift/Sources -type f -name '*.swift' -print | LC_ALL=C sort)}")
env -u ZAI_API_KEY xcrun swiftc \
  -typecheck \
  -warnings-as-errors \
  -strict-concurrency=complete \
  -warn-concurrency \
  -target arm64-apple-macosx26.0 \
  -sdk "$sdk" \
  -import-objc-header \
    apps/macos/crates/lattice-swift-bridge/include/lattice_swift_bridge.h \
  "${sources[@]}"
```

The release package is built and validated by:

```sh
env -u ZAI_API_KEY \
  CARGO_TARGET_DIR="${TMPDIR:-/tmp}/lattice-macos-target" \
  BUNDLE_DIR="${TMPDIR:-/tmp}/Lattice.app" \
  apps/macos/scripts/package-app.sh

apps/macos/scripts/validate-package.sh "${TMPDIR:-/tmp}/Lattice.app"
```

`package-app.sh` builds the Rust bridge library, compiles all Swift sources with
warnings as errors and strict concurrency, embeds the dylib in
`Contents/Frameworks`, installs the required executable rpath, signs the dylib
before the outer application, validates the staged bundle, and atomically
replaces the destination. A prior bundle is restored if post-install validation
fails. `Info.plist` exports `com.lattice.project` as an Editor-owned
`.latticeproject` package and retains STL as an Alternate/Viewer document type.

## Application architecture

`LatticeApp` owns four native scenes:

- Project Hall, with real New Design, Open, and recent-document actions;
- a `DocumentGroup` backed by the autosaved `LatticeProjectDocument` package;
- Settings; and
- one Lattice Help window.

Each Studio window is a `NavigationSplitView` with:

- a source-list Design Map for design, object, immutable-version, evidence, and
  export identity;
- a dominant native Metal Stage containing the borrowed Rust `MTKView`;
- one right inspector with Assistant, Details, Evidence, and History tabs; and
- one shared Assistant transcript and composer with attachments, per-turn
  search permission, clarification, Send, Retry, and Stop states.

`AppSession` owns process-wide nonsecret settings, text scale, Finder/open
routing, and coordinated shutdown. Each `WorkspaceStore` owns exactly one
window's manifest projection, selection, version lineage, request correlation,
tasks, save state, and `MetalViewportModel`. Every open document receives a
fresh runtime workspace ID so two copies of one package cannot share close or
watch state. `RuntimeService` is an actor and is the only owner of the process
runtime handle.

The manifest preserves accepted request snapshots, security-scoped attachment
and saved-artifact bookmarks, run/version lineage, panes, conversation state,
selection, text scale, orientation, wireframe, and exact camera pose. Legacy
mode/shelf fields remain decodable only for project migration; they do not mount
a competing product surface. Remote
bytes stay in opaque transfers/cache until an explicit native save. Reads and
writes are bounded and off-main. Save writes use sibling temporary files and a
cancellation-aware atomic commit: cancellation before replacement removes the
temporary and leaves the destination untouched; a completed replacement is
truthfully recorded/revealed even if cancellation arrives immediately after.

## Bridge contract

Swift imports only the authoritative header at
`apps/macos/crates/lattice-swift-bridge/include/lattice_swift_bridge.h` and
expects C ABI v1 and bridge command protocol v3. Assistant HTTP events remain
protocol v1; those version numbers are intentionally independent.

The v1 viewport surface used by Swift includes:

- real native view hosting and transactional prepared-STL insertion;
- Fit, Isometric, Front, Top, Right, wireframe, redraw, fixed-step orbit, pan,
  and zoom;
- the 28-byte versioned `LatticeCameraState` get/set/callback contract; and
- stable mesh selection plus the native selection callback.

Swift retains the stable selection-to-mesh map, keeps the Rust viewport alive
longer than the borrowed view, frees every owned string/transfer/prepared mesh
exactly once, and clears callbacks before destruction. Programmatic Swift
selection suppresses the synchronous native callback so choosing a version or
other non-mesh row cannot feed a native deselection back into the Design Map.
Actual pointer selection still updates Swift selection and Evidence.

Camera restore rejects invalid state without mutating the prior pose. Async STL
preparation occurs off-main; main-actor insertion commits a complete replacement
only after all new meshes succeed. Failed or stale replacement preserves the
prior valid geometry and camera. Reopening a selected version without a
viewable STL restores and discloses the most recent prior valid model.

Runtime events are decoded into versioned, strongly typed models. Unknown events
remain diagnostics. Request ID, submission ID, workspace ID, run ID, generation,
and selection generation remain distinct. Stale details, edit-targets, artifact,
package, and viewport completions may be cached but cannot mutate newer visible
context. `close_workspace` cleanup is authoritative even under event-queue
pressure; app termination waits for bounded workspace joins and runtime
shutdown without killing an externally owned server.

## Implemented product truth

The UI presents honest, event-backed states for:

- no document, empty design, local STL while offline, connecting, and ready;
- separate backend-health and assistant-capability states, including a healthy
  keyless server that leaves local work available but disables Assistant Send;
- request admission, multiple streamed text/activity frames, exact-cursor
  replay, uncertain cancellation, and locally stopped watching;
- a single accepted user row, clarification answer commit only after the
  durable server event, and matching-draft/attachment restoration on rejection;
- text-only turns without fabricated design/history versions, plus version
  promotion only for an explicit run binding or verified STEP/STL artifact;
- terminal Passed, Needs attention, Partial, Refused, Failed, and missing-STL
  outcomes without equating Finished with Passed;
- independently missing/failed parts, checks, report, artifact, package, and
  edit-target projections;
- retry-identical, typed Boolean/number/string refinement, 409 stale generation,
  restored watch-only runs, and server-may-continue wording;
- malformed/oversized STL and attachments, bounded transfer/import batches,
  save cancellation/failure, prior-valid model fallback, and sanitized errors;
- inactive/narrow windows and independently collapsed sidebar and inspector;
  and
- a one-time terminal result reveal that respects manual navigation/dismissal.

Unsupported facts are absent or labeled unavailable. No production sample
objects, percentages, checks, or geometry are fabricated.

## Liquid Glass and visual behavior

The layout follows native macOS structure and semantic system colors. The
Design Map is a sidebar, Evidence is the system inspector, controls use native
toolbar/menu materials, and the Stage remains edge-to-edge rather than living
inside a decorative card.

The Assistant composer uses one restrained native surface; tokens, fields,
toolbar controls, and evidence sections are not independently glassed. Reduce
Motion avoids decorative transitions. Reduce Transparency replaces custom
translucent composer/stage treatments with semantic opaque control backgrounds.
The Metal clear color resolves from `NSColor.windowBackgroundColor`, and
inactive, contrast, light/dark, and accent variations remain system-owned.

## Commands and accessibility

Native commands include:

- Command-O/Open, Command-Shift-O/Import STL, and native document/window/edit
  behavior;
- Command-B Design Map, Command-Option-B inspector, and Command-L Assistant;
- Command-Return Send to Assistant, Try Again, Command-R Refresh, and Stop;
- F/Fit while the Stage owns keyboard focus; Isometric, Front, Top, Right, and
  wireframe; arrow orbit, Option-arrow pan, and plus/minus zoom; and
- Command-plus/minus/0 for persistent 0.85–1.35 app text scale.

Every gesture has a menu/keyboard/accessibility equivalent. The Metal canvas has
a synchronized structured alternative exposing Model Stage, displayed version,
objects, visibility/selection, status, bounds when known, and all viewport
actions. Semantic symbols are paired with exact status text. Announcements do
not move focus. The AppKit viewport supplies a native focus-ring mask.

Fresh packaged AX audit results:

- AX access was trusted; the real STL Studio exposed 107 accessible elements.
- Design Map, Assistant, Model Stage, Current selection, Workspace status,
  Fit Model, Standard View, Wireframe, and Evidence were all present.
- The Studio exposed exactly one sidebar-toggle button (`Hide Sidebar`).
- The structured Stage exposed the imported object and Fit/orbit/pan/zoom/
  orientation/wireframe actions; native toolbar actions were enabled with real
  geometry.
- Maximum app text scale was active: Make Text Larger was disabled while Make
  Text Smaller and Actual Size remained enabled. The preference was restored to
  1.0 after the audit.
- A second Project Hall instance made the Studio inactive; it reported not
  frontmost while its complete AX window tree remained accessible.
- Runtime accessibility flags during the audit were Reduce Motion `false`,
  Reduce Transparency `false`, and Increase Contrast `false`. The source paths
  above provide the explicit reduced-motion/transparency fallbacks; contrast is
  handled through semantic colors/native glass with no override.
- Full Keyboard Access was disabled by the host (`AppleKeyboardUIMode` unset),
  so synthetic Tab events remained at the window and are not misreported as a
  successful traversal. AX inspection still verified logical native controls,
  enabled states, action labels/help, menu equivalents, and the structured
  canvas alternative. Accessibility Inspector was installed; the deterministic
  AX API audit was used for recorded output.

## Deterministic localhost vertical proof

The final proof ran with every model-provider key absent and a localhost-only
fixture. It recorded:

- bridge command protocol **v3** with assistant HTTP protocol **v1**;
- capability discovery separated from `/health`;
- one admitted turn with exact submission/turn correlation;
- accepted, planning, tool-progress, and completed SSE frames in exact sequence;
- no provider credential or external-network dependency; and

- launch POSTs: **0**;
- explicit Create POSTs: **1**;
- explicit refinement POSTs: **1**;
- total POSTs: **2**;
- Stop Watching POST delta: **0**;
- Stop Watching event delta: **2**;
- Create/child status GETs: **2 / 2**;
- original artifact GETs: **3**;
- opaque artifact bytes: **135**;
- opaque package bytes: **33**;
- native viewport reached Ready: **yes**;
- stale completion changed selection/model: **no / no**;
- external fixture survived runtime shutdown: **yes**; and
- drained events: **25 primary + 3 transfer-workspace events**.

The sequence covered accepted, running, terminal, details, an independent parts
projection failure, real artifact/package transfers, one typed refinement,
current-child restoration during a delayed old artifact transfer, Stop Watching
truth, authoritative workspace close, and external-backend ownership.

## Verification

```text
Swift warnings-as-errors strict-concurrency typecheck
  PASS
linked Swift/Rust viewport smoke
  PASS: camera readback, programmatic-selection isolation, rollback,
        prior-valid restoration, and teardown
Rust fmt + workspace all-target Clippy (-D warnings)
  PASS
Rust workspace all-target tests
  PASS: bridge 33, viewport 20, owned-backend/native Metal smokes, and all
        core/client/coordinator/app tests
package fixture
  PASS: native compile/link, document UTIs, embedded dylib/rpath/signatures,
        atomic rollback/replacement, source and architecture rejection
deterministic localhost Swift vertical proof
  PASS with the request/byte/event counts above
owned source web/theme/personal-path scan
  PASS
env -u ZAI_API_KEY uv run ruff check .
  PASS
env -u ZAI_API_KEY uv run pytest -q
  PASS: 100%, exit 0; only documented dependency/CadQuery/duplicate-ZIP and
        simulated-process-loss warnings
```

No live model endpoint was contacted. Production source contains no WebView,
HTML, CSS, JavaScript/TypeScript, WebGL, Electron, Tauri, or browser canvas.
The package contains no credential acquisition or personal absolute path.

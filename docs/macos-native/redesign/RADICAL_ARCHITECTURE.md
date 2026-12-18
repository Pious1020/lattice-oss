# Lattice Studio: radical native macOS architecture

Status: superseded historical implementation contract for the original
three-agent build. The canonical product now uses one Assistant composer in the
Studio inspector; Forge Shelf and `lattice-macos-app` references below describe
the retired design and are not current launch or product guidance.

## One product sentence

**Lattice is a model-first Mac engineering studio where intent creates an
immutable version and evidence proves what was made.**

It is not a chat client, run dashboard, or translucent web app. The object is
the hero; the model service is infrastructure.

## The radical interaction

The application opens as a full-window, native Metal stage. Three system layers
organize work around it:

1. A floating native **Design Map** sidebar holds the project, objects,
   versions, evidence, and exports in a shallow source list.
2. One custom, morphing Liquid Glass **Forge Shelf** sits as a top-aligned Stage
   safe-area accessory immediately beneath the toolbar. At rest it asks
   “Describe a design” or “Describe a change” beside the current version
   context. On focus it expands downward into a compact workbench for a brief
   and attachments. Its placement and single aligned scroll-edge treatment make
   it read as a precision command surface, never a bottom chat composer.
3. A native, contextual **Evidence inspector** shows properties, requirements,
   checks, assumptions, artifacts, and version lineage for the selection. It is
   not a permanent conversation transcript.

The shelf collapses to honest status after submission while the model remains
interactive. When the selected active version finishes, the Evidence inspector
may reveal itself once to show the result, as the owner requested, provided the
person has not navigated away or explicitly dismissed it since submitting. It
must not steal text focus, change the camera, or resize a pane the person has
already adjusted. Otherwise, completion is a passive version-row/status update.

The prior model remains available during generation and on failure. A completed
result becomes a new version, never a destructive replacement. The primary flow
is Create, Inspect Evidence, Compare, Refine, and Export—not message bubbles.

## What must disappear

- The permanent `AI Inspector`, chat transcript, and backend activity messages.
- The fixed `AI Generated / Electronics Enclosure / Adapter Plate` mode popup.
  Templates become optional starting points behind New Design disclosure.
- Recursive raw API folders and raw run IDs in the happy path.
- Backend health as a toolbar feature. Show concise offline recovery only when
  it blocks an action; diagnostics can expose details.
- The boxed result text area, artifact popup, and horizontal action pile.
- Duplicate Fit/Isometric/Front/Top/Right controls.
- Pane-sized manual glass wrappers, arbitrary dark cards, fixed frames, fixed
  radii, decorative gradients, and any green chat theme.
- Rust-authored window/layout composition after the Swift shell reaches parity.

## Native ownership boundary

```text
SwiftUI application on @MainActor
├── WindowGroup, NavigationSplitView, inspector, toolbar, Commands
├── Design Map, Forge Shelf, Evidence views, focus and restoration
├── AppKit adapters for mature Mac behaviors
├── LatticeRuntime Swift wrapper ───────────┐
└── MetalViewportRepresentable ──────────┐  │
                                        │  │ versioned C ABI
Rust lattice-swift-bridge cdylib        │  │
├── lattice-core runtime/coordinator ◀──┘  │
├── exact submission and backend truth     │
└── lattice-viewport / native MTKView ◀────┘
```

- SwiftUI owns all presentation, glass, native controls, menu commands, focus,
  accessibility environments, and window restoration.
- AppKit from Swift handles the native viewport host, open/save panels, Quick
  Look, responder-chain details, and precision Mac behaviors where useful.
- Rust owns HTTP, backend lifecycle, run coordination, exactly-once submission,
  artifact bytes, STL admission, camera math, Metal resources, and native
  `MTKView` rendering.
- No WebView, WKWebView, HTML, CSS, JavaScript, TypeScript, browser canvas,
  WebGL, Three.js, Electron, Tauri, or imitation glass is allowed.

## Repository layout and ownership

```text
apps/macos/
├── Cargo.toml / Cargo.lock
├── crates/
│   ├── lattice-core/                 # preserve
│   ├── lattice-viewport/             # preserve
│   ├── lattice-macos-app/            # legacy prototype; do not extend
│   └── lattice-swift-bridge/         # Agent 1
│       ├── include/lattice_swift_bridge.h
│       └── src/...
├── swift/                             # Agent 2
│   └── Sources/...
├── scripts/ and README.md             # Agent 3
└── dist/Lattice.app                   # generated, never commit
```

Agent 1 owns the new Rust bridge crate plus the workspace Cargo manifest and
lockfile, and may make the narrow two-phase mesh-preparation change in
`lattice-viewport`. Agent 2 owns only `apps/macos/swift/**`. Agent 3 owns packaging,
bundle metadata, native smoke helpers, the macOS README, and integration proof.
Agent 3 may make minimal cross-layer integration fixes only after both handoff
markers exist and no other agent has staged changes.

## Fixed C ABI

Agent 1 may refine names for C correctness, but must preserve these operations
and write the authoritative header before Agent 2's final compile:

```c
typedef struct LatticeRuntime LatticeRuntime;
typedef struct LatticeViewport LatticeViewport;
typedef struct LatticeByteTransfer LatticeByteTransfer;
typedef struct LatticePreparedMesh LatticePreparedMesh;
typedef uint64_t LatticeMeshId;

LatticeRuntime *lattice_runtime_create(const char *base_url,
                                       char **error_out);
bool lattice_runtime_send_json(LatticeRuntime *runtime,
                               const char *command_json,
                               char **error_out);
char *lattice_runtime_drain_events_json(LatticeRuntime *runtime);
LatticeByteTransfer *lattice_runtime_take_transfer(LatticeRuntime *runtime,
                                                   uint64_t transfer_id,
                                                   char **error_out);
uint64_t lattice_runtime_stage_transfer(LatticeRuntime *runtime,
                                        const uint8_t *bytes,
                                        size_t length,
                                        const char *display_name,
                                        char **error_out);
bool lattice_runtime_discard_transfer(LatticeRuntime *runtime,
                                      uint64_t transfer_id);
const uint8_t *lattice_byte_transfer_data(const LatticeByteTransfer *transfer);
size_t lattice_byte_transfer_length(const LatticeByteTransfer *transfer);
void lattice_byte_transfer_destroy(LatticeByteTransfer *transfer);
bool lattice_runtime_shutdown(LatticeRuntime *runtime,
                              uint32_t timeout_ms,
                              char **error_out);
void lattice_runtime_destroy(LatticeRuntime *runtime);

LatticeViewport *lattice_viewport_create(char **error_out);
void *lattice_viewport_native_view(LatticeViewport *viewport);
LatticePreparedMesh *lattice_stl_prepare(const uint8_t *bytes,
                                         size_t length,
                                         const char *display_name,
                                         char **error_out);
void lattice_prepared_mesh_destroy(LatticePreparedMesh *mesh);
LatticeMeshId lattice_viewport_insert_prepared_mesh(
    LatticeViewport *viewport,
    LatticePreparedMesh *mesh,
    char **error_out);
bool lattice_viewport_remove_mesh(LatticeViewport *viewport,
                                  LatticeMeshId mesh_id);
void lattice_viewport_clear(LatticeViewport *viewport);
void lattice_viewport_fit_all(LatticeViewport *viewport);
void lattice_viewport_set_standard_view(LatticeViewport *viewport,
                                        int32_t view);
void lattice_viewport_set_wireframe(LatticeViewport *viewport, bool enabled);
void lattice_viewport_destroy(LatticeViewport *viewport);

void lattice_string_free(char *value);
const char *lattice_bridge_version(void);
```

The ABI contract is explicit:

- All handles are opaque. Null inputs fail safely; no panic or exception crosses
  C. FFI entry points catch Rust panics.
- Swift creates, uses, and destroys a viewport on the main thread. The returned
  `NSView` pointer is borrowed for exactly the lifetime of its viewport handle;
  Swift must not release it independently.
- Strings returned by Rust are owned allocations freed only with
  `lattice_string_free`. Input strings and byte buffers are borrowed only for
  the duration of a call and copied when retained.
- Commands and events are versioned UTF-8 JSON envelopes. JSON is a process ABI,
  not a UI technology. Unknown fields are tolerated; incompatible envelope
  versions produce a readable event/error.
- `launch`/`refresh` can check health and list runs but never submit. `submit`,
  `retry`, and `iterate` are separate explicit commands. One accepted explicit
  Swift command maps to exactly one existing Rust submission effect.
- The runtime owns Tokio and any backend child it started. Destruction must
  cancel local work, stop only the owned child, join worker threads, and return
  in a bounded time. It must leave port 8000 clear when it owned that process.
- Every asynchronous command carries `workspace_id` and `request_id`; every
  success/error event echoes them. Submission identity is a separate field.
  Late results are cacheable by stable identity but never allowed to overwrite a
  newer selection/request generation.
- Artifact/package/attachment bytes never enter JSON or base64. Events return a
  bounded `transfer_id`, filename/purpose/count; Swift explicitly takes or
  discards the opaque transfer and destroys it after copying/using the bytes.
- STL decode/admission produces a pure `LatticePreparedMesh` off-main. Only GPU
  insertion/removal occurs on main. Replacing a version is transactional: insert
  all new meshes, roll them back if any insertion fails, then remove prior mesh
  IDs only after complete success.
- Runtime shutdown is independent of the command queue and bounded by an
  explicit timeout. A process-wide Swift runtime is shared by windows; each
  window owns only its viewport. Closing one window cannot kill work for others.

## Swift state contract

`WorkspaceStore` is the single `@MainActor` presentation source of truth. It
owns only UI state and immutable snapshots from Rust:

- sidebar and inspector visibility;
- selection and shallow Design Map nodes;
- current/prior version and available artifacts;
- optional validated design-history status, branch, full commit ID, object
  format, and bounded error code for each version;
- draft brief, attachments, Forge Shelf expansion and focus;
- honest runtime state: offline, ready, submitting, generating, finished,
  partial, refused, failed checks, missing geometry, or error;
- whether the inspector was manually dismissed after the current submission.

It never invents planner phases or percentages. It never clears a draft before
server acceptance. It never auto-retries a POST. It never hides partial,
refusal, missing-STL, or independently failed resource states.

Each window is backed by a real autosaved `.latticeproject` package/document.
Its manifest stores the draft, attachment bookmarks, accepted request snapshots,
run/version lineage, restoration/selection state, and references to cached
artifacts without embedding remote bytes by accident. Try Again is enabled only
when the exact archived input remains reproducible.

## Window and information hierarchy

- Default window: approximately 1480 × 920 pt; minimum 860 × 620 pt.
- Design Map: 240 pt default, 220–300 pt practical range.
- Evidence inspector: 340 pt default, 300–440 pt practical range.
- Collapse inspector before sidebar as width shrinks. The Metal stage remains at
  least 60% of a normal window and never becomes a thin preview column.
- Evidence is closed on launch, no-document, and no-selection states. It opens
  only from an explicit selection/command or the guarded one-time completion
  behavior. The default Studio is Stage-dominant, never three permanent columns.
- Design Map top-level groups: Design, Objects, Versions, Evidence, Exports.
  Keep at most two visible levels. Search appears when useful.
- A recorded version may show its design branch and abbreviated commit ID in
  the Versions row. The full ID remains available to accessibility/help text;
  conflict, unavailable, or malformed projections do not impersonate a commit.
- Raw run IDs and backend details appear only under Copy Diagnostics.
- Toolbar: sidebar toggle, project identity, Fit/orientation menu, render style,
  concise unbordered status, inspector toggle. Use `ToolbarSpacer` to define
  native groups. Do not duplicate Generate or every camera preset.
- Menus expose every pointer/gesture action and standard Mac File/Edit/View/
  Window/Help behavior. Command-Return creates; Command-L focuses the dock;
  Command-B toggles Design Map; Command-Option-B toggles Evidence; F fits when
  the stage is active.

## Real Liquid Glass

- `NavigationSplitView`, `.inspector`, toolbar, menus, controls, and sheets get
  their macOS 26 appearance from the system. Do not add backing glass to them.
- The Forge Shelf is the only custom glass family. Implement it with one
  `GlassEffectContainer`, stable `glassEffectID` values, regular glass for the
  text-bearing editor, and glass-prominent styling only for Create Design or
  Create Version.
- The Metal stage, lists, forms, reports, evidence, and model are content, never
  glass.
- No fixed glass tint. Use the person's system accent. Status uses a symbol plus
  text; color alone is never meaning.
- Reduce Transparency must remain coherent with opaque system adaptation.
  Increase Contrast strengthens edges and selection. Reduce Motion replaces
  shelf morphs and camera interpolation with immediate state or a short dissolve.
- Use background extension only for meaningful stage atmosphere under system
  navigation, never to blur evidence-bearing geometry or text.

Primary implementation references:

- https://developer.apple.com/documentation/TechnologyOverviews/adopting-liquid-glass
- https://developer.apple.com/documentation/swiftui/landmarks-building-an-app-with-liquid-glass
- https://developer.apple.com/documentation/swiftui/glasseffectcontainer
- https://developer.apple.com/videos/play/wwdc2025/310/
- https://developer.apple.com/videos/play/wwdc2025/323/

## Stage behavior

- Embed the existing Rust-owned `NSView`/`MTKView` with
  `NSViewRepresentable`; never shuttle rendered pixels into Swift.
- Open a model in a useful three-quarter fitted view; never edge-on.
- Preserve orbit, pan, zoom, Fit, standard views, wireframe, demand-driven idle
  rendering, resize, scale-factor handling, and native gestures.
- Empty/loading/failure/no-STL are truthful native stage states. Never display a
  placeholder mesh.
- Keep the prior valid model visible while a new version generates or fails.
- Stage overlays are sparse: one selection breadcrumb and the Forge Shelf. View
  commands live in the toolbar/menu, not another six-button floating capsule.

## Definition of done

1. `Lattice.app` builds from the command line with the macOS 26 SDK, launches as
   a genuine SwiftUI/AppKit app, and embeds the Rust dylib and native `MTKView`.
2. The default window unmistakably matches the radical model-first anatomy; it
   is not the old three dark panels with new blur.
3. Actual SwiftUI Liquid Glass is visible only on functional/navigation layers
   and the Forge Shelf. No green AI panel and no web runtime exists.
4. A local ASCII and binary STL can be loaded, fitted, orbited, panned, zoomed,
   and switched to a standard view without a network or model API.
5. Launch performs no submission. Send/Retry/Iterate are explicit and exactly
   once. Runtime/event teardown stops only an app-owned backend child.
6. Finished, passed, partial, refused, failed-check, and missing-STL outcomes are
   distinct in text and symbol, not only color.
7. Window resizing works at minimum/default/full-screen sizes; no hardcoded
   frames clip controls. Keyboard, VoiceOver labels, Reduce Motion, and Reduce
   Transparency have deliberate behavior.
8. `otool`, `codesign`, `plutil`, Rust tests, Swift type/build checks, Ruff, and
   the full Python test suite pass. No live model call is made during proof.
9. After proof, the app and backend are stopped and port 8000 is clear.
10. The bundle has an original Lattice app icon rather than the generic
    executable icon. Its structural-plane design follows the checked-in HIG
    contract and has no text, baked fake glass, Apple hardware, or copied mark.

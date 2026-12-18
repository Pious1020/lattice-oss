# Lattice macOS: native controls and radical control surface

Research date: 2026-07-15. The supplied HIG section from **Pop-up buttons** through
**Progress indicators** was read in full. This is a design and architecture proposal, not an
implementation spec for a browser shell.

## Decision

Replace the hand-laid Rust/AppKit application shell with a SwiftUI macOS application, keep
networking, run coordination, admission rules, and domain truth in Rust, and preserve the
Rust-owned Metal/MetalKit viewport behind a thin native bridge.

The radical move is not “more glass.” It is removing the permanent chat-and-results column and
making the model the app:

- an edge-to-edge Metal stage is the primary content layer;
- a floating, morphing **Forge Dock** is the one custom Liquid Glass control surface;
- a system sidebar is the workspace navigator;
- a system inspector is contextual to the current model, part, run, check, or artifact;
- progress is honest and quiet; and
- every control is a native SwiftUI or AppKit control. There is no `WKWebView`, HTML, CSS,
  JavaScript, TypeScript, canvas, or WebGL fallback.

This is a better use of actual Liquid Glass than wrapping whole panels in glass. Apple describes
glass as the top functional layer for navigation and important controls, above content—not the
content background itself. See [Meet Liquid Glass](https://developer.apple.com/videos/play/wwdc2025/219/)
and [Build an AppKit app with the new design](https://developer.apple.com/videos/play/wwdc2025/310/).

## What the current app gets right—and what must go

Read-only inspection covered `apps/macos/crates/lattice-macos-app`, `lattice-core`, and
`lattice-viewport`.

Keep:

- The product is already native: AppKit through `objc2`, a real `MTKView`, Metal shaders, native
  menus, open/save panels, keyboard focus, drag and drop, and accessibility labels.
- `lattice-core` has the correct truth boundary: an explicit user action submits exactly once;
  statuses are authoritative; local polling cancellation never claims to cancel the server job.
- `lattice-viewport` already owns deterministic native Metal rendering and pointer/trackpad input.
- `NSSplitViewItem.sidebar` and `.inspector` are the right structural primitives.

Replace:

- `build_browser` and `build_inspector` manually wrap entire structural panes in
  `NSGlassEffectView`. On macOS 26, the sidebar/inspector split behaviors already provide the
  appropriate materials. The extra layer is visually heavy and defeats the intended hierarchy.
- The inspector is a fixed-coordinate stack containing mode, conversation history, safety copy,
  result text, artifact selection, composer, attachments, and seven actions. It has no stable
  information hierarchy and cannot adapt cleanly to new control heights or localization.
- Control frames and heights are hard-coded throughout. Apple explicitly asks macOS 26 apps to use
  adaptive layout because mini through medium controls are taller than before.
- Five camera buttons exist both in the toolbar and in a floating glass strip. One command should
  have one clear home, with menu-bar alternatives and shortcuts.
- The toolbar's custom status text receives the same glass treatment as actions and can look
  clickable. Apple's Photos example removes toolbar glass from noninteractive status/title items.
- Toolbar customization and autosaving are disabled even though these are useful expert commands.
- The refinement flow is an `NSAlert` containing a pop-up and a raw JSON text field. Creating a new
  iteration is not an exceptional condition; it belongs in a typed, persistent inspector.
- Routine failures are routed through modal alerts. Most are actionable inline states, not urgent
  interruptions.
- There is no search interface despite a resource tree that will become harder to scan as runs and
  artifacts accumulate.
- The menu bar omits important standard app, Window, and Help commands, and uses “Toggle” labels
  where stateful Show/Hide labels are expected.

## The new anatomy

```text
┌ macOS toolbar: Sidebar | Camera ▾ | Render | unbordered status | Inspector            ┐
│ ┌ floating system sidebar ┐ ┌──────────── native Metal stage ──────────────────────┐ │
│ │ Search workspace        │ │                                                      │ │
│ │ Scope: All Runs Models  │ │               selected geometry                     │ │
│ │                         │ │                                                      │ │
│ │ Project                 │ │                                                      │ │
│ │  Models                 │ │      ┌──── Forge Dock: mode | brief | attach | Go ┐ │ │
│ │  Runs                   │ │      └─────────────────────────────────────────────┘ │ │
│ └─────────────────────────┘ └──────────────────────────────────────────────────────┘ │
│                                              ┌ contextual system inspector ┐         │
│                                              │ Part / Run / Check / File   │         │
│                                              │ typed fields and actions    │         │
│                                              └─────────────────────────────┘         │
└─────────────────────────────────────────────────────────────────────────────────────┘
```

### 1. The stage

`MetalViewportRepresentable: NSViewRepresentable` hosts the existing Rust-owned AppKit `NSView`
whose content is `MTKView`. The stage fills the detail region and redraws on demand exactly as it
does today. Camera framing uses the detail view's safe-area insets, so a model stays centered in
the unobscured region even while the sidebar floats over the stage.

Do not mirror or blur geometry to fake extension. If the stage has a decorative gradient, hero
image, or empty-state artwork, apply `backgroundExtensionEffect()` to that backdrop only. Live
Metal content may extend under the sidebar, but selectable geometry and dimension labels remain
inside the safe area. This avoids turning a visual effect into misleading CAD evidence.

### 2. The navigator

Use a two-column `NavigationSplitView` when the inspector is closed; add `.inspector` for the
trailing context panel. The leading `List(selection:)` has at most two hierarchy levels:

- **Project** — Models, Assemblies, References
- **Runs** — Active, Recent, Needs Attention
- **Saved Views** — user-defined camera/visibility states

Rows use SF Symbols and the user's system accent color. A fixed color appears only when it carries
meaning—for example, amber for a check requiring attention. The sidebar is shown by default,
user-resizable, restorable, and automatically collapses only when the window becomes narrow.

Place `searchable` at the top of the sidebar because it filters this navigation/resource set, not
the model pixels. Search begins as the person types, offers recent and predictive suggestions, and
defaults to broad scope. A compact scope control narrows to All, Models, Runs, Checks, or Files.
This follows the HIG patterns demonstrated by Settings for sidebar-local search and Mail/Notes for
split-view search. See [Search fields](https://developer.apple.com/design/human-interface-guidelines/search-fields)
and [Sidebars](https://developer.apple.com/design/human-interface-guidelines/sidebars).

Advanced structured filters are a native `NSTokenField` wrapped with `NSViewRepresentable`, not
hand-drawn chips. Suggested tokens include `status:running`, `status:failed`, `kind:stl`,
`passed:false`, and `run:<id>`. Return or comma commits a token. Token context menus offer Remove,
Negate, and Copy Filter. Do not show this field until a person chooses **Add Filter**; ordinary
search stays simple. Mail's recipient and search-token behavior is the model. See
[Token fields](https://developer.apple.com/design/human-interface-guidelines/token-fields).

### 3. The Forge Dock

The dock floats at the bottom center of the Metal stage. At rest it is one compact control group:

1. a labeled pop-up `Picker` for generation mode;
2. a single-line `TextField` reading “Describe a part or change”;
3. an Attach pull-down `Menu`;
4. a prominent **Generate** button.

Focusing the brief morphs the dock into a wider editor with a native `TextEditor`, attachment
tokens, safety disclosure, and explicit Generate/Close actions. Use one
`GlassEffectContainer(spacing:)`, `glassEffectID`, and a matched glass transition so the compact
and expanded shapes join rather than cross-fade. The button uses `.buttonStyle(.glassProminent)`;
the surrounding editor uses regular glass. Tint only the primary Generate action, using the
system accent color.

This is the correct place for explicit custom glass: it is the app's most important control,
floats over content, and changes shape in response to interaction. Apple's Freeform inline tools
are the conceptual precedent. Apple's runnable design reference is
[Landmarks: Building an app with Liquid Glass](https://developer.apple.com/documentation/swiftui/landmarks-building-an-app-with-liquid-glass),
which demonstrates system toolbar glass, background extension, global search, glass containers,
and morphing effects.

The Attach pull-down has four related actions: **Choose Files…**, **Open STL…**, **Open Folder…**,
and **Use Selected Artifact**. It is a pull-down because these are commands, not mutually exclusive
states. Generation mode is a pop-up because General, Electronics Enclosure, and Adapter Plate are
mutually exclusive states. See [Pull-down buttons](https://developer.apple.com/design/human-interface-guidelines/pull-down-buttons)
and [Pop-up buttons](https://developer.apple.com/design/human-interface-guidelines/pop-up-buttons).

### 4. The contextual inspector

Use SwiftUI's `.inspector(isPresented:)` with `InspectorCommands()` and a restorable width of
320–520 pt. It contains the properties and actions of the current selection; it is never a second
navigation tree and never a transcript dumping ground.

- **Nothing selected:** project summary, backend state, recent activity.
- **Part selected:** identity, dimensions, material, quantity, appearance, source.
- **Run selected:** authoritative state, assumptions, checks, parent/generation lineage, Retry and
  Refine.
- **Check selected:** measured value, expected value, tolerance, evidence, suggested fix.
- **Artifact selected:** type, generation, size, View, Save As…, Reveal in Finder, and path.

The current conversation history becomes a **Run Activity** timeline reachable from a run row and
the Window menu. It is not permanently mixed with the design editor.

Refinement is a native `Form`, generated from the editable target's schema:

- bounded continuous number: `Slider` + formatted `TextField` + `Stepper`, with live preview;
- exact dimension or tolerance: formatted `TextField` + `Stepper`, with visible unit;
- finite enumeration: pop-up `Picker`;
- arbitrary value with likely presets: AppKit `NSComboBox`;
- Boolean: `Toggle`;
- color: native `ColorPicker`/`NSColorWell` and the system color panel;
- short string: `TextField`; long design text: `TextEditor`;
- local source location: `NSPathControl` in the inspector body, never in the toolbar.

Validation appears beside the field and blocks Apply. **Apply Refinement** creates the explicit new
iteration and leaves the parent intact, so it does not need a destructive confirmation alert.

## Exact native control contract

| Need | Native choice | Contract |
| --- | --- | --- |
| Generation mode | SwiftUI `Picker` with menu style | Mutually exclusive; show visible **Mode** label and useful General default. |
| Camera presets | SwiftUI `Menu` pull-down | Commands: Fit All, Isometric, Front, Top, Right; symbols plus shortcuts. |
| Render style | Segmented `Picker` | Surface, Wireframe, X-Ray remain visible because they are frequent view states. |
| Add/import | SwiftUI `Menu` pull-down | Four direct commands; never hide Generate or Open behind a generic ellipsis. |
| Artifact browsing | Sidebar/inspector `List`, not pop-up | Artifacts may be numerous and have per-row actions/status; selection stays visible. |
| Resource search | `.searchable(..., placement: .sidebar)` | Live broad search, suggestions, scope refinement, empty-state explanation. |
| Advanced filters | AppKit `NSTokenField` bridge | Native editing, reordering, suggestions, accessibility, and context menus. |
| Local location | AppKit `NSPathControl` bridge | Standard path in inspector body; drag and click are supported; no server pseudo-paths. |
| Material with custom entry | AppKit `NSComboBox` bridge | Only when custom values are valid; otherwise use a finite pop-up picker. |
| Mesh/annotation color | `ColorPicker` or `NSColorWell` | Use the system picker and saved colors; color must encode appearance, not decoration. |
| Opacity/section depth | `Slider` + exact field | Live feedback; min leading/max trailing; ticks only where meaningful. |
| Quantity/dimension nudge | `Stepper` beside formatted field | Value is always visible; Shift-click can apply 10× step in an AppKit implementation. |
| Names and exact numbers | `TextField` + `FormatStyle` | Persistent label, locale-aware formatting, inline validation, logical tab order. |
| Design brief | `TextEditor` when expanded | A brief is multi-line text; placeholder alone is not the lasting label. |
| Routine failure | Inline content state | Backend unavailable, missing artifact, or failed check must not interrupt with an alert. |
| Irreversible destructive act | Native alert | Specific title and action verbs; Cancel available; no vague “Error” or Yes/No. |
| Unknown-duration run | Circular `ProgressView` | Indeterminate and transient; no invented percent or phase; do not label the spinner itself. |
| Known download/export | Linear `ProgressView(value:total:)` | Determinate only from real byte/work totals; offer Cancel only if semantics are real. |
| Ordered peer pages | No control | Page controls are unsupported on macOS and the workspace is hierarchical, not paged. |
| Scrolling | One native `ScrollView` per pane | No same-axis nesting; automatic edge effect; hard style only for pinned dense headers. |

Relevant HIG sources: [Path controls](https://developer.apple.com/design/human-interface-guidelines/path-controls),
[Alerts](https://developer.apple.com/design/human-interface-guidelines/alerts),
[Page controls](https://developer.apple.com/design/human-interface-guidelines/page-controls),
[Scroll views](https://developer.apple.com/design/human-interface-guidelines/scroll-views),
[Color wells](https://developer.apple.com/design/human-interface-guidelines/color-wells),
[Combo boxes](https://developer.apple.com/design/human-interface-guidelines/combo-boxes),
[Sliders](https://developer.apple.com/design/human-interface-guidelines/sliders),
[Steppers](https://developer.apple.com/design/human-interface-guidelines/steppers),
[Text fields](https://developer.apple.com/design/human-interface-guidelines/text-fields), and
[Progress indicators](https://developer.apple.com/design/human-interface-guidelines/progress-indicators).

## Toolbar and menu bar

### Toolbar

Use a customizable SwiftUI toolbar with stable item IDs and saved configuration:

- leading: sidebar toggle;
- primary action group: camera pull-down, render-style segmented picker;
- flexible separation;
- unbordered authoritative status text and optional indeterminate spinner;
- trailing: inspector toggle.

Use `ToolbarSpacer` to make the intended glass groups explicit. Let standard toolbar controls
receive their system Liquid Glass automatically. Do not apply `glassEffect` again. Keep the status
unbordered; if an AppKit `NSToolbarItem` remains, set `isBordered = false`. Do not add a second
prominent Generate button here: its visible home is the Forge Dock, with the menu command and
keyboard shortcut as alternatives. A numeric/item badge is appropriate only for new
attention-worthy checks, not ordinary counts.

Apple's macOS 26 AppKit session shows the exact precedents: Photos' noninteractive toolbar text,
automatic button grouping, separate pop-up/search glass, `NSToolbarItemGroup`, spacers, prominent
items, badges, and automatic light/dark adaptation. It also says to use system sidebar and
inspector split behaviors rather than adding another backing material.

### Menu bar

Use SwiftUI `Commands` so standard responder-chain behavior and keyboard shortcuts remain native.
Items stay visible and become disabled when unavailable.

- **Lattice:** About, Settings…, Services, Hide, Hide Others, Show All, Quit.
- **File:** New Workspace, Open…, Open Recent, Close, Import STL…, Export Selected Artifact…,
  Export Run Package….
- **Edit:** Undo/Redo, Cut/Copy/Paste/Delete/Select All, Find, Spelling, substitutions, dictation,
  Emoji & Symbols as system appropriate.
- **View:** Show/Hide Sidebar, Show/Hide Inspector, Show/Hide Toolbar, Customize Toolbar…, Fit All,
  Render Style submenu, Enter/Exit Full Screen.
- **Run:** Generate, Retry, Refine…, Refresh Runs, Stop Following. “Stop Following” must say that
  the server run can continue; it is not Cancel Run.
- **Window:** standard Minimize, Zoom, window/tab navigation, Bring All to Front, Run Activity.
- **Help:** Lattice Help and Send Feedback.

See [The menu bar](https://developer.apple.com/design/human-interface-guidelines/the-menu-bar).
Do not use a tab bar inside this single-canvas workspace: tabs are top-level navigation, not a
place for Model/Camera actions. Native macOS window tabs can still host multiple workspaces. See
[Tab bars](https://developer.apple.com/design/human-interface-guidelines/tab-bars).

## Liquid Glass rules for Lattice

1. **System structure first.** `NavigationSplitView`, toolbar, and inspector receive platform
   glass. Remove full-pane `NSGlassEffectView` wrappers.
2. **One custom glass family.** The Forge Dock uses a single `GlassEffectContainer`; any adjacent
   glass controls share it for correct sampling and performance.
3. **Content never becomes glass.** Metal geometry, reports, tables, forms, and long text remain on
   the content layer.
4. **Regular by default, clear rarely.** Use clear glass only when the stage provides reliable
   contrast across all light/dark and high-contrast settings.
5. **Tint communicates prominence.** Accent tint belongs on Generate. Fixed color is reserved for
   semantic warning/destructive/status meaning.
6. **No decorative scroll-edge effects.** Keep automatic style; use hard only beneath pinned dense
   headers. Each split pane gets one aligned effect.
7. **Respect accessibility settings.** Test Reduce Transparency, Increase Contrast, Reduce Motion,
   keyboard-only navigation, VoiceOver, accent colors, and both appearances. The dock's morph has
   a reduced-motion opacity/size fallback.

Official implementation references:

- [Applying Liquid Glass to custom views](https://developer.apple.com/documentation/swiftui/applying-liquid-glass-to-custom-views)
- [`glassEffect(_:in:)`](https://developer.apple.com/documentation/swiftui/view/glasseffect(_:in:))
- [`GlassEffectContainer`](https://developer.apple.com/documentation/swiftui/glasseffectcontainer)
- [`NSGlassEffectView`](https://developer.apple.com/documentation/appkit/nsglasseffectview)
- [`NSGlassEffectContainerView`](https://developer.apple.com/documentation/appkit/nsglasseffectcontainerview)
- [`backgroundExtensionEffect()`](https://developer.apple.com/documentation/swiftui/view/backgroundextensioneffect())
- [`NSBackgroundExtensionView`](https://developer.apple.com/documentation/appkit/nsbackgroundextensionview)

## Swift + Rust + Metal boundary

```text
SwiftUI @main app (MainActor)
  ├─ WorkspaceStore: UI state, selection, restoration, commands
  ├─ native SwiftUI/AppKit controls and presentations
  ├─ MetalViewportRepresentable ───────┐
  └─ LatticeCoreClient ────────────┐   │
                                   │   │ C ABI, opaque retained handles
Rust lattice-ffi static library    │   │
  ├─ lattice-core: HTTP, tokio, coordinator, authoritative events
  ├─ lattice-viewport: STL, camera, Metal resources, MTKView delegate
  └─ no UI layout, menu, glass, window, alert, or file panel ownership
```

Create a small `lattice-ffi` `staticlib` with two opaque handles:

- `LatticeRuntimeHandle`: explicit send/retry/refine/refresh/download commands and an event
  callback. Events are immutable, versioned UTF-8 JSON envelopes decoded into Swift `Codable`
  values. JSON here is a process-local ABI payload, not a web UI.
- `LatticeViewportHandle`: creates and retains the existing native `NSView`, loads STL bytes,
  changes camera/render state, and destroys on the main thread.

Every crossing copies buffers or has an explicit retain/free function. Rust never calls SwiftUI
off the main actor; callbacks enqueue copied events and Swift applies them with
`Task { @MainActor in ... }`. Swift never holds borrowed Rust slices. The runtime owns Tokio;
Swift owns presentation and state restoration. This preserves the existing exactly-once submit
gate and honest polling semantics.

Use [`NSViewRepresentable`](https://developer.apple.com/documentation/swiftui/nsviewrepresentable)
to host the viewport and AppKit-only controls. The reverse bridge,
[`NSHostingView`](https://developer.apple.com/documentation/swiftui/nshostingview), is useful only
during an incremental migration; it should not remain the final app root. `MTKView` is already an
`NSView` on macOS and remains the rendering surface; see
[`MTKView`](https://developer.apple.com/documentation/metalkit/mtkview).

## OS and SDK availability

The repository already declares macOS 26 as its minimum, so the redesign should be unapologetically
macOS 26-native rather than maintaining a parallel pre-glass layout.

| API/capability | Availability implication |
| --- | --- |
| SwiftUI `glassEffect`, `Glass`, `GlassEffectContainer`, glass button styles | macOS 26.0+. The initializer that passes a custom `Glass` to `GlassButtonStyle` is macOS 26.1+ in the current SDK; the standard `.glass` style is 26.0+. |
| `ToolbarSpacer` | macOS 26.0+. Use it to define toolbar glass grouping. |
| `backgroundExtensionEffect()` | macOS 26.0+. Apply to backdrop content, not evidence-bearing geometry. |
| AppKit `NSGlassEffectView` / `NSGlassEffectContainerView` | macOS 26.0+. Needed only for AppKit custom controls, not SwiftUI structural panes. |
| `NSBackgroundExtensionView` | macOS 26.0+. AppKit equivalent when extension cannot be expressed in SwiftUI. |
| `NSSplitViewItem.automaticallyAdjustsSafeAreaInsets` and split-item accessories | macOS 26.0+. Relevant if the shell retains an AppKit split controller during migration. |
| SwiftUI `scrollEdgeEffectStyle` | macOS 26.0+. Prefer automatic. |
| AppKit `NSScrollEdgeEffectStyle` / accessory preferred style | macOS 26.1+ in the current SDK; guard if the deployment target remains 26.0. |
| `NSToolbarItem.style`, background tint, badges; `NSView.prefersCompactControlSizeMetrics`; `NSSlider.neutralValue` | macOS 26.0+. Use only where specified above. |
| `NavigationSplitView` | macOS 13.0+; no compatibility issue. |
| SwiftUI `.inspector` and `InspectorCommands` | macOS 14.0+; no compatibility issue. |
| `NSViewRepresentable`, `NSHostingView`, `MTKView` | Long predates the target; no macOS 26 gate. |

Apple's migration advice is to build with Xcode 26, extend content edge-to-edge, audit hard-coded
control heights, and then add glass only to key custom controls. At research time this machine has
the macOS 26.5 SDK and Swift 6.3.2 in Command Line Tools, but no selected full Xcode installation;
an Xcode project, previews, asset catalog work, and `xcodebuild` verification require installing or
selecting full Xcode.

## Implementation order and proof

1. Add the versioned Rust FFI library and tests proving one explicit Swift command creates one core
   command, callbacks own their memory, and teardown is race-free.
2. Add the Swift app target, `WorkspaceStore`, menu bar, and system split structure with placeholder
   detail content.
3. Host the current Metal viewport through `NSViewRepresentable`; prove resize, scale-factor,
   focus, drag, scroll, pinch, selection, and teardown behavior.
4. Build sidebar search, scopes, restoration, and contextual inspector with native controls.
5. Build the compact/expanded Forge Dock and only then add explicit glass/morphing.
6. Remove the Rust-owned window/menu/layout after feature parity; retain Rust core and viewport.
7. Audit every state in light/dark, Reduce Transparency, Increase Contrast, Reduce Motion,
   VoiceOver, keyboard-only use, narrow/wide windows, and full screen.

Release acceptance requires:

- no web frameworks or web-rendered surface in the app process;
- Instruments shows one shared custom glass sampling group for the Forge Dock, not a pane-sized
  stack of effects;
- resizing never clips native controls or places model evidence beneath obstructing glass;
- menu commands and shortcuts work when their visible toolbar control is absent;
- generation never displays fabricated percent/phase, and Stop Following never claims server
  cancellation;
- a selected editable numeric target can be changed without entering JSON;
- all sidebar, search, token, path, slider, stepper, text, progress, alert, and menu behavior follows
  the contracts above.

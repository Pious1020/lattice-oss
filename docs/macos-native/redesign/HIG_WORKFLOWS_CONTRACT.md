# Lattice macOS radical workflows contract

Status: implementation contract for the native redesign. This is an original synthesis of the
supplied Apple HIG material and the existing `apps/macos` implementation; it is not a restatement
of either.

## Product thesis

Lattice is a **project studio for mechanical intent**, not a chat client with a model viewer.
The project, geometry, evidence, and iteration history are the durable objects. AI is a native
command instrument that turns a brief or an explicit parameter edit into a new immutable run.

The redesign must feel radical because the center of gravity changes:

- The Metal model occupies the workspace, edge to edge.
- A compact **Command Shelf** expands only when the person composes or reviews a run.
- A leading **Model Map** expresses project structure and iteration lineage.
- A trailing **Evidence Lens** explains the current selection; it is not a permanent AI panel.
- Artifacts are first-class selectable objects, never entries hidden in a pop-up button.
- Every mutation is either autosaved and undoable, or explicitly identified as an irreversible
  server action before it occurs.

There is no HTML, CSS, JavaScript, browser canvas, WebView, Electron, or Tauri surface anywhere.

## Native implementation boundary

| Layer | Ownership | Contract |
| --- | --- | --- |
| SwiftUI on macOS 26 | App scenes, document windows, toolbar, Command Shelf, result/evidence presentation, Swift concurrency, native Liquid Glass | Use real `GlassEffectContainer`, `glassEffect`, and glass button styles. No visual imitation. |
| AppKit from Swift | `NSDocument`/document controller integration where needed, `NSOutlineView`, drag sessions and file promises, Open/Save panels, Quick Look, responder-chain menus | Preserve mature Mac selection, background drag, menu validation, split resizing, and file behavior. |
| Rust core | Backend lifecycle, API client, run coordinator, project event log, cache manifest, validation, durable domain state | Expose owned `Send` data to Swift through generated UniFFI bindings; never expose AppKit objects from this layer. |
| Rust + native Metal/MetalKit | STL admission, mesh state, camera, hit testing, drawing | Expose an opaque main-thread viewport handle and its `NSView` through a narrow C ABI. Host it with `NSViewRepresentable`. No rendered-image bridge. |

Swift owns presentation truth on `@MainActor`. A Swift `CoreActor` owns the generated Rust core
handle and converts its event stream into typed view state. The viewport wrapper creates, retains,
and destroys its Rust handle on the main thread. DTOs cross the core boundary; secrets, `NSView`,
and arbitrary JSON do not.

## The document model

A Lattice project is a Finder-visible `.latticeproject` package with a stable project ID. It
contains the project manifest, local references/bookmarks, draft state, selection restoration,
run IDs and lineage, cached artifact metadata, and an append-only local action log. Large remote
artifacts are cached separately until the person explicitly embeds them or exports them.

- Autosave after local changes, when the window resigns activity, and before close.
- Support File > New, Open, Open Recent, Close, Duplicate, Rename, Move To, Revert To, and the
  standard shortcuts through the document architecture.
- Use the standard Open panel to browse the file system. A custom screen must never impersonate
  Finder.
- Add a Quick Look generator for `.latticeproject`; use Quick Look in-app for supported artifacts
  that Lattice cannot render.
- The title bar shows the document name and proxy icon. File extensions remain hidden unless the
  system/user asks to show them.

With no document open, show a native **Project Hall**: New Project, Open…, and recent project
thumbnails from Quick Look. It is a recent-document launcher, not a file browser. No splash screen,
logo hold, onboarding carousel, or backend wait precedes it.

## Studio anatomy

```text
┌ Model Map ┬──────────────────── native Metal Stage ────────────────────┬ Evidence Lens ┐
│ project   │                                                            │ selection     │
│ assembly  │      geometry, selection, comparison, measurements        │ provenance    │
│ runs      │                                                            │ checks/actions│
│ evidence  │              [ morphing Command Shelf ]                    │               │
└───────────┴────────────────────────────────────────────────────────────┴───────────────┘
```

### Model Map

Use a native source-list `NSOutlineView`, embedded in SwiftUI, with these top-level groups:

1. **Model** — assembly and part hierarchy.
2. **Iterations** — chronological run lineage, including active and failed runs.
3. **Evidence** — checks, reports, and registered artifacts grouped under their producing run.
4. **References** — imported local files and brief attachments.

Selection is persistent and shared across all panes. Selecting a part focuses it in Metal and
shows its properties; selecting a run restores its model snapshot and result; selecting an STL
loads or selects it; selecting another artifact opens its metadata and Quick Look action. Preserve
expanded nodes, column widths, scroll position, and selection per document. Option-click on a
disclosure triangle expands or collapses descendants. Use centered ellipses for long filenames and
run IDs.

The list supports multiple selection, keyboard navigation, type-to-select, renaming where valid,
and context menus whose commands also exist in the menu bar or Evidence Lens. It never exposes
raw API category plumbing like “Parts / Artifacts / Checks / Report” as four empty child folders.

### Native Metal Stage

The stage is an opaque content plane, not glass. It retains orbit, pan, zoom, fit, standard views,
wireframe, mesh selection, and on-demand rendering. Add selection outlines, named-part focus,
multi-select, isolation, and optional previous-vs-current comparison as native Metal features.

Only one compact view-control group floats over the stage. It contains Fit, View Cube, Projection,
and Display. The toolbar must not duplicate every control. A selection breadcrumb appears at the
top leading edge only while a nested item is selected.

Empty states are useful and direct:

- New project: “Describe a part, or drop a model or drawing.”
- No geometry result: retain the previous model and show the terminal result in context; never
  replace it with a fake mesh.
- Metal unavailable or invalid STL: show a centered native error surface with Copy Details and the
  valid next action. Never fall back to a screenshot or web renderer.

### Command Shelf

The shelf is the signature interaction. At rest it is one native glass capsule at the bottom of
the stage: **Describe a change…** plus Attach and Send. Focus, Command-L, or the Run command expands
it upward into a compact workbench with:

- the editable brief;
- attachment tokens with remove/reveal actions;
- an optional “Generation Strategy” disclosure (General by default; explicit templates only);
- the latest relevant exchange and active-run status;
- Send or Apply Iteration as the single prominent action.

Use one SwiftUI `GlassEffectContainer` with stable effect IDs so the compact capsule morphs into
the expanded shelf. Under Reduce Motion, use an immediate layout change or a short dissolve. The
scrolling transcript and long-form result content are standard content surfaces inside the shelf,
not individually glassed cards.

The shelf is not a chatbot persona. It contains the person’s submitted briefs, Lattice’s concise
clarification or terminal summaries, and explicit iteration diffs. Backend logs, “loaded file”
messages, and transient connection diagnostics never enter this history.

### Evidence Lens

The trailing pane is entirely contextual:

- Part: dimensions, material/metadata, editable targets, provenance.
- Run: state, parent, assumptions, pass/fail, partial/refusal truth, elapsed timestamps.
- Check: requirement, measured value, tolerance, evidence source.
- Artifact: type, producing run, verification/cache state, Open/Preview, Save As, Reveal, Attach to
  Next Iteration, and drag handle.
- Multi-selection: batch-compatible actions only.

An artifact row shows its real state (`remote`, `downloading`, `cached`, `saved`, `unavailable`) and
format. Never flatten a terminal run into a multiline text box, and never choose an artifact from
a pop-up control.

## End-to-end creation and iteration flow

### 1. Launch or resume

Render the last project/window immediately from local state. Restore window frame, split visibility
and widths, outline expansion and selection, stage camera, expanded shelf state, and unsent draft.
Check backend health and refresh remote run states in the background. Launch and refresh must never
submit a generation request or consume model tokens.

If a previously active run exists, reconnect by run ID without POSTing. Keep the local snapshot
usable while reconnecting. Offline is a passive toolbar status, not a modal launch failure.

### 2. Create

New Project opens an autosaved untitled document with focus in the expanded shelf. The person can:

- type a general brief;
- drag files onto the shelf or choose Attach…;
- import an STL/STEP/reference through File > Import…;
- begin from a selected prior artifact using “Use as Starting Point.”

Empty Send is unavailable and its help text explains why. Attachments are represented as named
tokens and survive failed submission. Explicit templates live behind disclosure; they never
silently replace a general brief with a canned example.

### 3. Submit

Command-Return or Send creates exactly one immutable local run record, snapshots the brief and
attachments, and issues exactly one POST. The shelf immediately shows **Submitting…** in the action
location and the Iterations outline receives a selected placeholder row.

Do not clear the draft until the server accepts it. On acceptance, archive the submitted contents
as the run’s input and start a fresh local draft. While one server submission is active, the next
draft remains editable but its Send action says **Run in progress** and explains the one-at-a-time
constraint.

### 4. Work while generating

Collapse the shelf or navigate freely; the Stage, Model Map, and existing artifacts remain usable.
The run row and toolbar status show only API-backed states: Connecting, Submitting, Generating,
Recovering, Finished, or Error. With no server fraction, never show a percentage or fabricated
planning/validation phases.

Offer **Stop Watching** when local polling can be canceled. Its explanation must say the server run
may continue. Do not label it Cancel Run unless a real server cancellation endpoint exists.

### 5. Receive and inspect

If the active run remains selected, replace its placeholder with the real result and load the first
valid STL through Metal using a short crossfade. If the person has navigated elsewhere, do not steal
selection, camera, keyboard focus, or pane visibility; update the run row and show a passive
“Run finished” status action.

Terminal truth is never collapsed into success/failure alone. Display pass result, assumptions,
partial status, refusal, missing geometry, and independently failed resource projections. A partial
or refused run remains inspectable and is not presented as an application error.

### 6. Refine

Selecting a part or editable target exposes typed controls in the Evidence Lens. Editing produces a
local diff such as `Hole diameter 3 mm → 4 mm`; it does not submit immediately. The shelf changes to
**Review Iteration**, lists all edits, and offers Apply Iteration. Applying creates one child run
with explicit parent and generation metadata. The previous model stays visible until the new
artifact is available; comparison mode can overlay both.

“Retry” repeats an identical failed request only after an explicit click. “Revert” creates a new
inverse iteration when the domain can express it; it never pretends to erase a completed remote run.

### 7. Export

Save As uses `NSSavePanel`. Reveal is available only after a local save exists. Download Package
shows byte progress when known and remains cancellable locally. Dragging an artifact to Finder uses
a lazy file promise, so uncached bytes download off the main thread. Finder, Mail, and other apps
receive the original registered format; Quick Look or preview images are additional representations,
not replacements.

## Drag-and-drop contract

Every drag action also has a menu/button/keyboard path. Same-container reordering is a move;
different containers and other apps copy; holding Option at drop forces copy. The operation must be
decided at drop time.

| Source → destination | Result |
| --- | --- |
| Finder files → Stage | Import supported geometry/reference into the current project and select it; never submit. |
| Finder files/text/image → Command Shelf | Add attachment tokens at the insertion point; never submit. |
| Artifact → Stage | Load/select a renderable artifact; unsupported formats offer Quick Look. |
| Artifact/part → Command Shelf | Attach it as explicit context for the next iteration. |
| Outline row → compatible outline location | Move/reorder within the same container; copy/link across containers as labeled by the pointer. |
| Artifact(s) → Finder/Mail | Provide native file promises and the richest cached representations; badge multi-item drags. |
| Project card → Finder | Copy the `.latticeproject` package through the document/file APIs. |

Use a translucent drag image as soon as the movement threshold is crossed. Highlight exactly one
valid destination, show insertion lines for reordering, spring-load collapsed groups and project
windows, and autoscroll only while the pointer remains in the scroll region. Long imports create a
placeholder at the drop location. On rejection, animate back to source and state the reason near
the target. Keep successfully dropped content selected at its destination. Multi-item drops are one
undoable transaction.

Implement file URLs plus `NSFilePromiseReceiver` for incoming promised files and
`NSFilePromiseProvider` for outgoing artifacts. Use typed UTTypes for the project, artifact reference,
STL, STEP, PDF, images, plain text, and file URLs rather than parsing filename strings first.

## Loading and feedback

Feedback belongs beside the object or action it describes:

- Under roughly one perceptual beat: no indicator.
- Unknown wait: native indeterminate progress with a concrete label (`Loading run`, `Downloading
  enclosure.stl`), not a generic spinner.
- Known bytes/items: determinate progress and remaining item count.
- Background refresh: a subtle row/status update; never cover the Stage.
- Drop/import: placeholder row at the final destination.
- Submit: action-local progress plus the Iterations row.

All nontrivial operations expose a state (`queued`, `active`, `succeeded`, `failed`, `canceled`) and
retain their input on failure. Disable only conflicting actions, not entire panes. Important success
needs confirmation only when it is not already visible (for example, an exported package). Status
must be available as text and accessibility announcements; color and animation are supplementary.

## Error contract

Errors are operation objects, not chat messages.

| Failure | Presentation | Recovery |
| --- | --- | --- |
| Empty/invalid brief or edit | Inline beside the field | Focus the field; preserve content. |
| Backend offline | Passive toolbar/status row and disabled Send reason | Reconnect, Change Server…; local work remains usable. |
| Submission rejected/timeout | Failed run row plus expanded shelf detail | Edit and Send Again; never auto-POST. |
| Artifact/report projection unavailable | Error on that artifact/evidence row | Retry that resource; preserve the finished run. |
| Import/parse/Metal failure | Inline Stage or placeholder error | Remove, Replace…, Copy Details. |
| Unexpected irreversible data-loss risk | Native alert with specific consequences | Safe default and explicit destructive role. |

Messages name the failed action, explain why when known, and give one useful next step. Technical
details are selectable/copyable behind disclosure and must be scrubbed of secrets. Never show an
alert merely to report ordinary success, a canceled Open/Save panel, or expected deletion.

## Undo and redo

Use the system `UndoManager`, Edit menu, Command-Z, and Shift-Command-Z. Menu titles predict the
result: Undo Attach Drawing, Undo Move Part, Undo Rename Project, Redo Remove Reference.

Undoable local transactions include draft edits, attachment changes, outline reorder/move/copy,
metadata/target edits before submission, reference import/removal, and project organization. Undo
restores selection and scrolls/focuses the affected item so the result is visible. Coalesce continuous
typing and slider/scrubber changes into logical operations; keep unrelated actions separate.

Remote submission, finished server runs, and exporting bytes are not undoable. Stop Watching is
not undo. Removing a run from a project only removes the local reference and is undoable. Reversing
an applied geometry edit is an explicit new iteration. Never put camera orbit, pane resizing, or
selection changes in the document undo stack.

## Split views, menus, and commands

- Leading pane: default 260 pt, 220–380 pt. Trailing pane: default 340 pt, 300–520 pt. Center Stage:
  minimum 520 pt. Use thin native dividers and keep their hit regions discoverable.
- At narrow widths, collapse Evidence Lens first and Model Map second; never shrink either into an
  unusable sliver. The Command Shelf remains attached to the Stage.
- Pane visibility and widths are user state. A completed run never forcibly opens or resizes a pane.
- Provide toolbar buttons, View menu commands, and shortcuts to reveal each hidden pane. Restore
  the last state on reopen.
- Toolbars contain global navigation/status/actions only. Contextual part/artifact controls live in
  the Evidence Lens or context menu.
- Context menus are short, selection-specific, and consistent. Hide irrelevant commands, use at
  most one submenu level, and also expose every command in the main interface/menu bar.
- The Edit menu uses the responder chain for Undo/Redo, Cut/Copy/Paste, Delete, Select All, and
  custom selection commands. Static error text, IDs, filenames, dimensions, and reports are
  selectable; control labels are not.
- Use one prominent action per temporary context. Destructive actions are never the default Return
  button. Buttons that open another view or panel use an ellipsis.

## Liquid Glass rules

Liquid Glass communicates a temporary control/navigation layer above content. Apply it to the
toolbar/system chrome, compact/expanded Command Shelf, and the small Stage control group. Use
`.buttonStyle(.glassProminent)` only for Send/Apply and `.buttonStyle(.glass)` for adjacent secondary
actions. Use regular interactive glass for the shelf and clear glass only over visually rich Stage
content when contrast remains sufficient.

Do not glass the Metal Stage, outline rows, long transcript, evidence table, every card, or every
button independently. Keep the number of effect containers low. Use semantic system colors and
system typography; do not tint glass to create a theme. Let Increase Contrast, Reduce Transparency,
and Reduce Motion change the native result without a custom override.

The implementation reference is Apple’s current SwiftUI Liquid Glass sample: use one container,
stable effect identities, and purposeful state transitions—not decorative wobble.

## Delete from the current UI

The Swift redesign replaces the existing Rust-authored AppKit shell. Preserve `lattice-core`,
the run truth/retry gates, and `lattice-viewport`; delete or retire these presentation choices:

- the always-visible right “AI Inspector” and its forced terminal auto-expansion;
- the fixed mode pop-up at the top of chat and canned-template prominence;
- the plain `NSTextView` transcript used as a catch-all activity log;
- backend errors, retry diagnostics, and “loaded into viewport” messages in conversation;
- the boxed multiline “Run result” summary;
- the artifact pop-up plus adjacent View / Save As button strip;
- duplicate Fit / Iso / Front / Top / Right controls in both toolbar and floating capsule;
- the toolbar backend sentence that competes with document identity;
- hard-coded frame arithmetic for every inspector control;
- automatic clearing of the brief and attachments before server acceptance;
- the browser hierarchy made from remote API response categories instead of project semantics;
- filename-extension checks as the primary drag type contract;
- the assumption that closing the only window must immediately terminate the app;
- errors that replace useful content or disable unrelated work.

This is a shell replacement, not a reskin. Do not carry the old panel arrangement into SwiftUI and
apply glass to it.

## Acceptance checks

1. A restored project becomes interactive before backend health completes; launch performs no POST.
2. A person can create, submit, monitor, inspect, refine, export, and recover from failure using
   keyboard and VoiceOver without drag and drop.
3. One explicit Send/Apply produces one POST. Retry is always explicit. Stop Watching is honest.
4. Every result preserves pass/partial/refusal/missing-resource truth and the prior model remains
   available during work and failure.
5. Drag/drop supports multiple files, Option-copy, promises, destination feedback, and undo.
6. Edit menu labels identify the actual undo/redo operation and reveal the affected content.
7. Pane widths, visibility, outline state, camera, selection, and draft restore per document.
8. Instruments verifies no network, file parsing, or promised-file write blocks the main thread.
9. Accessibility settings visibly adapt native glass and motion; no meaning relies on color alone.
10. A source scan finds no WebView/web runtime and no custom imitation of Liquid Glass.

## Primary Apple references

- [Applying Liquid Glass to custom views](https://developer.apple.com/documentation/swiftui/applying-liquid-glass-to-custom-views)
- [Landmarks: Building an app with Liquid Glass](https://developer.apple.com/documentation/swiftui/landmarks-building-an-app-with-liquid-glass)
- [Drag and drop](https://developer.apple.com/design/human-interface-guidelines/drag-and-drop)
- [File management](https://developer.apple.com/design/human-interface-guidelines/file-management)
- [Loading](https://developer.apple.com/design/human-interface-guidelines/loading)
- [Undo and redo](https://developer.apple.com/design/human-interface-guidelines/undo-and-redo)
- [Split views](https://developer.apple.com/design/human-interface-guidelines/split-views)
- [Context menus](https://developer.apple.com/design/human-interface-guidelines/context-menus)
- [Edit menus](https://developer.apple.com/design/human-interface-guidelines/edit-menus)
- [Supporting drag and drop through file promises](https://developer.apple.com/documentation/appkit/supporting-drag-and-drop-through-file-promises)

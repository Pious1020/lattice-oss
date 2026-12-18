# Native macOS HIG audit — 2026-07-15

Audit target: the native Rust/AppKit/Metal app produced by commits `6e963d9`,
`1f341cc`, `5b84b44`, and `d77ba3c`, launched against the real local API and a
real generated STL. This is a design audit, not a claim that the functional
pipeline is mocked: the observed viewport, run history, and result data were
live.

## Outcome

The implementation is genuinely native and uses the right architectural
primitives (`NSSplitViewController`, sidebar and inspector items, `NSToolbar`,
standard menus, and direct Metal). It does **not** yet meet the product vision
or Apple's current design guidance. The main problem is hierarchy: controls and
dense black panels dominate the generated CAD content, while Liquid Glass is
treated as styling instead of a restrained navigation layer.

## P0 — correct before visual polish

### 1. Reduce and reorganize the toolbar

Observed: the default toolbar exposes Browser, Fit, Isometric, Front, Top,
Right, Backend, and AI Inspector. A second viewport control group repeats Fit
and the orientation presets.

Why it fails: the toolbar is crowded, commands are duplicated, and backend
implementation status is elevated above the CAD task. Apple's toolbar guidance
calls for a deliberate set of frequent commands organized by leading, center,
and trailing role.

Change:

- keep sidebar toggle and content title leading;
- keep Fit plus one orientation menu in the viewport or center toolbar, not
  both;
- keep inspector toggle trailing;
- move backend details to a diagnostic/settings panel;
- retain every command in the View/Run menus with shortcuts.

Code hotspots:
[native.rs](../../apps/macos/crates/lattice-macos-app/src/native.rs) toolbar
identifiers and item construction near lines 1277–1340; viewport controls near
lines 750–770.

Sources: [Toolbars](https://developer.apple.com/design/human-interface-guidelines/toolbars),
[The menu bar](https://developer.apple.com/design/human-interface-guidelines/the-menu-bar)

### 2. Make the conversation a conversation

Observed: the right pane reads as a debug inspector. It opens with a large
empty transcript, clipped backend prose, and bottom-edge Attach/Send controls.
It doesn't visually distinguish a person's brief, assistant response, honest
run status, and result actions in the friendly chat workflow the product
requires.

Change:

- rename the visible pane to Conversation (technical details can be a result
  disclosure or separate inspector section);
- show a compact welcome, examples, and clearly bounded multi-line composer;
- give user, status, and assistant/result messages distinct semantic layouts;
- represent attachments as removable chips/rows;
- keep View, Export, Refine, Retry, and checks with the finished result;
- show the backend as a small connected/offline state with details on demand.

Code hotspots:
[native.rs](../../apps/macos/crates/lattice-macos-app/src/native.rs) inspector
creation near lines 790–950, backend text near lines 1540–1580, and transcript
state near lines 1670–1760.

Sources: [Generative AI](https://developer.apple.com/design/human-interface-guidelines/generative-ai),
[Feedback](https://developer.apple.com/design/human-interface-guidelines/feedback),
[Writing](https://developer.apple.com/design/human-interface-guidelines/writing)

### 3. Rebuild the project browser's information hierarchy

Observed: a dense, nearly undifferentiated list of historical run names and
finished/error strings fills the leading panel. Long content clips at the edge.
There is no visible search, useful grouping, or strong selected-row hierarchy.

Change:

- use a source-list/outline view grouped into Project, Parts, Exports, and
  Recent Runs;
- display a useful recent subset and search/filter long history;
- use concise primary labels, secondary date/status, system selected-row
  treatment, tooltips, and full accessibility values;
- put raw run IDs, diagnostics, and exhaustive history behind detail or search.

Code hotspots:
[native.rs](../../apps/macos/crates/lattice-macos-app/src/native.rs) browser
construction near lines 659–720.

Sources: [Sidebars](https://developer.apple.com/design/human-interface-guidelines/sidebars),
[Outline views](https://developer.apple.com/design/human-interface-guidelines/outline-views),
[Lists and tables](https://developer.apple.com/design/human-interface-guidelines/lists-and-tables),
[Search fields](https://developer.apple.com/design/human-interface-guidelines/search-fields)

### 4. Establish a useful default viewport state

Observed: a real generated camera-mount plate loaded successfully, but the
initial camera made the flat object appear nearly edge-on and difficult to
understand. The surrounding controls were visually stronger than the model.

Change:

- use a centered, fit isometric camera after the first mesh loads;
- keep grid and shading subordinate but sufficient to communicate depth;
- make browser selection and viewport highlight agree;
- add clear empty, loading, partial, failed-check, and no-mesh states;
- test orbit, pan, zoom, fit, resize, and high-DPI behavior with representative
  small, thin, tall, and multipart models.

Sources: [Pointing devices](https://developer.apple.com/design/human-interface-guidelines/pointing-devices),
[Gestures](https://developer.apple.com/design/human-interface-guidelines/gestures),
[Feedback](https://developer.apple.com/design/human-interface-guidelines/feedback)

## P1 — create the intended native Liquid Glass hierarchy

### 5. Stop using black rounded panels as the primary structure

Observed: both side panes appear as inset, bordered, dark rounded rectangles.
The viewport is a mostly flat gray field, so the clear glass control capsule has
little meaningful background to refract. Nested dark regions make the app feel
like a web dashboard rather than a Mac workspace.

Change:

- let the native split-view roles and window define the three regions;
- extend meaningful viewport/background content beneath the titlebar and any
  supported floating navigation layer;
- use readable regular material for text-heavy panes and clear glass only for
  a compact group over visually rich viewport content;
- remove custom borders and capsules where system containers already establish
  structure;
- validate Reduce Transparency and Increase Contrast before tint choices.

Sources: [Materials](https://developer.apple.com/design/human-interface-guidelines/materials),
[Layout](https://developer.apple.com/design/human-interface-guidelines/layout),
[Boxes](https://developer.apple.com/design/human-interface-guidelines/boxes)

### 6. Fix window identity and adaptive behavior

Observed: the title is always “Lattice.” Dense panes clip before they adapt.
The interface needs a defined collapse policy and better active/inactive state
testing.

Change:

- title the window with selected project/run/artifact context;
- hide inspector first at narrow widths, then allow sidebar collapse;
- save widths and collapsed state, but clamp restored values to the available
  window;
- test key, main, inactive, minimized/restored, full-screen, and multiple-window
  appearances.

Code hotspots:
[native.rs](../../apps/macos/crates/lattice-macos-app/src/native.rs) split items
near lines 561–592, window setup near lines 598–625, and persistence near lines
1420–1440.

Sources: [Windows](https://developer.apple.com/design/human-interface-guidelines/windows),
[Split views](https://developer.apple.com/design/human-interface-guidelines/split-views)

### 7. Put export and files in native Mac workflows

Observed: result artifacts exist and the app can load/export them, but the
default experience doesn't make the completed download/package path obvious.

Change:

- show artifacts inside the result and Project/Exports group;
- use standard save/open panels and correct file filters;
- add Reveal in Finder, Open Recent, drag/drop, and Quick Look where practical;
- make View and Export the primary finished-result actions, not raw endpoint or
  path information.

Sources: [File management](https://developer.apple.com/design/human-interface-guidelines/file-management),
[Drag and drop](https://developer.apple.com/design/human-interface-guidelines/drag-and-drop)

## P1 — accessibility and truthfulness

### 8. Complete keyboard and VoiceOver behavior

Observed: menus and several shortcuts exist, and controls have some
accessibility labels. The composed custom interface still needs an end-to-end
keyboard and VoiceOver audit, especially transcript roles, result quality,
attachments, run selection, and the Metal viewport.

Change:

- test Full Keyboard Access through every visible control and pane;
- define logical tab/key-view order and preserve focus across asynchronous
  updates;
- announce run-state changes without stealing focus;
- expose the viewport's current model and selected part as accessible content;
- provide keyboard/menu alternatives to all viewport gestures;
- test larger text, Reduce Motion, Reduce Transparency, and Increase Contrast.

Sources: [Accessibility](https://developer.apple.com/design/human-interface-guidelines/accessibility),
[VoiceOver](https://developer.apple.com/design/human-interface-guidelines/voiceover),
[Keyboards](https://developer.apple.com/design/human-interface-guidelines/keyboards)

### 9. Keep progress and model behavior honest

Observed: the app correctly avoids fake streaming and does not submit at
launch. This is a strong base. Some visible backend/process prose is too
technical, and completion needs a clearer distinction among finished, passed,
partial, refused, and failed checks.

Change:

- keep launch token-free and require explicit Send/Retry;
- display only API-backed status and determinate progress;
- use concise inline status, with technical diagnostics on demand;
- state partial/refusal/check failure in text and offer a specific recovery;
- explain server processing and attachment sharing at the appropriate moment.

Sources: [Generative AI](https://developer.apple.com/design/human-interface-guidelines/generative-ai),
[Loading](https://developer.apple.com/design/human-interface-guidelines/loading),
[Privacy](https://developer.apple.com/design/human-interface-guidelines/privacy)

## Ordered implementation slices

Each slice should be independently buildable and reviewable.

1. **Toolbar/window cleanup:** correct title, three-item toolbar strategy,
   orientation menu, remove duplicates/backend item, define narrow-window
   collapse behavior.
2. **Native pane surfaces:** remove boxed pane styling, adopt correct system
   material/background extension, normalize metrics, and verify Light/Dark plus
   accessibility appearances.
3. **Browser redesign:** outline/source-list groups, selection, search, concise
   metadata, and context menus.
4. **Conversation redesign:** semantic messages, real composer, attachments,
   honest progress/result cards, and expansion behavior.
5. **Artifact workflow:** View/Export/Reveal, standard panels, package download,
   and browser/result synchronization.
6. **Viewport UX:** camera defaults, selection, pointer shapes, shortcuts,
   empty/error states, and representative geometry test set.
7. **Accessibility pass:** keyboard order, VoiceOver, text scaling, contrast,
   Reduce Motion, Reduce Transparency, and Increase Contrast.
8. **Lifecycle hardening:** verify normal quit reliably stops only the owned API
   child and never consumes tokens without explicit user action.

## Acceptance evidence for the next review

- One screenshot each at the default and minimum window size in Light and Dark
  appearances.
- A short screen recording showing pane collapse/restore, prompt submission,
  honest progress, completed result, artifact load, and export.
- VoiceOver transcript for the primary happy path and one failed/partial run.
- Full Keyboard Access checklist for every command and viewport alternative.
- Reduce Transparency, Increase Contrast, and Reduce Motion screenshots/tests.
- Proof that idle launch and browsing make no model request.
- Proof that ordinary app quit leaves no app-owned backend process listening.

# Lattice macOS design reference

Reviewed 2026-07-15 against Apple's live HIG. This document translates the
guidance into requirements for Lattice's native AppKit and Metal app. It is an
original summary; follow the linked Apple page when a detail is ambiguous.

## Product sentence

Lattice is a native Mac workspace where a person describes a CAD object,
watches an honest AI-backed generation run, inspects the resulting assembly in
a Metal viewport, and exports the files.

Every visible element must help with one of those four actions. The STL/STEP
content is the subject; the browser, toolbar, and conversation are supporting
navigation and controls.

## 1. Design principles

Source: [Design principles](https://developer.apple.com/design/human-interface-guidelines/design-principles),
[Designing for macOS](https://developer.apple.com/design/human-interface-guidelines/designing-for-macos)

- **Purpose.** Start from the CAD workflow, not the desire to display glass.
  Remove controls or decoration that don't advance browsing, prompting,
  inspecting, or exporting.
- **Agency.** Let people resize and hide both side panes, edit and retry a
  prompt, cancel local polling, reconnect to a known run, undo reversible
  actions, and choose which artifact to load or export.
- **Responsibility.** Never imply that a model is human, that uncertain output
  is correct, or that a run is progressing through a stage the API doesn't
  report. Protect local files and explain server use.
- **Familiarity.** Use AppKit windows, split views, sidebars, outline views,
  menus, toolbars, panels, sheets, focus rings, selection states, and standard
  shortcuts as Mac users already know them.
- **Flexibility.** Work from the minimum supported window size through a large
  display. Support pointer, trackpad, keyboard-only, VoiceOver, Light and Dark
  appearances, and system accessibility settings.
- **Simplicity.** Present the primary next action clearly. Move infrequent
  diagnostics and view presets into menus instead of exposing everything at
  once.
- **Craft and delight.** Precise alignment, a useful default camera, responsive
  selection, honest progress, and smooth pane transitions create delight.
  Glass by itself does not.

## 2. Hierarchy and window anatomy

Sources: [Layout](https://developer.apple.com/design/human-interface-guidelines/layout),
[Windows](https://developer.apple.com/design/human-interface-guidelines/windows),
[Split views](https://developer.apple.com/design/human-interface-guidelines/split-views)

Use one standard resizable document-style window with three native split-view
roles:

```text
┌──────────────────────────────── unified titlebar / toolbar ────────────────────────────────┐
│ [sidebar]  Run or document title                   primary tools     [search] [inspector] │
├──────────────┬──────────────────────────────────────────────┬──────────────────────────────┤
│ Project      │                                              │ Conversation                 │
│ sidebar      │             Metal CAD viewport               │ and result inspector         │
│              │                                              │                              │
│ Files        │                                              │                              │
│ Recent runs  │                                              │                              │
│              │                                              │                              │
├──────────────┴──────────────────────────────────────────────┴──────────────────────────────┤
│ Optional transient status belongs near the affected content, not in a permanent footer.  │
└────────────────────────────────────────────────────────────────────────────────────────────┘
```

- Keep the viewport visually dominant at the default window size.
- Use `NSSplitViewController` with sidebar and inspector `NSSplitViewItem`
  roles. Preserve user-chosen widths and collapsed state.
- Use a thin system divider and a generous practical drag target. Don't draw
  rounded bordered cards around the three primary panes.
- Provide toolbar toggles, View menu commands, and shortcuts for both side
  panes. A hidden pane must remain discoverable.
- Change the window title to the selected project, artifact, or run summary.
  The app name belongs in the app menu and About panel, not as the content
  title.
- Adapt at narrow widths: hide the inspector first, then allow the sidebar to
  collapse. Never compress either pane until text and controls clip.
- On ordinary quit, stop only the backend process the app owns. Never terminate
  a backend that existed before launch.

## 3. Liquid Glass and materials

Sources: [Materials](https://developer.apple.com/design/human-interface-guidelines/materials),
[Color](https://developer.apple.com/design/human-interface-guidelines/color),
[Accessibility](https://developer.apple.com/design/human-interface-guidelines/accessibility)

Liquid Glass is the functional layer for navigation and controls. The CAD
model, transcript, lists, and artifact details are content and use the content
layer. This yields the following rules:

- Prefer standard AppKit components so the current macOS release supplies the
  correct glass appearance, hover, focus, active/inactive, and accessibility
  adaptations automatically.
- Extend viewport/background content beneath the unified titlebar and floating
  navigation where AppKit supports it. On the current SDK, use the native
  background-extension behavior instead of painting an imitation.
- A sidebar or text-heavy inspector needs a readable regular material. Reserve
  the clearest glass for a small control group floating over visually rich
  viewport content.
- Don't put clear glass over a flat gray or black fill; it has nothing useful
  to refract and loses contrast. Don't wrap every section or button in another
  translucent rounded rectangle.
- Keep most glass neutral. Use the app accent or semantic status color only for
  selection, the primary action, success, warning, or failure.
- Let system semantic colors respond to appearance and window activation.
  Never hardcode a collection of near-black backgrounds as the sole Dark Mode
  implementation.
- Verify Reduce Transparency and Increase Contrast. The hierarchy and all
  boundaries must remain understandable when translucency disappears.

## 4. Project browser and files

Sources: [Sidebars](https://developer.apple.com/design/human-interface-guidelines/sidebars),
[Outline views](https://developer.apple.com/design/human-interface-guidelines/outline-views),
[Lists and tables](https://developer.apple.com/design/human-interface-guidelines/lists-and-tables),
[File management](https://developer.apple.com/design/human-interface-guidelines/file-management),
[Search fields](https://developer.apple.com/design/human-interface-guidelines/search-fields)

The leading pane is a navigation sidebar, not a miniature Finder replacement
and not an unbounded debug log.

- Use an `NSOutlineView`/source-list presentation with at most two visible
  hierarchy levels: project sections, then items.
- Suggested top-level groups are **Project**, **Parts**, **Exports**, and
  **Recent Runs**. Allow disclosure of a group and keep its state.
- Use a clear selected-row treatment and concise primary labels. Put a short
  semantic status or date in secondary text; show the full run identifier and
  diagnostics in a detail view or contextual menu.
- Show only a useful recent subset by default. Add a search field at the top
  when history is long, filtering as the person types.
- Truncate long names in the middle when preserving both filename and extension
  matters. Supply the full value through a tooltip and accessibility value.
- Use standard open and save panels for importing or exporting. Use Finder,
  Quick Look, Reveal in Finder, Open Recent, and the File menu where applicable.
- Support drag-and-drop of accepted CAD/reference files, while keeping Open and
  Attach commands as keyboard-accessible alternatives.
- After a run finishes, group downloadable artifacts by meaning: model files,
  drawings/reports, and package. Avoid exposing internal paths or raw API
  object structure as the primary interface.

## 5. Viewport

Sources: [Pointing devices](https://developer.apple.com/design/human-interface-guidelines/pointing-devices),
[Gestures](https://developer.apple.com/design/human-interface-guidelines/gestures),
[Focus and selection](https://developer.apple.com/design/human-interface-guidelines/focus-and-selection),
[Feedback](https://developer.apple.com/design/human-interface-guidelines/feedback)

The viewport remains direct Metal, not WebGL. Its interaction must still follow
Mac conventions.

- Load a finished model using a readable isometric, centered, fit-to-view
  camera. Refit when the first mesh arrives; don't make a plate appear as an
  unexplained edge-on line.
- Primary drag orbits, secondary drag or a documented modifier pans, scroll or
  pinch zooms, and double-click or `F` fits. Don't override systemwide trackpad
  gestures.
- Use standard pointer shapes for orbit, pan, selection, resizing, and invalid
  drops. Preserve the normal arrow over ordinary controls.
- Selection must be immediate and visible in both viewport and browser. Keep
  focus distinct from selection and rely on system focus rings for controls.
- Put a compact view-control group over the viewport only when it remains
  unobtrusive. Fit can be a direct button; orientation presets belong in one
  menu or segmented control, not duplicated as many toolbar buttons.
- Include View-menu equivalents and shortcuts for all important camera actions.
  Tooltips name each symbol and state its shortcut.
- Provide a meaningful empty state: what will appear, how to open an STL, and
  that generation begins only after Send.
- Full screen hides supporting chrome where appropriate but always offers a
  visible/keyboard path back.

## 6. Toolbar, menu bar, and commands

Sources: [Toolbars](https://developer.apple.com/design/human-interface-guidelines/toolbars),
[The menu bar](https://developer.apple.com/design/human-interface-guidelines/the-menu-bar),
[Menus](https://developer.apple.com/design/human-interface-guidelines/menus),
[Keyboards](https://developer.apple.com/design/human-interface-guidelines/keyboards),
[SF Symbols](https://developer.apple.com/design/human-interface-guidelines/sf-symbols)

- The toolbar is a deliberate set of frequent actions, not a display of every
  available command. At default width, avoid overflow and repeated concepts.
- Leading: sidebar toggle and useful window title. Center: at most the most
  common viewport actions. Trailing: optional search and inspector toggle.
- Keep orientation presets, backend diagnostics, and infrequent operations in
  menus or contextual UI. Toolbar customization is appropriate once the
  command set is stable.
- Every toolbar command also appears in a logically named menu. Use standard
  File, Edit, View, Window, and Help organization, standard wording, and
  standard shortcuts.
- Never repurpose familiar shortcuts. Command is the primary modifier; add
  custom shortcuts only for frequent, app-specific actions.
- Prefer SF Symbols and system images. A symbol-only control needs a tooltip
  and an accessibility label; a label should describe the action, not the icon.
- Menus show unavailable commands disabled instead of silently removing them
  when persistence helps people learn the interface.

Recommended command surface:

| Command | Primary surface | Alternate surface |
| --- | --- | --- |
| New/Open/Import/Export | File menu and panels | Context menu where relevant |
| Send brief | Conversation composer | Command-Return and File/Run menu |
| Cancel local wait | Conversation progress card | Run menu |
| Retry/refine | Result card | Run menu |
| Toggle project browser | Toolbar | View menu and shortcut |
| Toggle conversation | Toolbar | View menu and shortcut |
| Fit model | Viewport button | View menu and `F` |
| Camera orientation | One viewport menu | View menu and number shortcuts |
| Backend details | Settings/diagnostic panel | Help menu diagnostic command |

## 7. Conversation and generative AI

Sources: [Generative AI](https://developer.apple.com/design/human-interface-guidelines/generative-ai),
[Machine learning](https://developer.apple.com/design/human-interface-guidelines/machine-learning),
[Privacy](https://developer.apple.com/design/human-interface-guidelines/privacy),
[Writing](https://developer.apple.com/design/human-interface-guidelines/writing)

The trailing pane is a conversation first and a technical inspector second.

- Identify model-generated content and explain that a brief may be processed
  by a server. State what attachments are sent; request the minimum data.
- The initial state contains a short invitation, two or three useful example
  briefs, and the composer. Don't fill the transcript with internal startup
  messages.
- Render distinct user messages, honest system status, and assistant/result
  responses. Use alignment, spacing, typography, and restrained material—not
  loud chat-bubble colors—to establish roles.
- Keep the composer visible at the bottom of the pane with a real multi-line
  text view, attachment affordance, attachment chips, and a clear primary Send
  control. Command-Return sends; Return inserts a newline unless the app clearly
  teaches another convention.
- After Send, preserve the submitted text, show an API-backed state, and allow
  local cancellation without claiming the server run was cancelled.
- During generation, state specifically what is known. Use real determinate
  progress only when the backend supplies a fraction; otherwise use an
  indeterminate indicator plus the current authoritative status.
- Permit the person to keep using the viewport/browser while generation runs.
  Expand the inspector only when new information needs room and don't steal
  keyboard focus.
- On completion, show a result summary, checks, assumptions, parts, artifacts,
  and clear actions: View, Reveal/Export, Refine, Retry. A partial result or
  failed check must remain visibly distinct from success.
- Help with a refusal or bad request: say what could not be done and offer a
  concrete way to revise. Don't present fabricated geometry or progress.
- Provide undo/retry or an equivalent escape from model mistakes. Important or
  destructive downstream operations require confirmation.
- Feedback controls can be lightweight, but they must explain whether feedback
  or conversation data leaves the Mac.

## 8. Loading, status, errors, and modality

Sources: [Loading](https://developer.apple.com/design/human-interface-guidelines/loading),
[Progress indicators](https://developer.apple.com/design/human-interface-guidelines/progress-indicators),
[Feedback](https://developer.apple.com/design/human-interface-guidelines/feedback),
[Modality](https://developer.apple.com/design/human-interface-guidelines/modality),
[Alerts](https://developer.apple.com/design/human-interface-guidelines/alerts)

- Display useful content as soon as it exists. Use a purposeful placeholder
  rather than a large unexplained empty region.
- Put status near the run, artifact, or action it describes. A small semantic
  status chip is better than a permanent sentence containing process IDs.
- Use an alert only when information is critical and requires an immediate
  decision, especially possible data loss. Routine network/backend errors stay
  inline and include Retry or Settings/Details as appropriate.
- Use one modal at a time, keep its task narrow, preserve the underlying
  context, and provide explicit completion and cancellation.
- Never invent percentage progress. Never show an endless spinner after a
  terminal error. Completed status must be confirmed in text, not color alone.

## 9. Typography, color, spacing, and motion

Sources: [Typography](https://developer.apple.com/design/human-interface-guidelines/typography),
[Dark Mode](https://developer.apple.com/design/human-interface-guidelines/dark-mode),
[Motion](https://developer.apple.com/design/human-interface-guidelines/motion),
[Inclusion](https://developer.apple.com/design/human-interface-guidelines/inclusion)

- Use San Francisco through system text styles and semantic text colors. The
  Mac default is 13 pt and the practical minimum is 10 pt; secondary text must
  remain readable rather than merely smaller and dimmer.
- Use consistent spacing tokens based on native control metrics. Align labels,
  fields, list rows, and pane edges; don't compensate with nested boxes.
- Meet at least 4.5:1 contrast for normal text and 3:1 for large/bold text. Aim
  higher for custom colors and text over variable material.
- Use red, orange, green, and accent color semantically and with a text/symbol
  cue. Don't communicate run state by color alone.
- Motion explains a relationship: a pane reveals from its edge, a selected
  artifact becomes the viewport model, and a result card appears in the
  conversation. Avoid decorative parallax, animated blur, or continuous motion.
- With Reduce Motion, substitute a short fade or no animation. Never block
  interaction until a decorative transition finishes.
- Write in concise, direct, respectful language. Use verbs for buttons and
  explain errors without blaming the person.

## 10. Accessibility acceptance criteria

Sources: [Accessibility](https://developer.apple.com/design/human-interface-guidelines/accessibility),
[VoiceOver](https://developer.apple.com/design/human-interface-guidelines/voiceover),
[Keyboards](https://developer.apple.com/design/human-interface-guidelines/keyboards)

Before calling the interface complete:

- Every interactive element is reachable and operable with Full Keyboard
  Access; tab order follows visual reading order.
- VoiceOver announces pane landmarks, row selection, run state, progress,
  attached files, result quality, and button purpose without exposing raw
  implementation details.
- Custom Metal content has an accessibility description, selected-object
  summary, and keyboard/menu alternatives for camera operations.
- Normal Mac controls target 28 by 28 points where practical and never go below
  20 by 20 points. Related controls have enough separation for accurate clicks.
- Text can be increased without clipping essential labels or controls.
- Light, Dark, active, inactive, Increase Contrast, Reduce Transparency, and
  Reduce Motion appearances all remain legible and understandable.
- State never depends on color, sound, motion, hover, or a gesture alone.

## 11. Definition of done for the visual redesign

- The default window reads immediately as project browser, CAD workspace, and
  AI conversation—with the viewport dominant.
- Standard AppKit supplies the window, panes, toolbar, controls, menus, focus,
  selection, and materials; Metal supplies only the model viewport.
- Glass appears as a restrained functional layer with content visible beneath
  it and degrades correctly under accessibility settings.
- The toolbar has no duplicate camera controls and no process diagnostics.
- The browser is searchable, hierarchical, selectable, and unclipped.
- The conversation has clear message roles, composer, truthful progress,
  result actions, and artifact export.
- Resize, pane collapse, full screen, keyboard-only, VoiceOver, Light/Dark, and
  accessibility appearance tests pass.
- Launch performs no model call. Only explicit Send or Retry can create a run
  and consume model tokens.

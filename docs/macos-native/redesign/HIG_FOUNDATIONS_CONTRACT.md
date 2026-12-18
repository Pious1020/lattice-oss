# Lattice native macOS redesign: HIG foundations contract

Status: visual-system contract for the ground-up redesign. This is not a skin for the current shell.

Basis: the owner-supplied HIG snapshot (reviewed in full through line 5635), the current `apps/macos` AppKit/Metal implementation, and Apple's current native design and API examples as of 2026-07-15. The language below is an original product specification, not copied HIG text.

## Product thesis

**The object is the hero. Intent is the input. Evidence is the proof. AI is plumbing.**

Lattice must feel like a calm, exact Mac engineering instrument that happens to generate designs, not an AI chat client with a 3D preview attached. Its emotional target is _controlled momentum_: immediate spatial comprehension, visible engineering truth, and confidence that every change is reversible and inspectable.

The redesign has four visible nouns:

1. **Design** — the immutable design state and its assembly structure.
2. **Version** — a user-created change to that state, never a raw backend “run.”
3. **Model** — the native Metal rendering of the selected version.
4. **Evidence** — requirements, measurements, checks, assumptions, and exports.

“Prompt,” “agent,” “backend,” “AI inspector,” and raw run IDs are diagnostic language. They do not define the primary interface.

## Native ownership boundary

The new shell is a SwiftUI macOS app with selective AppKit integration:

- **SwiftUI owns presentation:** scenes, window restoration, `NavigationSplitView`, toolbar and commands, inspector, forms, text, focus, accessibility environments, sheets, popovers, native control styles, and Liquid Glass.
- **AppKit is the precision adapter:** the existing native Metal view, open/save panels, Quick Look, responder-chain integration, and any macOS-only window behavior SwiftUI cannot express cleanly.
- **Rust remains the product core:** API client, backend lifecycle, run coordination, submission truth, artifact validation, STL parsing, camera/scene logic, and domain models.
- Embed the Rust-owned native `NSView`/`MTKView` using `NSViewRepresentable`. Cross the Swift/Rust boundary with typed commands and immutable snapshots/events. No AppKit or SwiftUI object crosses into Rust core state.
- No WebView, HTML, CSS, JavaScript, TypeScript, browser canvas, WebGL, or visual imitation of native glass is permitted anywhere.

Do not maintain two competing UI trees. SwiftUI becomes the composition root; the existing Rust `native.rs` view construction is retired after feature parity, while `lattice-core` and `lattice-viewport` remain authoritative.

## Radical window anatomy

```text
Window
├── native unified toolbar: project identity · versions · view · export
└── native navigation split view
    ├── Design Map sidebar: Design / Objects / Versions / Exports
    ├── Model Stage: edge-to-edge Metal viewport + top Intent Bar accessory
    └── contextual inspector: Properties or Evidence (hidden until useful)
```

This is intentionally not a permanent three-column dashboard.

- The **Model Stage** opens dominant and remains at least 60% of the default window width.
- The **Design Map** is visible for an existing project and collapsible. It is the stable place hierarchy, not a history dump.
- The **inspector is contextual and hidden by default** on first launch, narrow windows, and unselected canvas states. Selecting a part opens Properties; selecting a completed version or check opens Evidence.
- The **Intent Bar** is a top-aligned split-item accessory over the Model Stage, never a critical bottom-edge control. It reads “Describe a design” for a new document and “Describe a change” for an existing version. It can expand in place to show attachments and structured requirements.
- Full screen is an explicit Model Focus action. It hides navigation without changing the document or starting work, retains a visible native exit affordance, and always has a menu/keyboard escape.

### Window metrics and adaptation

- Default content size: approximately 1480 × 920 pt. Practical minimum: 860 × 620 pt.
- Sidebar: 240 pt default, 220–300 pt user range. Inspector: 340 pt default, 300–440 pt user range.
- At less than 1120 pt, collapse the inspector. At less than 920 pt, collapse the sidebar. Never squeeze either pane until labels or controls clip.
- Persist frame, pane visibility, pane width, selected version, and viewport camera per document. Clamp restored geometry to the current display and safe area.
- Treat external displays, full screen, window tiling, inactive windows, and camera-housing safe areas as normal states, not exceptions.
- Use SwiftUI layout and AppKit safe-area/layout guides. Delete absolute `setFrame`-driven primary layout.

## Information architecture

### Design Map

Use a native source-list hierarchy with at most two visible levels:

- **Design** — requirements summary and current version.
- **Objects** — parts, interfaces, mates, and fasteners. Symbols and indentation communicate type and parentage.
- **Versions** — concise user-readable change names, state badge, time, and parent relationship. Raw run IDs live in Copy Diagnostics.
- **Exports** — STEP, STL, reports, and packages registered for the selected version.

Do not mix local files, runs, parts, artifacts, checks, and reports into one recursive tree. Add native search when a group exceeds 20 items. Selection, context menus, drag/drop, Quick Look, Reveal in Finder, and standard file panels follow Mac conventions.

### Model Stage

The Metal viewport is the content plane and the app's strongest visual area:

- Fit a newly loaded object to a comprehensible three-quarter view. Thin planar parts must not open edge-on.
- Use a quiet semantic window background, restrained ground plane, physically coherent key/fill/rim lighting, and crisp antialiasing. The render must remain legible in Light, Dark, increased-contrast, and inactive-window states.
- A selected object gets both a silhouette/edge treatment and an accessible label; accent color alone is insufficient.
- Empty, loading, partial, failed, and “no viewable geometry” states are native content states on the stage. Never draw a placeholder mesh.
- Orbit, pan, zoom, fit, selection, and standard views have pointer/trackpad behavior plus menu and keyboard equivalents. Hide orientation commands in one View menu rather than presenting five persistent buttons.
- Keep rendering demand-driven when idle. Motion and lighting must not continue merely to make the stage seem alive.

### Intent Bar

The Intent Bar replaces the chat composer and transcript as the creation model:

- New design: **“Describe a design”** → primary action **“Create Design.”**
- Existing design: **“Describe a change”** → primary action **“Create Version.”**
- A disclosure expands attachments, starting points, and extracted requirements. Electronics enclosure and adapter plate become optional starting points in New Design, not a permanent mode picker.
- Submission immediately collapses the editor to a compact, truthful status. The viewport remains interactive. No fake typing, token stream, or invented phases.
- Completion preserves the prior version and offers Compare, Inspect Evidence, Export, and Refine. Destructive replacement is never the default.
- The system keeps the last submitted intent associated with its version; it does not render the entire interaction history as chat bubbles.

### Contextual inspector

The inspector has two semantic modes, selected by context rather than an always-visible app tab:

- **Properties:** selected part identity, key dimensions, material/process, interfaces, mates, and editable parameters that the current API truly supports.
- **Evidence:** requirement coverage, measured checks, pass/warning/fail/refusal/partial states, assumptions, artifacts, and version lineage.

Group information with native sections and disclosure, not boxed cards inside boxed glass. Put the recommended recovery beside a failed check. Manufacturing disclosure appears with generated evidence and again at export preflight; it is not a permanent banner consuming every state.

## Real Liquid Glass contract

Liquid Glass is the top functional layer. It is never the background theme.

1. Adopt standard SwiftUI/AppKit structures first so the system owns glass, hover, focus, active/inactive appearance, morphing, and accessibility adaptation: toolbar, sidebar, inspector, controls, menus, popovers, and sheets.
2. The Metal viewport, model, outline content, property values, evidence, and reports are **content**. They do not receive `.glassEffect()` or `NSGlassEffectView` wrappers.
3. Use one custom **regular** glass surface for the expanded Intent Bar because it contains text. The compact bar may use the system glass button/field treatment. Clear glass is forbidden for text-heavy components.
4. Use clear glass only if a future icon-only viewport control floats above visually rich rendered geometry and passes contrast testing. A flat gray canvas is not a justification for clear glass.
5. Never tint navigation glass for branding. Only the one primary action may use system prominent glass/accent treatment. Status color belongs to a symbol and label, not stained panes.
6. When adjacent custom glass elements truly need fluid merging, put them in one `GlassEffectContainer`/`NSGlassEffectContainerView`. Do not create a container per button.
7. Use one consistent scroll-edge effect per pane where pinned functional UI overlaps scrollable content. Prefer the Mac-appropriate hard edge for pinned interactive text; never stack soft and hard effects.
8. Apply background extension only to meaningful Stage imagery or viewport atmosphere that should continue beneath navigation. Never extend text, forms, grids, or technical diagrams merely to showcase blur.
9. Derive custom curvature from system/concentric container geometry. Remove arbitrary 18 pt capsules, repeated rounded cards, borders, faux highlights, gradients, and shadows that compete with the material.

This matches Apple's documented distinction between functional glass and content, and follows the native adoption strategy demonstrated in [Adopting Liquid Glass](https://developer.apple.com/documentation/TechnologyOverviews/adopting-liquid-glass), [Build an AppKit app with the new design](https://developer.apple.com/videos/play/wwdc2025/310/), and the [Landmarks Liquid Glass sample](https://developer.apple.com/documentation/swiftui/landmarks-building-an-app-with-liquid-glass).

## Typography contract

Use San Francisco through semantic system APIs; never bundle it and never fake its tracking. Use SF Mono only for measured values, coordinates, hashes, and identifiers.

| Role | macOS style | Target metrics | Use |
| --- | --- | --- | --- |
| Project identity | Title 1, bold | 22/26 pt | Window/start-view identity only |
| Context title | Title 2, bold | 17/22 pt | Selected object or version |
| Section | Headline | 13/16 pt bold | Properties and Evidence sections |
| Body/control | Body | 13/16 pt regular | Intent, labels, explanations |
| Secondary | Subheadline | 11/14 pt regular | Version metadata, qualifiers |
| Caption | Caption 1/2 | 10/13 pt | Timestamps and noncritical provenance |
| Measurement | SF Mono, medium | 11/14 pt | `24.00 mm`, coordinates, hashes |

- Never go below 10 pt. Avoid light, thin, and ultralight weights.
- Use sentence case. Do not uppercase section headers or add custom letter spacing.
- Hierarchy comes from semantic size, weight, color, alignment, and space—in that order. Limit each view to three simultaneous text emphases.
- Align labels and values to a shared leading grid; right-align numeric columns on decimal/unit boundaries. Keep units visible and nonambiguous.
- Permit wrapping and vertical reflow before truncation. A larger text preference converts horizontal label/value rows to stacked rows and reduces columns before clipping.
- SF Symbols inherit adjacent text size and weight. Interface glyphs do not use emoji, hand-built Unicode icons, or text inside images.

## Color and symbol contract

- Use semantic colors (`primary`/`secondary`, label colors, separators, control background, selected content, and `controlAccentColor`) rather than stored RGB values.
- Resolve semantic AppKit colors into the Metal color space whenever appearance, contrast, or window activation changes. Do not give the renderer a separate hardcoded “web dark mode.”
- Default geometry is neutral and subdued. Multipart differentiation may use a small dynamic P3 asset palette, but selection, part identity, and check results must also have outline, symbol, and text cues.
- Success = `checkmark.circle.fill` + “Passed”; warning/partial = `exclamationmark.triangle.fill` + exact qualifier; failure = `xmark.octagon.fill` + recovery; active generation = `gearshape.2`/progress indicator + “Generating.” Color is reinforcement only.
- Use monochrome or hierarchical SF Symbols for navigation. Reserve multicolor for intrinsically semantic status. Match symbol weight to text.
- Use the person's Mac accent choice. Lattice has no mandatory blue/green chrome and no colored glass wash.
- Every custom color must have Light, Dark, increased-contrast Light, and increased-contrast Dark variants and be tested in sRGB and Display P3.

## Spacing, shape, and density

- Base spacing scale: 4, 8, 12, 16, 24, 32 pt. Use 16 pt content margins and 8–12 pt related-item spacing unless a native component supplies its own metrics.
- System controls keep native macOS sizes and spacing. Do not force every row to 28 pt or every button into the same capsule.
- Prefer negative space and alignment over divider proliferation. Use a separator only when proximity and headings cannot communicate the group.
- Custom shapes must be concentric with their container using system APIs such as `ConcentricRectangle`; there is no universal Lattice corner radius.
- Keep information density professional, not sparse. “Simple” means the next action and hierarchy are obvious, not that engineering facts are hidden.

## Motion contract

Motion explains state or preserves spatial context. It never performs branding.

- Let system components animate pane collapse, toolbar grouping, popovers, sheets, focus, and glass interaction.
- Intent Bar focus may expand in place; it must remain interruptible and return focus to the field when reversed.
- Version completion uses a brief crossfade into the new model and then offers a user-controlled Compare lens. Never auto-spin the model, fly the camera, celebrate with particles, or replay an animation on selection.
- Object selection uses a short highlight interpolation; version comparison follows the scrubber or direct manipulation 1:1.
- An SF Symbol may pulse only while the API reports an active run. Do not animate idle status or loop decorative symbols.
- Under Reduce Motion, replace morphs, camera interpolation, spring/scale, parallax, and pulsing with an immediate state change or short opacity crossfade. Never delay interaction until an animation completes.
- Pause nonessential animation and high-rate Metal drawing in inactive, occluded, or reduced-motion states.

Apple's current motion and material behavior is summarized in [Meet Liquid Glass](https://developer.apple.com/videos/play/wwdc2025/219/) and exposed through native system components; custom timing should be the exception.

## Accessibility-adaptive behavior

The interface must remain coherent when its signature visual effects disappear.

| Setting/context | Required adaptation |
| --- | --- |
| Reduce Transparency | Native glass resolves to the system's more opaque treatment; custom Stage overlays gain a semantic opaque backing and separator. No information may depend on refraction. |
| Increase Contrast | Strengthen separators, focus/selection silhouette, check glyphs, and text contrast. Remove low-contrast tertiary metadata if it cannot be made legible. |
| Differentiate Without Color | Add shape, symbol, label, row state, and viewport outline for every selection and status. |
| Reduce Motion | Apply the motion rules above and retain immediate keyboard/pointer response. |
| VoiceOver | Expose project/version hierarchy, current model, selected part, bounds/dimensions, run state, check summary, and every viewport action. Announce status changes without moving focus. |
| Full Keyboard Access | Show native focus rings. Every visible action and every gesture has a command/menu equivalent; no hover-only disclosure. |
| Larger app text | Reflow inspector rows, wrap evidence, reduce columns, and keep the Model Stage usable. Do not scale technical identifiers ahead of primary content. |
| Inactive window | Use system unemphasized selection and pause animated status; selected object remains identifiable. |

Observe `NSWorkspace` accessibility display options and its change notification for custom Metal/overlay behavior. Standard SwiftUI/AppKit controls must remain standard so the system adapts them automatically. Apple's [`NSWorkspace` accessibility properties](https://developer.apple.com/documentation/appkit/nsworkspace) are the source of truth.

## Writing and naming

Lattice speaks with quiet engineering precision: direct, concise, factual, and never anthropomorphic.

- Prefer verbs: Create Design, Create Version, Compare, Inspect Evidence, Export, Reveal in Finder.
- Replace “Send,” “Retry Run,” and “AI Inspector” with task language. “Try Again” is allowed only when it repeats the exact prior request and says so.
- Errors state what happened and the next available recovery: “No STL was produced. Inspect the refusal or export the report.”
- Empty states always include a useful next step. Avoid “Oops,” celebratory copy, fake confidence, and “we.”
- Never imply that Finished means Passed. Always preserve partial, refusal, missing-artifact, and failed-check qualifiers in text.
- Show the AI/manufacturing disclosure contextually when intent is submitted, evidence is reviewed, and an export is prepared. Do not turn implementation disclosure into the app's brand.

## App icon and brand expression

Create the macOS 1024 × 1024 icon in Icon Composer from vector layers:

- opaque neutral-to-indigo background layer;
- three crisp, overlapping structural planes that form a recognizable lattice joint;
- one translucent foreground plane for depth, with no baked blur, shadow, highlight, bevel, or gloss;
- no letter “L,” words, UI screenshot, Apple hardware, or tiny grid detail.

Keep the same structural silhouette across default, dark, clear, and tinted variants. Let the system mask the square source, provide refraction/specular response, and generate environmental behavior. The icon is the only recurring logo; do not place it in the toolbar, sidebar, start view, or launch experience.

## What is discarded from the current shell

The following are redesign requirements, not optional polish:

- Delete the wall-to-wall `NSGlassEffectView` roots around browser and inspector content. Native sidebar/inspector roles own their material.
- Delete the permanent AI chat transcript and `AI Inspector` concept. Replace them with Intent Bar, Versions, Properties, and Evidence.
- Delete the permanent mode popup (`AI Generated`, `Electronics Enclosure`, `Adapter Plate`). Move the latter two into optional New Design starting points.
- Delete the recursive “Local Files / Generated Runs / Parts / Artifacts / Checks / Report” debug tree. Replace it with the Design Map.
- Delete backend health from the main toolbar and inspector header. Put connectivity details in Settings/Diagnostics; show concise inline offline recovery only when it blocks an action.
- Delete duplicate Fit/Iso/Front/Top/Right controls and the 440 pt clear-glass viewport capsule. Keep Fit and one orientation menu in native toolbar/commands.
- Delete the `Run result` box, artifact popup, and row of Retry/Refine/Download/Reveal buttons. Actions follow the selected version/evidence and use native menus or a concise action group.
- Delete hardcoded fixed frames, fixed y-coordinates, arbitrary capsule radii, always-visible warnings, and the 1100 pt minimum-width assumption.
- Retire the Rust-built UI composition in `native.rs` after the SwiftUI shell reaches parity. Preserve backend lifecycle truth, reducers/domain rules, native Metal rendering, file panels, and accessibility semantics that remain correct.

## Acceptance gates

The redesign is not visually complete until all of these pass:

1. One native window remains clear at 860 × 620, default size, full screen, and a tiled half-screen width.
2. Screenshot matrix: Light/Dark × standard/increased contrast × transparency/reduced transparency × key/inactive window.
3. Reduce Motion recording shows no morph, scale, pulse, auto-camera, or delayed interaction.
4. VoiceOver can identify the selected version and part, summarize evidence, and operate Fit, standard views, Compare, Create Version, and Export.
5. Full Keyboard Access reaches every control in logical order; menus expose every pointer-only viewport operation.
6. The viewport remains the dominant visual element with sidebar/inspector both visible and when either is collapsed.
7. No raw run ID, backend implementation detail, or “AI chat” language appears in the primary happy path.
8. Finished, passed, partial, refused, failed-check, and missing-STL outcomes are visually and verbally distinct without color.
9. Instruments shows no continuous idle Metal redraw and no proliferation of independent glass containers.
10. Repository search confirms no WebView/web-rendering dependency in the app target and no custom imitation of Liquid Glass.

## Primary Apple references

- [Designing for macOS](https://developer.apple.com/design/human-interface-guidelines/designing-for-macos)
- [Materials](https://developer.apple.com/design/human-interface-guidelines/materials)
- [Layout](https://developer.apple.com/design/human-interface-guidelines/layout)
- [Color](https://developer.apple.com/design/human-interface-guidelines/color)
- [Typography](https://developer.apple.com/design/human-interface-guidelines/typography)
- [Motion](https://developer.apple.com/design/human-interface-guidelines/motion)
- [SF Symbols](https://developer.apple.com/design/human-interface-guidelines/sf-symbols)
- [Writing](https://developer.apple.com/design/human-interface-guidelines/writing)
- [`NSGlassEffectView`](https://developer.apple.com/documentation/appkit/nsglasseffectview)
- [Applying Liquid Glass to custom SwiftUI views](https://developer.apple.com/documentation/swiftui/applying-liquid-glass-to-custom-views)
- [Get to know the new design system](https://developer.apple.com/videos/play/wwdc2025/356/)

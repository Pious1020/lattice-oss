# HIG pages read directly (not via agent)

Read from developer.apple.com on 2026-07-28. These are the four foundation
pages the rebuild is anchored on. Agent-produced files cover the rest.

## The single most important fact

**Liquid Glass is the current design system**, introduced June 2025 and revised
September and December 2025. Every "Change log" on these pages carries a
`June 9, 2025 — Added guidance for Liquid Glass` entry. Any design instinct
predating that is suspect. CI already builds on `macos-26`, so the platform
supports it.

---

## [Designing for macOS](https://developer.apple.com/design/human-interface-guidelines/designing-for-macos)

- Viewing distance is 1–3 feet on a large, high-resolution display. Information
  density can be higher than iOS, but must not make people strain.
- `[macOS]` Leverage large displays to present more content in **fewer nested
  levels and with less need for modality**.
- `[macOS]` Let people resize, hide, show, and move windows; support full-screen
  mode for a distraction-free context.
- `[macOS]` **Use the menu bar to give access to all the commands** people need.
  Not some. All.
- `[macOS]` Support high-precision input for pixel-perfect selection and edits.
- `[macOS]` Handle keyboard shortcuts to support keyboard-only work styles.
- `[macOS]` Support personalization: customizable toolbars, windows configured
  to show the views people use most, chosen colors and fonts.
- Named system features to integrate: the menu bar, file management, going full
  screen, Dock menus.

## [Layout](https://developer.apple.com/design/human-interface-guidelines/layout)

- `[all]` Group related items using negative space, background shapes, colors,
  materials, or separator lines — while keeping content and controls distinct.
- `[all]` Give essential information sufficient space; do not crowd it with
  nonessential detail. Push secondary information elsewhere in the window.
- `[all]` Extend content to fill the window. Backgrounds and full-screen artwork
  reach the edges; scrollable layouts continue to the bottom and sides.
- `[all]` **Controls and navigation (sidebars, tab bars) appear on top of
  content, not on the same plane.** Lay out accordingly.
- `[all]` When content doesn't span the full window, use a **background
  extension view** so content appears to continue behind the control layer —
  beneath a sidebar or inspector. API: `backgroundExtensionEffect()`.
- `[all]` **Differentiate controls from content** using Liquid Glass. Instead of
  a background, use a **scroll edge effect** for the content/control transition.
- `[all]` Place items to convey relative importance; reading order is top to
  bottom, leading to trailing.
- `[all]` Align components with one another to communicate organization and
  hierarchy; alignment plus indentation expresses an information hierarchy.
- `[all]` Use **progressive disclosure** for hidden content — a disclosure
  control, or partially visible items hinting that more can be revealed.
- `[all]` Give controls enough surrounding space and group them logically;
  crowded unrelated controls are hard to tell apart.
- `[all]` Respect system-defined safe areas, margins, and guides.
  API: `SafeAreaRegions`, `NSLayoutGuide`.
- `[macOS]` **Avoid placing controls or critical information at the bottom of a
  window** — people often move a window so its bottom edge is offscreen.
- `[macOS]` Avoid displaying content within the camera housing at the window's
  top edge. API: `NSPrefersDisplaySafeAreaCompatibilityMode`.

## [Materials](https://developer.apple.com/design/human-interface-guidelines/materials)

Two kinds of material: **Liquid Glass** (the control/navigation layer) and
**standard materials** (structure within the content layer).

- `[all]` Liquid Glass forms a **distinct functional layer for controls and
  navigation that floats above the content layer**. Content scrolls and peeks
  through beneath it.
- `[all]` **Do not use Liquid Glass in the content layer.** Use standard
  materials for content-layer elements such as app backgrounds. Putting glass in
  the content layer produces a confusing visual hierarchy.
  - Exception: a content-layer control with a transient interactive element —
    sliders, toggles — takes on a Liquid Glass appearance while active.
- `[all]` **Use Liquid Glass effects sparingly.** Standard system components pick
  it up automatically. Applying it to custom controls should be rare and limited
  to the most important functional elements. API: `glassEffect(_:in:)`.
- `[all]` Two variants, **regular** and **clear**:
  - **regular** blurs and adjusts luminosity of background content to keep text
    legible. Most system components use it. Use it when background content might
    create legibility issues, or when the component carries significant text —
    **alerts, sidebars, popovers**.
  - **clear** is highly translucent, for components floating over media. If the
    underlying content is bright, add a dark dimming layer at **35% opacity**.
- `[all]` **Scroll edge effects** blur and reduce opacity of background content
  to further enhance legibility.
- `[all]` Choose standard materials by **semantic meaning, not apparent color** —
  system settings change how they look.
- `[all]` Use **vibrant** colors on top of materials; system-defined vibrant
  colors stay legible in every context.
- `[all]` Thicker (more opaque) materials give better contrast for text and fine
  features. Thinner (more translucent) materials preserve context.
- `[macOS]` macOS provides several standard materials with designated purposes
  and vibrant versions of all system colors. API: `NSVisualEffectView.Material`.
- `[macOS]` Two background blending modes: **behind window** and **within
  window**. API: `NSVisualEffectView.BlendingMode`.
- `[macOS]` Test in a variety of contexts to find where vibrancy helps.

## [Color](https://developer.apple.com/design/human-interface-guidelines/color)

- `[all]` **Avoid hard-coding system color values.** Documented values are for
  design reference only and fluctuate between releases. Use `Color` APIs.
- `[all]` Avoid using the same color to mean different things.
- `[all]` All colors must work in **light, dark, and increased-contrast**
  contexts. Custom colors must supply light and dark variants *and* an
  increased-contrast option for each. **Even an app shipping in one appearance
  mode must provide both, to support Liquid Glass adaptivity.**
- `[all]` **Never rely on color alone** to differentiate objects, indicate
  interactivity, or communicate essential information — pair it with text labels
  or glyph shapes.
- `[all]` **Do not redefine the semantic meaning of a dynamic system color.**
  Don't use separator color as text color, or secondary label as a background.
- `[all]` Consider cross-cultural color meaning (the page's own example: green is
  a positive trend in English Stocks, red is positive in Chinese).
- `[all]` Prefer system color controls if people pick colors. API: `ColorPicker`.

**Liquid Glass color:**
- `[all]` By default Liquid Glass has **no inherent color** — it takes color from
  the content behind it.
- `[all]` Apply color to Liquid Glass **sparingly**, reserved for elements that
  benefit from emphasis: status indicators, primary actions.
- `[all]` To emphasize a primary action, apply color to the **background**, not
  to the symbol or text. **Refrain from coloring the background of multiple
  controls.**
- `[all]` For toolbars and tab bars the system adapts glass between light and
  dark in response to underlying content; symbols and text default to
  **monochromatic**, darkening over light content and lightening over dark.
- `[all]` Liquid Glass is **more opaque in larger elements like sidebars** to
  preserve legibility.
- `[all]` With colorful backgrounds, prefer a monochromatic appearance for
  toolbars; with monochromatic content, a brand accent color works well.
- `[all]` Ensure the **resting state** (top of scrollable content) is legible,
  even if colorful content scrolls under controls intermittently.

**macOS dynamic system colors** — semantic, use as intended:
`labelColor`, `secondaryLabelColor`, `tertiaryLabelColor`, `quaternaryLabelColor`,
`placeholderTextColor`, `textColor`, `textBackgroundColor`, `selectedTextColor`,
`selectedTextBackgroundColor`, `unemphasizedSelectedTextColor`,
`unemphasizedSelectedTextBackgroundColor`, `linkColor`, `separatorColor`,
`gridColor`, `headerTextColor`, `controlColor`, `controlTextColor`,
`controlBackgroundColor`, `controlAccentColor`, `disabledControlTextColor`,
`selectedControlColor`, `selectedControlTextColor`,
`alternateSelectedControlTextColor`, `alternatingContentBackgroundColors`,
`selectedContentBackgroundColor`, `unemphasizedSelectedContentBackgroundColor`,
`selectedMenuItemTextColor`, `keyboardFocusIndicatorColor`, `findHighlightColor`,
`highlightColor`, `shadowColor`, `windowBackgroundColor`, `windowFrameTextColor`,
`underPageBackgroundColor`.

- `[macOS]` **App accent color**: the system applies it to buttons, selection
  highlighting, and sidebar icons — but **only when the user's Accent color
  setting is "multicolor"**. If they chose a specific accent, the system replaces
  yours throughout the app. The one exception is a sidebar icon with a fixed
  color you specify, which is never overridden — use a fixed color only when the
  color carries meaning.
- `[all]` Apply color profiles to images; sRGB is accurate on most displays.
  Display P3 at 16 bits per channel, exported PNG, for wide color.

## [Typography](https://developer.apple.com/design/human-interface-guidelines/typography)

- `[macOS]` **Default text size 13 pt. Absolute minimum 10 pt.** (iOS is 17/11 —
  do not carry iOS sizes into a Mac app.)
- `[all]` **Avoid light font weights.** Prefer Regular, Medium, Semibold, Bold.
  Avoid Ultralight, Thin, Light — hard to see, especially when small.
- `[all]` Minimize the number of typefaces. Mixing typefaces obscures hierarchy.
- `[all]` Prefer the **built-in text styles** over hand-set point sizes; they
  encode weight, size, and leading as a coherent hierarchy.
- `[all]` **Do not embed system fonts.** Access them via `Font.Design`.
- `[all]` SF Symbols use equivalent weights, so symbols weight-match adjacent
  text at any size.
- `[macOS]` **macOS does not support Dynamic Type.** (So Dynamic Type rules from
  the iOS guidance do not apply here — but text style usage still does.)
- `[macOS]` To match text in standard controls, use the dynamic system font
  variants: `controlContentFont(ofSize:)`, `labelFont(ofSize:)`,
  `menuFont(ofSize:)`, `menuBarFont(ofSize:)`, `messageFont(ofSize:)`,
  `paletteFont(ofSize:)`, `titleBarFont(ofSize:)`, `toolTipsFont(ofSize:)`,
  `userFont(ofSize:)`, `userFixedPitchFont(ofSize:)`, `boldSystemFont(ofSize:)`,
  `systemFont(ofSize:)`.
- `[all]` Adjust leading deliberately: loose leading for wide columns or long
  passages; tight leading only where height is constrained and never for three
  or more lines. API: `leading(_:)`.

### macOS built-in text styles — exact specification

| Text style | Weight | Size (pt) | Line height (pt) | Emphasized weight |
|---|---|---|---|---|
| Large Title | Regular | 26 | 32 | Bold |
| Title 1 | Regular | 22 | 26 | Bold |
| Title 2 | Regular | 17 | 22 | Bold |
| Title 3 | Regular | 15 | 20 | Semibold |
| Headline | **Bold** | 13 | 16 | Heavy |
| Body | Regular | 13 | 16 | Semibold |
| Callout | Regular | 12 | 15 | Semibold |
| Subheadline | Regular | 11 | 14 | Semibold |
| Footnote | Regular | 10 | 13 | Semibold |
| Caption 1 | Regular | 10 | 13 | Medium |
| Caption 2 | **Medium** | 10 | 13 | Semibold |

Point size based on 144 ppi @2x. Note Headline is Bold on macOS (not Semibold as
on iOS), and Caption 2 is Medium rather than Regular.

macOS tracking is defined per point size; 12 pt is the zero point. Negative
tracking runs from 13 pt (-0.08 pt) to 20 pt (-0.45 pt), returning to positive
at 24 pt. The system applies this dynamically at runtime — it only matters for
static mockups.

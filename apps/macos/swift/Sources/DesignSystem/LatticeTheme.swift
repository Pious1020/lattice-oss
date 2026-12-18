import AppKit
import SwiftUI

/// Semantic color tokens for every native macOS surface.
///
/// The rule this file exists to enforce: **macOS owns the palette.** Lattice
/// owns exactly one color — the accent — and spends it only where the HIG
/// permits emphasis: a primary action, or a status indicator. Everything else
/// resolves to a dynamic system color, so the app tracks light and dark
/// appearance, Increase Contrast, vibrancy over materials, and the accent the
/// person actually chose in System Settings.
///
/// This replaces a palette of hard-coded brand hexes that stood in for the
/// window background, control surfaces, separators, and the whole label
/// hierarchy. The HIG is explicit on both counts: "Avoid hard-coding system
/// color values", and "Avoid redefining the semantic meanings of dynamic system
/// colors." A fixed ink color in particular flattens primary/secondary/tertiary
/// text into one weight of emphasis and defeats vibrancy on top of materials.
enum LatticeTheme {

    // MARK: Brand

    /// The one brand color, supplied with the light, dark, and
    /// increased-contrast variants the HIG requires of any custom color.
    ///
    /// Applied once, as the scene tint. When someone has chosen a specific
    /// accent color in System Settings rather than "multicolor", the system
    /// replaces this throughout the app — that is correct behavior, not a bug.
    // Muted metal, not safety orange. The dark value is classic copper at 56.6%
    // saturation and 4.76:1 against the panel; the light value is the same
    // low-chroma family at 5.11:1. Increased-contrast variants stay below 58%
    // saturation rather than jumping back to an orange high-chroma signal.
    static let accentNSColor = dynamic(
        light: 0x985A2B,
        dark: 0xB87333,
        lightContrast: 0x7F4B28,
        darkContrast: 0xD08A52
    )
    static let accent = Color(nsColor: accentNSColor)

    // MARK: Text — the system label hierarchy

    /// Primary content. Uses AppKit's appearance-aware semantic label color.
    static let label = Color(nsColor: .labelColor)
    /// Supporting content: subtitles, units, secondary detail.
    static let secondary = Color.secondary
    /// De-emphasized detail that is still meant to be read.
    static let tertiary = Color(nsColor: .tertiaryLabelColor)
    /// Watermark-weight text. Rarely correct.
    static let quaternary = Color(nsColor: .quaternaryLabelColor)
    /// Placeholder strings inside controls and text views.
    static let placeholder = Color(nsColor: .placeholderTextColor)
    /// Text that functions as a link.
    static let link = Color(nsColor: .linkColor)

    // MARK: Structure

    /// A separator between sections of content. Prefer this to a drawn border.
    static let separator = Color(nsColor: .separatorColor)
    /// Gridlines in a table or measurement readout.
    static let grid = Color(nsColor: .gridColor)
    /// The window itself.
    static let windowBackground = Color(nsColor: .windowBackgroundColor)
    /// The background behind editable or document-like content.
    static let contentBackground = Color(nsColor: .textBackgroundColor)
    /// The background of a large interface element such as a table or browser.
    static let controlBackground = Color(nsColor: .controlBackgroundColor)
    /// Selected content in the key window.
    static let selection = Color(nsColor: .selectedContentBackgroundColor)
    /// Selected content when the window is not key.
    static let unemphasizedSelection = Color(nsColor: .unemphasizedSelectedContentBackgroundColor)
    /// The keyboard focus ring. The system owns this — never substitute a brand
    /// color, or keyboard focus stops matching every other app on the Mac.
    static let focusRing = Color(nsColor: .keyboardFocusIndicatorColor)

    // MARK: Viewport

    /// The 3D stage is genuinely custom content, not a system surface, so it
    /// keeps explicit values — but still varies by appearance.
    static let viewport = Color(nsColor: dynamic(
        light: 0xF2F2F4,
        dark: 0x16161A,
        lightContrast: 0xFFFFFF,
        darkContrast: 0x08090D
    ))
    static let viewportGrid = Color(nsColor: dynamic(
        light: 0xC5C6CC,
        dark: 0x30323A,
        lightContrast: 0x8B8D96,
        darkContrast: 0x464953
    ))

    // MARK: Status
    //
    // These are system colors so they adapt to appearance and Increase Contrast
    // without hand-tuning. Critically, **no status is ever communicated by
    // color alone** — `StatusPresentation` pairs each one with a distinct SF
    // Symbol and help text, so meaning survives color blindness, monochrome
    // rendering, and a screenshot in a bug report.

    static let success = Color.green
    static let warning = Color.orange
    static let failure = Color.red

    // MARK: Chrome tones
    //
    // Dark mode collapses several AppKit semantic colors onto nearly the same
    // value, so a control drawn with `controlBackgroundColor` on a
    // `windowBackgroundColor` pane is effectively invisible. Xcode solves this
    // with an explicit tonal ladder, and so does this. These are custom colors,
    // which the HIG permits provided each supplies light, dark, and
    // increased-contrast variants — they do.

    /// The recessed plane: navigator and welcome-action column. Near-black —
    /// the previous 0x1B1B1B read as grey rather than as a dark tool.
    static let surfaceRecessed = Color(nsColor: dynamic(
        light: 0xECECF0, dark: 0x0D0E12, lightContrast: 0xE2E3E8, darkContrast: 0x000107))
    /// The neutral plane: editor, lists, and detail panels.
    static let surfacePanel = Color(nsColor: dynamic(
        light: 0xF7F7FA, dark: 0x16171C, lightContrast: 0xFFFFFF, darkContrast: 0x05060B))
    /// The raised plane: a resting control on either of the above.
    static let surfaceRaised = Color(nsColor: dynamic(
        light: 0xE1E2E7, dark: 0x23242A, lightContrast: 0xD2D3D9, darkContrast: 0x14151B))
    /// An elevated control: composer field, popover, floating cluster.
    static let surfaceElevated = Color(nsColor: dynamic(
        light: 0xFFFFFF, dark: 0x2A2B31, lightContrast: 0xFFFFFF, darkContrast: 0x1C1D23))

    // MARK: Appearance-aware construction

    /// Builds a color with the four variants the HIG asks for: light, dark, and
    /// an increased-contrast option for each.
    private static func dynamic(
        light: UInt32,
        dark: UInt32,
        lightContrast: UInt32,
        darkContrast: UInt32
    ) -> NSColor {
        NSColor(name: nil) { appearance in
            let match = appearance.bestMatch(from: [
                .aqua,
                .darkAqua,
                .accessibilityHighContrastAqua,
                .accessibilityHighContrastDarkAqua,
            ])
            return switch match {
            case .accessibilityHighContrastDarkAqua: rgb(darkContrast)
            case .accessibilityHighContrastAqua: rgb(lightContrast)
            case .darkAqua: rgb(dark)
            default: rgb(light)
            }
        }
    }

    private static func rgb(_ value: UInt32) -> NSColor {
        NSColor(
            srgbRed: CGFloat((value >> 16) & 0xFF) / 255,
            green: CGFloat((value >> 8) & 0xFF) / 255,
            blue: CGFloat(value & 0xFF) / 255,
            alpha: 1
        )
    }
}

// MARK: - Surfaces

/// A content-layer region.
///
/// Deliberately **not** a card. Xcode divides its workspace with a single
/// hairline and a flat fill — no rounded rectangle, no border on all four
/// sides, no drop shadow. Rounded, stroked, shadowed panels are what made this
/// interface read as chunky, and stacking them produced a screen of floating
/// slabs instead of one dense tool.
///
/// A region therefore draws a flat background and a hairline on the edges that
/// actually border another region.
struct LatticePaneModifier: ViewModifier {
    let fill: Color
    let separators: Edge.Set

    func body(content: Content) -> some View {
        content
            .background(fill)
            .overlay(alignment: .top) { separator(if: .top, horizontal: true) }
            .overlay(alignment: .bottom) { separator(if: .bottom, horizontal: true) }
            .overlay(alignment: .leading) { separator(if: .leading, horizontal: false) }
            .overlay(alignment: .trailing) { separator(if: .trailing, horizontal: false) }
    }

    @ViewBuilder
    private func separator(if edge: Edge.Set, horizontal: Bool) -> some View {
        if separators.contains(edge) {
            LatticeTheme.separator
                .frame(
                    width: horizontal ? nil : LatticeMetrics.hairline,
                    height: horizontal ? LatticeMetrics.hairline : nil
                )
        }
    }
}

/// A control-layer surface that genuinely floats above content.
///
/// Use this sparingly. The HIG: "If you apply Liquid Glass effects to a custom
/// control, do so sparingly… Limit these effects to the most important
/// functional elements in your app." Standard system components — toolbars,
/// sidebars, sheets, popovers — already pick up glass automatically and must
/// not be given it a second time by hand.
struct LatticeGlassModifier: ViewModifier {
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency

    let cornerRadius: Double
    let tint: Color?

    func body(content: Content) -> some View {
        let shape = RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
        if reduceTransparency || Goal9Fixture.forcesAccessibilityPresentation {
            content
                .background(LatticeTheme.controlBackground, in: shape)
                .overlay {
                    shape.stroke(LatticeTheme.separator, lineWidth: LatticeMetrics.hairline)
                }
        } else {
            content.glassEffect(tint.map { Glass.regular.tint($0) } ?? .regular, in: shape)
        }
    }
}

extension View {

    /// A flat workspace region divided from its neighbours by hairlines.
    ///
    /// `separators` names only the edges that actually touch another region, so
    /// two adjacent panes share one hairline instead of drawing two.
    func latticePane(
        fill: Color = LatticeTheme.contentBackground,
        separators: Edge.Set = []
    ) -> some View {
        modifier(LatticePaneModifier(fill: fill, separators: separators))
    }

    /// Retained so existing surfaces keep compiling while they are converted to
    /// `latticePane`. It no longer draws a card: same flat fill, no radius, no
    /// four-sided border.
    func latticeContentGroup(
        _ material: Material = .regularMaterial,
        cornerRadius: Double = LatticeMetrics.radiusL
    ) -> some View {
        _ = material
        _ = cornerRadius
        return latticePane(fill: LatticeTheme.contentBackground)
    }

    /// Raises a genuinely floating control above the content layer.
    func latticeGlass(
        cornerRadius: Double = LatticeMetrics.radiusL,
        tint: Color? = nil
    ) -> some View {
        modifier(LatticeGlassModifier(cornerRadius: cornerRadius, tint: tint))
    }

    /// Applies the one brand decision that belongs at the scene root.
    ///
    /// Note what this deliberately no longer does: it does not set a global
    /// foreground color. Text now resolves through the system label hierarchy,
    /// which is what lets secondary and tertiary content actually read as
    /// secondary and tertiary, and what lets labels gain vibrancy when they sit
    /// on a material.
    func latticeAppSurface() -> some View {
        self
    }
}

/// A dense, full-width row that behaves like a row in Xcode's navigator or
/// template chooser.
///
/// This is where copper earns its place: the row is plain until the pointer is
/// over it, then it takes a restrained accent fill — the same job Xcode's blue
/// does. The accent marks *state*, never decoration, and never covers a large
/// area of the window.
struct LatticeRowButtonStyle: ButtonStyle {
    @State private var isHovering = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .padding(.horizontal, LatticeMetrics.spacingS)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(fill(pressed: configuration.isPressed))
            .contentShape(Rectangle())
            .onHover { isHovering = $0 }
    }

    private func fill(pressed: Bool) -> Color {
        if pressed { return LatticeTheme.surfaceRaised.opacity(0.9) }
        if isHovering { return LatticeTheme.surfaceRaised.opacity(0.55) }
        return .clear
    }
}

/// A compact icon segmented strip, matching the section switcher in Xcode's
/// inspector.
///
/// A `.segmented` `Picker` under an app-wide tint fills the whole selected
/// segment with the accent colour, which in a narrow pane reads as a solid
/// copper block. Here the accent marks only the selected *glyph* and a light
/// raised fill behind it — visible at a glance, but a fraction of the area.
struct LatticeIconTabStrip<Tab: Hashable & CaseIterable & Identifiable>: View
where Tab.AllCases: RandomAccessCollection {
    @Binding var selection: Tab
    let symbol: (Tab) -> String
    let title: (Tab) -> String
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Namespace private var selectionMotion

    var body: some View {
        HStack(spacing: LatticeMetrics.spacingXXS) {
            ForEach(Tab.allCases) { tab in
                Button {
                    selection = tab
                } label: {
                    ZStack {
                        if selection == tab {
                            RoundedRectangle(
                                cornerRadius: LatticeMetrics.radiusM,
                                style: .continuous
                            )
                            .fill(LatticeTheme.surfaceRaised)
                            .matchedGeometryEffect(
                                id: "inspector-selection",
                                in: selectionMotion
                            )
                        }
                        Image(systemName: symbol(tab))
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(
                                selection == tab
                                    ? LatticeTheme.accent
                                    : LatticeTheme.secondary
                            )
                    }
                    .frame(maxWidth: .infinity)
                    .frame(height: 26)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help(title(tab))
                .accessibilityLabel(title(tab))
                .accessibilityAddTraits(
                    selection == tab ? [.isSelected, .isButton] : .isButton
                )
            }
        }
        .padding(3)
        .frame(height: 32)
        .latticeGlass(cornerRadius: 11)
        .animation(
            reduceMotion ? nil : .snappy(duration: 0.22),
            value: selection
        )
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Inspector section")
    }
}

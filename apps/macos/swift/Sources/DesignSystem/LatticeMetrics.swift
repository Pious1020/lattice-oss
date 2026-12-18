import SwiftUI

enum LatticeMetrics {
    static let hairline = 1.0

    // Xcode density. Xcode separates panes with a single hairline and no fill,
    // runs its source list at a 24 pt row, and reserves rounded corners for the
    // window itself. These values are measured against it rather than chosen
    // for visual comfort on a marketing page.
    static let spacingXXS = 2.0
    static let spacingXS = 4.0
    static let spacingS = 6.0
    static let spacingM = 10.0
    static let spacingL = 14.0
    static let spacingXL = 18.0
    static let spacingXXL = 24.0

    // Chrome is effectively square. A radius above ~6 pt reads as a "card",
    // which is the look we are deliberately leaving behind.
    static let radiusS = 3.0
    static let radiusM = 5.0
    static let radiusL = 6.0
    static let radiusXL = 8.0

    static let controlMinimum = 20.0
    static let controlComfortable = 24.0
    static let toolbarHeight = 44.0
    static let statusBarHeight = 24.0

    static let motionQuick = 0.12
    static let motionStandard = 0.2

    static let sidebarMinimum = 200.0
    static let sidebarIdeal = 232.0
    static let sidebarMaximum = 320.0
    static let inspectorMinimum = 260.0
    static let inspectorIdeal = 300.0
    static let inspectorMaximum = 420.0
    static let stageMinimum = 480.0
    static let windowMinimumWidth = 840.0
    static let windowMinimumHeight = 560.0
    static let windowDefaultWidth = 1_480.0
    static let windowDefaultHeight = 920.0

    static let minimumTextScale = 0.85
    static let maximumTextScale = 1.35
    static let textScaleStep = 0.1

    static func clampedTextScale(_ value: Double) -> Double {
        min(max(value, minimumTextScale), maximumTextScale)
    }
}

private struct LatticeTextScaleKey: EnvironmentKey {
    static let defaultValue = 1.0
}

extension EnvironmentValues {
    var latticeTextScale: Double {
        get { self[LatticeTextScaleKey.self] }
        set { self[LatticeTextScaleKey.self] = LatticeMetrics.clampedTextScale(newValue) }
    }
}

/// The app's text roles, expressed as macOS text styles rather than as loose
/// point sizes.
///
/// macOS has no Dynamic Type, so Lattice offers its own text scale for a dense
/// technical interface. The important property is that at the default scale the
/// system supplies the metrics — size, weight, leading, and the per-size
/// tracking the system applies at runtime — instead of this file guessing them.
/// Scaled sizes fall back to the published macOS specification, reproduced
/// exactly in `scaledPointSize`.
enum LatticeTextRole {
    /// Document and project titles. macOS Title 1 — 22 pt / 26 pt leading.
    case projectTitle
    /// Section headers within a surface. macOS Title 2 — 17 pt / 22 pt.
    case contextTitle
    /// A group heading inside a panel. macOS Headline — 13 pt Bold / 16 pt.
    case section
    /// Running content. macOS Body — 13 pt / 16 pt. The platform default size.
    case body
    /// Supporting detail. macOS Subheadline — 11 pt / 14 pt.
    case secondary
    /// The smallest text the HIG permits on macOS. Caption 1 — 10 pt / 13 pt.
    case caption
    /// Dimensions, tolerances, and measured values. Body size, monospaced
    /// digits so columns of numbers align and a changing value does not reflow
    /// the row.
    case measurement

    var textStyle: Font.TextStyle {
        switch self {
        case .projectTitle: .title
        case .contextTitle: .title2
        case .section: .headline
        case .body, .measurement: .body
        case .secondary: .subheadline
        case .caption: .caption
        }
    }

    /// The published macOS specification, used only when the person has moved
    /// the text scale away from the default.
    var scaledPointSize: Double {
        switch self {
        case .projectTitle: 22
        case .contextTitle: 17
        case .section, .body, .measurement: 13
        case .secondary: 11
        case .caption: 10
        }
    }

    var weight: Font.Weight? {
        // Headline is Bold on macOS, not Semibold as on iOS. Every other role
        // takes the style's own weight; the HIG warns against light weights and
        // against inventing a parallel weight scale.
        self == .section ? .bold : nil
    }

    var design: Font.Design {
        self == .measurement ? .monospaced : .default
    }
}

private struct LatticeTextStyleModifier: ViewModifier {
    @Environment(\.latticeTextScale) private var scale
    let role: LatticeTextRole

    private var font: Font {
        guard abs(scale - 1.0) > 0.001 else {
            // Default scale: let the system supply exact metrics and tracking.
            let base = Font.system(role.textStyle, design: role.design)
            return role.weight.map { base.weight($0) } ?? base
        }
        // 10 pt is the HIG's absolute minimum legible size on macOS.
        let size = max(10, role.scaledPointSize * scale)
        return Font.system(size: size, weight: role.weight ?? .regular, design: role.design)
    }

    func body(content: Content) -> some View {
        content
            .font(font)
            .monospacedDigit(role == .measurement)
    }
}

private extension View {
    @ViewBuilder
    func monospacedDigit(_ enabled: Bool) -> some View {
        if enabled { self.monospacedDigit() } else { self }
    }
}

extension View {
    func latticeText(_ role: LatticeTextRole) -> some View {
        modifier(LatticeTextStyleModifier(role: role))
    }
}

import SwiftUI

@MainActor
struct LatticeHelpView: View {
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: LatticeMetrics.spacingXL) {
                VStack(alignment: .leading, spacing: LatticeMetrics.spacingXS) {
                    HStack(spacing: LatticeMetrics.spacingM) {
                        Image(systemName: "cube.transparent")
                            .font(.system(size: 28, weight: .medium))
                            .foregroundStyle(LatticeTheme.secondary)
                        VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
                            Text("Lattice Help")
                                .latticeText(.projectTitle)
                            Text("Create, inspect, and export engineering design versions in a native model-first workspace.")
                                .foregroundStyle(LatticeTheme.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }

                HelpSection("Primary workflow", systemImage: "point.3.connected.trianglepath.dotted") {
                    HelpStep(
                        number: 1,
                        text: "Create or open a design project. You can also import an STL to "
                            + "inspect locally without starting generation."
                    )
                    HelpStep(
                        number: 2,
                        text: "Describe the design, change, or engineering question in the "
                            + "Assistant composer and attach any reference files."
                    )
                    HelpStep(
                        number: 3,
                        text: "Choose Send. Lattice submits only after that explicit action. "
                            + "A verified geometry artifact becomes a design version when returned."
                    )
                    HelpStep(
                        number: 4,
                        text: "Use the Design Map to select objects, versions, evidence, and "
                            + "exports. Open Evidence to review requirements, checks, assumptions, "
                            + "and artifacts."
                    )
                    HelpStep(
                        number: 5,
                        text: "View a real artifact on the Model Stage, then save the selected "
                            + "artifact or export the version package when it is ready for "
                            + "independent verification."
                    )
                }

                HelpSection("Model navigation", systemImage: "cube") {
                    Text(
                        "Drag the model to orbit, Option-drag to pan, and scroll to zoom. Use Fit "
                            + "Model, standard views, or fixed-step Orbit, Pan, and Zoom commands "
                            + "from the View menu. When the Stage has keyboard focus, Arrow keys "
                            + "orbit, Option-Arrow pans, Plus zooms in, Minus zooms out, and F fits."
                    )
                        .fixedSize(horizontal: false, vertical: true)
                    Text(
                        "With VoiceOver, the Model Stage provides a synchronized structured view "
                            + "of the selected version and its objects, including available "
                            + "dimensions, visibility, Fit Model, fixed-step camera movement, "
                            + "standard views, and wireframe "
                            + "controls. The Design Map exposes the same project hierarchy without "
                            + "requiring a canvas gesture."
                    )
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }

                HelpSection("Stop Watching", systemImage: "eye.slash") {
                    Text(
                        "Stop Watching ends this window's local polling for the selected version. "
                            + "It does not cancel the server run, which may continue after local "
                            + "monitoring stops."
                    )
                        .fixedSize(horizontal: false, vertical: true)
                    Text(
                        "Refresh Versions requests current server state later. A stopped watcher "
                            + "is not evidence that generation stopped or failed."
                    )
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }

                HelpSection("Keyboard shortcuts", systemImage: "keyboard") {
                    ShortcutRow(action: "New design", keys: "⌘N", spokenKeys: "Command-N")
                    ShortcutRow(action: "Open project", keys: "⌘O", spokenKeys: "Command-O")
                    ShortcutRow(action: "Import STL", keys: "⇧⌘O", spokenKeys: "Shift-Command-O")
                    ShortcutRow(action: "Show or hide Design Map", keys: "⌘B", spokenKeys: "Command-B")
                    ShortcutRow(action: "Show or hide Evidence", keys: "⌥⌘B", spokenKeys: "Option-Command-B")
                    ShortcutRow(action: "Focus Assistant", keys: "⌘L", spokenKeys: "Command-L")
                    ShortcutRow(action: "Send Assistant request", keys: "⌘↩", spokenKeys: "Command-Return")
                    ShortcutRow(action: "Refresh versions", keys: "⌘R", spokenKeys: "Command-R")
                    ShortcutRow(action: "Fit model", keys: "F", spokenKeys: "F")
                    ShortcutRow(
                        action: "Larger, smaller, or actual-size text",
                        keys: "⌘+  ⌘−  ⌘0",
                        spokenKeys: "Command-Plus, Command-Minus, or Command-Zero"
                    )
                    ShortcutRow(action: "Lattice Help", keys: "⌘?", spokenKeys: "Command-Question-Mark")
                }

                HelpSection("Manufacturing verification", systemImage: "checkmark.seal") {
                    Text(
                        "Generated geometry can be incomplete or incorrect. Finished means that "
                            + "server work reached a terminal state; it does not mean the design "
                            + "passed its checks."
                    )
                        .fixedSize(horizontal: false, vertical: true)
                    Text(
                        "Inspect Evidence and independently verify dimensions, materials, "
                            + "clearances, assumptions, and measured checks before manufacturing. "
                            + "Lattice evidence supports review; it is not a manufacturing "
                            + "certification."
                    )
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .padding(LatticeMetrics.spacingXL)
            .frame(maxWidth: 760, alignment: .leading)
        }
        .background(LatticeTheme.windowBackground)
        .frame(minWidth: 620, idealWidth: 720, minHeight: 560, idealHeight: 700)
        .navigationTitle("Lattice Help")
    }
}

@MainActor
private struct HelpSection<Content: View>: View {
    let title: String
    let systemImage: String
    let content: Content

    init(
        _ title: String,
        systemImage: String,
        @ViewBuilder content: () -> Content
    ) {
        self.title = title
        self.systemImage = systemImage
        self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingS) {
            Label(title, systemImage: systemImage)
                .latticeText(.section)
                .accessibilityAddTraits(.isHeader)
            VStack(alignment: .leading, spacing: LatticeMetrics.spacingXS) {
                content
            }
        }
        .padding(LatticeMetrics.spacingM)
        .latticeContentGroup()
    }
}

@MainActor
private struct HelpStep: View {
    let number: Int
    let text: String

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: LatticeMetrics.spacingS) {
            Text("\(number).")
                .latticeText(.measurement)
                .foregroundStyle(LatticeTheme.secondary)
                .frame(width: 24, alignment: .trailing)
                .accessibilityHidden(true)
            Text(text)
                .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Step \(number). \(text)")
    }
}

@MainActor
private struct ShortcutRow: View {
    let action: String
    let keys: String
    let spokenKeys: String

    var body: some View {
        LabeledContent(action) {
            Text(keys)
                .fontDesign(.monospaced)
                .monospacedDigit()
                .foregroundStyle(LatticeTheme.secondary)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(action), \(spokenKeys)")
    }
}

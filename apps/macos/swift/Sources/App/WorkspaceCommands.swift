import SwiftUI

struct WorkspaceCommandActions {
    var canCreate: Bool
    var canTryAgain: Bool
    var canStopWatching: Bool
    var canExport: Bool
    var canFit: Bool
    var canUseViewport: Bool
    var canNudgeViewport: Bool
    var wireframe: Bool

    let importSTL: @MainActor () -> Void
    let exportSelected: @MainActor () -> Void
    let downloadPackage: @MainActor () -> Void
    let toggleSidebar: @MainActor () -> Void
    let toggleInspector: @MainActor () -> Void
    let openHistory: @MainActor () -> Void
    let focusForgeShelf: @MainActor () -> Void
    let create: @MainActor () -> Void
    let tryAgain: @MainActor () -> Void
    let refresh: @MainActor () -> Void
    let stopWatching: @MainActor () -> Void
    let fit: @MainActor () -> Void
    let orbit: @MainActor (Float, Float) -> Void
    let pan: @MainActor (Float, Float) -> Void
    let zoom: @MainActor (Float) -> Void
    let setOrientation: @MainActor (StandardOrientation) -> Void
    let toggleWireframe: @MainActor () -> Void
    let copyDiagnostics: @MainActor () -> Void
}

private struct WorkspaceCommandActionsKey: FocusedValueKey {
    typealias Value = WorkspaceCommandActions
}

extension FocusedValues {
    var workspaceCommands: WorkspaceCommandActions? {
        get { self[WorkspaceCommandActionsKey.self] }
        set { self[WorkspaceCommandActionsKey.self] = newValue }
    }
}

struct WorkspacePresentationActions {
    let switchMode: @MainActor (WorkspaceMode) -> Void
}

private struct WorkspacePresentationActionsKey: FocusedValueKey {
    typealias Value = WorkspacePresentationActions
}

extension FocusedValues {
    var workspacePresentation: WorkspacePresentationActions? {
        get { self[WorkspacePresentationActionsKey.self] }
        set { self[WorkspacePresentationActionsKey.self] = newValue }
    }
}

struct LatticeCommands: Commands {
    @FocusedValue(\.workspaceCommands) private var actions
    @Environment(\.openWindow) private var openWindow
    @ObservedObject private var session = AppSession.shared

    var body: some Commands {
        CommandGroup(after: .importExport) {
            Button("Import STL…") { actions?.importSTL() }
                .keyboardShortcut("o", modifiers: [.command, .shift])
                .disabled(actions == nil)
                .help(actions == nil ? "Open or focus a design document first" : "Import an STL into this design")
            Divider()
            Button("Export Selected Artifact…") { actions?.exportSelected() }
                .disabled(actions?.canExport != true)
                .help(actions?.canExport == true ? "Save the selected artifact" : "Select an exportable artifact first")
            Button("Export Version Package…") { actions?.downloadPackage() }
                .disabled(actions == nil)
                .help(actions == nil ? "Open or focus a design document first" : "Save the selected version package")
        }

        CommandGroup(after: .sidebar) {
            Button("Show or Hide Design Map") { actions?.toggleSidebar() }
                .keyboardShortcut("b", modifiers: [.command])
                .disabled(actions == nil)
                .help(actions == nil ? "Open or focus a design document first" : "Toggle the Design Map")
            Button("Show or Hide Evidence") { actions?.toggleInspector() }
                .keyboardShortcut("b", modifiers: [.command, .option])
                .disabled(actions == nil)
                .help(actions == nil ? "Open or focus a design document first" : "Toggle the Evidence inspector")
            Button("Open Design History…") { actions?.openHistory() }
                .keyboardShortcut("h", modifiers: [.command, .shift])
                .disabled(actions == nil)
                .help(actions == nil ? "Open or focus a design document first" : "Open Design History")
            Divider()
            Button("Focus Assistant") { actions?.focusForgeShelf() }
                .keyboardShortcut("l", modifiers: [.command])
                .disabled(actions == nil)
                .help(actions == nil ? "Open or focus a design document first" : "Move focus to the Assistant")
            Divider()
            Button("Fit Model") { actions?.fit() }
                .keyboardShortcut("f", modifiers: [])
                .disabled(actions?.canFit != true)
                .help(actions?.canFit == true ? "Fit the model in the Stage" : "Load a model and focus the Stage first")
            Menu("Standard View") {
                ForEach(StandardOrientation.allCases) { orientation in
                    Button(orientation.title) { actions?.setOrientation(orientation) }
                }
            }
            .disabled(actions?.canUseViewport != true)
            .help(actions?.canUseViewport == true ? "Choose a standard model view" : "Load a model first")
            Menu("Orbit") {
                Button("Orbit Left") { actions?.orbit(-18, 0) }
                    .keyboardShortcut(.leftArrow, modifiers: [])
                Button("Orbit Right") { actions?.orbit(18, 0) }
                    .keyboardShortcut(.rightArrow, modifiers: [])
                Button("Orbit Up") { actions?.orbit(0, -18) }
                    .keyboardShortcut(.upArrow, modifiers: [])
                Button("Orbit Down") { actions?.orbit(0, 18) }
                    .keyboardShortcut(.downArrow, modifiers: [])
            }
            .disabled(actions?.canNudgeViewport != true)
            .help(actions?.canNudgeViewport == true ? "Orbit in fixed steps" : "Load a model and focus the Stage first")
            Menu("Pan") {
                Button("Pan Left") { actions?.pan(-16, 0) }
                    .keyboardShortcut(.leftArrow, modifiers: [.option])
                Button("Pan Right") { actions?.pan(16, 0) }
                    .keyboardShortcut(.rightArrow, modifiers: [.option])
                Button("Pan Up") { actions?.pan(0, -16) }
                    .keyboardShortcut(.upArrow, modifiers: [.option])
                Button("Pan Down") { actions?.pan(0, 16) }
                    .keyboardShortcut(.downArrow, modifiers: [.option])
            }
            .disabled(actions?.canNudgeViewport != true)
            .help(actions?.canNudgeViewport == true ? "Pan in fixed steps" : "Load a model and focus the Stage first")
            Button("Zoom In") { actions?.zoom(0.12) }
                .keyboardShortcut("+", modifiers: [])
                .disabled(actions?.canNudgeViewport != true)
                .help(actions?.canNudgeViewport == true ? "Zoom into the model" : "Load a model and focus the Stage first")
            Button("Zoom Out") { actions?.zoom(-0.12) }
                .keyboardShortcut("-", modifiers: [])
                .disabled(actions?.canNudgeViewport != true)
                .help(actions?.canNudgeViewport == true ? "Zoom away from the model" : "Load a model and focus the Stage first")
            Button(actions?.wireframe == true ? "Use Surface Rendering" : "Use Wireframe Rendering") {
                actions?.toggleWireframe()
            }
            .disabled(actions?.canUseViewport != true)
            .help(actions?.canUseViewport == true ? "Toggle model edge rendering" : "Load a model first")
            Divider()
            Button("Make Text Larger") { session.increaseTextScale() }
                .keyboardShortcut("+", modifiers: [.command])
                .disabled(session.textScale >= LatticeMetrics.maximumTextScale)
                .help(session.textScale >= LatticeMetrics.maximumTextScale ? "Text is already at the largest supported size" : "Increase interface text size")
            Button("Make Text Smaller") { session.decreaseTextScale() }
                .keyboardShortcut("-", modifiers: [.command])
                .disabled(session.textScale <= LatticeMetrics.minimumTextScale)
                .help(session.textScale <= LatticeMetrics.minimumTextScale ? "Text is already at the smallest supported size" : "Decrease interface text size")
            Button("Actual Size") { session.resetTextScale() }
                .keyboardShortcut("0", modifiers: [.command])
                .disabled(session.textScale == 1)
                .help(session.textScale == 1 ? "Text is already at actual size" : "Restore the default interface text size")
        }

        CommandMenu("Assistant") {
            Button("Send to Assistant") { actions?.create() }
                .keyboardShortcut(.return, modifiers: [.command])
                .disabled(actions?.canCreate != true)
                .help(actions?.canCreate == true ? "Send the current brief or question" : "Enter a brief or wait for the active turn to finish")
            Button("Try Again") { actions?.tryAgain() }
                .disabled(actions?.canTryAgain != true)
                .help(actions?.canTryAgain == true ? "Repeat the archived request" : "Select a reproducible completed version first")
            Divider()
            Button("Refresh Design Versions") { actions?.refresh() }
                .keyboardShortcut("r", modifiers: [.command])
                .disabled(actions == nil)
                .help(actions == nil ? "Open or focus a design document first" : "Refresh design versions")
            Button("Stop Assistant or Version Watch") { actions?.stopWatching() }
                .disabled(actions?.canStopWatching != true)
                .help("Stops local monitoring only. The server may continue.")
        }

        CommandGroup(replacing: .help) {
            Button("Lattice Help") {
                openWindow(id: "lattice-help")
            }
            .keyboardShortcut("?", modifiers: [.command])
            Button("Copy Diagnostics") { actions?.copyDiagnostics() }
                .disabled(actions == nil)
                .help(actions == nil ? "Open or focus a design document first" : "Copy nonsensitive workspace diagnostics")
        }
    }
}

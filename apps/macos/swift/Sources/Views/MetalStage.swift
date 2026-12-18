import AppKit
import SwiftUI

struct MetalStage: View {
    @ObservedObject var store: WorkspaceStore
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency

    var body: some View {
        ZStack {
            LatticeTheme.viewport

            MetalViewportRepresentable(model: store.viewport)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .accessibilityRepresentation {
                    ModelAccessibilityRepresentation(store: store)
                }

            if !store.viewport.hasGeometry {
                primaryStageState
            }

            if store.isDropTargeted {
                dropTarget
            }

            VStack(spacing: 0) {
                HStack(alignment: .top, spacing: LatticeMetrics.spacingS) {
                    if let breadcrumb = selectionBreadcrumb {
                        Label(breadcrumb, systemImage: "scope")
                            .padding(.horizontal, LatticeMetrics.spacingXS)
                            .padding(.vertical, LatticeMetrics.spacingXXS)
                            .background(
                                (reduceTransparency || Goal9Fixture.forcesAccessibilityPresentation)
                                    ? AnyShapeStyle(LatticeTheme.contentBackground)
                                    : AnyShapeStyle(.regularMaterial),
                                in: Capsule()
                            )
                            .accessibilityLabel("Current selection, \(breadcrumb)")
                    }
                    Spacer()
                    if store.viewport.hasGeometry,
                       store.displayedModelVersion?.runID != nil
                    {
                        generatedContentControls
                    }
                    stageCameraControls
                }
                .padding(.horizontal, LatticeMetrics.spacingS)
                .padding(.top, LatticeMetrics.spacingXS)
                Spacer()
                stageStatusAndNotice
                WorkspaceStatusBar(store: store)
            }
        }
        .dropDestination(for: URL.self) { urls, _ in
            let accepted = !urls.isEmpty && urls.allSatisfy(WorkspaceStore.isSTL)
            if accepted {
                store.perform { _ = await $0.importDroppedURLs(urls) }
            } else {
                store.inlineError = "Drop STL files on the model stage. Use Attach for other reference files."
            }
            return accepted
        } isTargeted: { targeted in
            store.setDropTargeted(targeted)
        }
    }

    private var generatedContentControls: some View {
        HStack(spacing: LatticeMetrics.spacingS) {
            Label("AI-generated", systemImage: "sparkles")
                .font(.caption)
                .foregroundStyle(LatticeTheme.secondary)

            Button("Adjust") {
                store.reduceChat(.setDraft("Adjust this design: "))
                store.focusAssistantComposer()
            }
            .buttonStyle(.borderless)
            .help("Describe a correction to this generated result")

            Button("Retry") {
                store.perform { await $0.tryAgain() }
            }
            .buttonStyle(.borderless)
            .disabled(!store.canTryAgain)
            .help(store.canTryAgain ? "Retry this generated result" : "Retry is unavailable for this selection")
        }
        .padding(.horizontal, LatticeMetrics.spacingXS)
        .frame(minHeight: 28)
        .latticeGlass(cornerRadius: LatticeMetrics.radiusM)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Generated content corrections")
    }

    private var stageCameraControls: some View {
        HStack(spacing: LatticeMetrics.spacingXXS) {
            Button {
                store.viewport.fit()
            } label: {
                Image(systemName: "viewfinder")
            }
            .disabled(!store.viewport.hasGeometry)
            .help(store.viewport.hasGeometry ? "Fit Model (F)" : "Fit is available after a model loads")
            .accessibilityLabel("Fit Model")

            Menu {
                ForEach(StandardOrientation.allCases) { orientation in
                    Button(orientation.title) { store.orientation = orientation }
                }
            } label: {
                Image(systemName: "cube")
            }
            .disabled(!store.viewport.hasGeometry)
            .help(store.viewport.hasGeometry ? "Standard View" : "Standard views are available after a model loads")
            .accessibilityLabel("Standard View")

            Toggle(isOn: $store.wireframe) {
                Image(systemName: "cube.transparent")
            }
            .toggleStyle(.button)
            .tint(LatticeTheme.secondary)
            .disabled(!store.viewport.hasGeometry)
            .help(store.viewport.hasGeometry ? "Show triangle edges on lower-density models; dense meshes remain shaded" : "Wireframe is available after a model loads")
            .accessibilityLabel("Wireframe")
        }
        .controlSize(.regular)
        .padding(LatticeMetrics.spacingXXS)
        .background(
            (reduceTransparency || Goal9Fixture.forcesAccessibilityPresentation)
                ? AnyShapeStyle(LatticeTheme.contentBackground)
                : AnyShapeStyle(.regularMaterial),
            in: RoundedRectangle(cornerRadius: LatticeMetrics.radiusM)
        )
        .overlay {
            RoundedRectangle(cornerRadius: LatticeMetrics.radiusM)
                .stroke(LatticeTheme.separator, lineWidth: LatticeMetrics.hairline)
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Model camera controls")
    }

    @ViewBuilder
    private var primaryStageState: some View {
        switch store.viewport.presentationState {
        case .initializing:
            VStack(spacing: LatticeMetrics.spacingS) {
                ProgressView()
                Text("Starting the native Metal stage")
            }
            .accessibilityElement(children: .combine)

        case .empty:
            ContentUnavailableView {
                Label("No model yet", systemImage: "cube.transparent")
            } description: {
                Text("Describe a part in Assistant, or open an STL to inspect locally. Drag to orbit, Option-drag to pan, and scroll to zoom.")
            } actions: {
                Button("Describe a Design") { store.focusAssistantComposer() }
                    .buttonStyle(.bordered)
                Button("Open STL…") { store.perform { await $0.importSTLFromPanel() } }
            }

        case let .preparing(message):
            VStack(spacing: LatticeMetrics.spacingS) {
                ProgressView()
                Text(message)
            }
            .accessibilityElement(children: .combine)
            .accessibilityLabel(message)

        case .ready:
            EmptyView()

        case let .failed(message):
            ContentUnavailableView {
                Label("Model unavailable", systemImage: "exclamationmark.triangle")
            } description: {
                Text(message).textSelection(.enabled)
            } actions: {
                Button("Choose Another STL…") {
                    store.perform { await $0.importSTLFromPanel() }
                }
                Button("Copy Details") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(message, forType: .string)
                }
            }
        }
    }

    private var dropTarget: some View {
        VStack(spacing: LatticeMetrics.spacingS) {
            Image(systemName: "arrow.down.doc")
                .font(.largeTitle)
            Text("Import STL into this design")
                .latticeText(.contextTitle)
            Text("Dropping files loads them locally and never starts generation.")
                .foregroundStyle(.secondary)
        }
        .padding(LatticeMetrics.spacingXL)
        .background(stageOverlayBackgroundStyle)
        .overlay {
            ConcentricRectangle()
                .stroke(.primary, style: StrokeStyle(lineWidth: 2, dash: [8, 6]))
        }
        .accessibilityLabel("Drop target. Import STL into this design without submitting.")
    }

    @ViewBuilder
    private var stageStatusAndNotice: some View {
        if store.viewport.hasGeometry {
            switch store.viewport.presentationState {
            case let .preparing(message):
                StageInlineStatus(symbolName: "arrow.triangle.2.circlepath", message: "\(message). The current model remains available.")
            case let .failed(message):
                StageInlineStatus(symbolName: "exclamationmark.triangle", message: "\(message) The prior model remains visible.")
            default:
                EmptyView()
            }
        }

        if let notice = store.notice {
            HStack(spacing: LatticeMetrics.spacingXS) {
                Image(systemName: notice.kind == .error ? "exclamationmark.triangle" : "info.circle")
                Text(notice.message)
                    .lineLimit(3)
                Spacer(minLength: LatticeMetrics.spacingS)
                if let actionTitle = notice.actionTitle {
                    Button(actionTitle) { handleNoticeAction(actionTitle) }
                }
                Button {
                    store.clearNotice()
                } label: {
                    Image(systemName: "xmark")
                }
                .buttonStyle(.borderless)
                .help("Dismiss")
            }
            .padding(LatticeMetrics.spacingS)
            .background(stageOverlayBackgroundStyle)
            .overlay(alignment: .top) { Divider() }
            .accessibilityElement(children: .contain)
        }
    }

    private var stageOverlayBackgroundStyle: AnyShapeStyle {
        if reduceTransparency || Goal9Fixture.forcesAccessibilityPresentation {
            return AnyShapeStyle(LatticeTheme.contentBackground)
        }
        return AnyShapeStyle(.regularMaterial)
    }

    private var selectionBreadcrumb: String? {
        if let object = store.selectedObject { return object.name }
        if let evidence = store.selectedEvidence { return evidence.requirement }
        if let artifact = store.selectedArtifact { return artifact.name }
        if store.selection?.kind == .version { return store.selectedVersion?.displayName }
        return nil
    }

    private func handleNoticeAction(_ title: String) {
        switch title {
        case "Inspect Evidence": store.showEvidence()
        case "Choose Another File…": store.perform { await $0.importSTLFromPanel() }
        case "Refresh": store.perform { await $0.refresh() }
        case "Reload Values": store.perform { await $0.loadEditTargets() }
        case "Reconnect": store.perform { await $0.reconnectAssistantTurn() }
        case "Reveal": store.revealLastSavedItem()
        default: break
        }
    }
}

private struct StageInlineStatus: View {
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency

    let symbolName: String
    let message: String

    private var backgroundStyle: AnyShapeStyle {
        if reduceTransparency || Goal9Fixture.forcesAccessibilityPresentation {
            return AnyShapeStyle(LatticeTheme.contentBackground)
        }
        return AnyShapeStyle(.regularMaterial)
    }

    var body: some View {
        HStack(spacing: LatticeMetrics.spacingXS) {
            Image(systemName: symbolName)
            Text(message).lineLimit(3)
        }
        .padding(LatticeMetrics.spacingS)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(backgroundStyle)
        .overlay(alignment: .top) { Divider() }
        .accessibilityElement(children: .combine)
    }
}

private struct ModelAccessibilityRepresentation: View {
    @ObservedObject var store: WorkspaceStore

    var body: some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingXS) {
            Text("Model Stage")
                .latticeText(.section)
            if let version = store.displayedModelVersion {
                Text(version.displayName)
                StatusLabel(presentation: StatusPresentation.version(version))
                if store.selectedVersion?.id != version.id {
                    Text("Prior valid model shown because the selected version has no viewable STL.")
                }
                if version.objects.isEmpty {
                    Text(store.viewport.hasGeometry ? "Model geometry is loaded; structured part data is unavailable." : "No viewable objects are available.")
                } else {
                    ForEach(version.objects) { object in
                        let objectSelection = WorkspaceSelection.object(
                            object.id,
                            versionID: version.id
                        )
                        let isSelected = store.selection == objectSelection
                        Button {
                            store.selection = objectSelection
                        } label: {
                            Label(
                                "\(object.name), \(object.kind), \(object.isVisible ? "visible" : "hidden")",
                                systemImage: object.isVisible ? "eye" : "eye.slash"
                            )
                        }
                        .accessibilityValue(
                            "\(object.boundsSummary ?? "Dimensions unavailable"). \(isSelected ? "Selected" : "Not selected")."
                        )
                        .accessibilityAddTraits(isSelected ? .isSelected : [])
                    }
                }
            } else {
                Text("No version selected")
            }
            Button("Fit Model") { store.viewport.fit() }
                .disabled(!store.viewport.hasGeometry)
                .help(store.viewport.hasGeometry ? "Fit the model in the Stage" : "Fit is available after a model loads")
            Menu("Orbit Model") {
                Button("Orbit Left") { store.viewport.orbitBy(deltaX: -18, deltaY: 0) }
                Button("Orbit Right") { store.viewport.orbitBy(deltaX: 18, deltaY: 0) }
                Button("Orbit Up") { store.viewport.orbitBy(deltaX: 0, deltaY: -18) }
                Button("Orbit Down") { store.viewport.orbitBy(deltaX: 0, deltaY: 18) }
            }
            .disabled(!store.viewport.hasGeometry)
            .help(store.viewport.hasGeometry ? "Orbit the model in fixed steps" : "Orbit is available after a model loads")
            Menu("Pan Model") {
                Button("Pan Left") { store.viewport.panBy(deltaX: -16, deltaY: 0) }
                Button("Pan Right") { store.viewport.panBy(deltaX: 16, deltaY: 0) }
                Button("Pan Up") { store.viewport.panBy(deltaX: 0, deltaY: -16) }
                Button("Pan Down") { store.viewport.panBy(deltaX: 0, deltaY: 16) }
            }
            .disabled(!store.viewport.hasGeometry)
            .help(store.viewport.hasGeometry ? "Pan the model in fixed steps" : "Pan is available after a model loads")
            HStack {
                Button("Zoom In") { store.viewport.zoomBy(logarithmicDelta: 0.12) }
                Button("Zoom Out") { store.viewport.zoomBy(logarithmicDelta: -0.12) }
            }
            .disabled(!store.viewport.hasGeometry)
            .help(store.viewport.hasGeometry ? "Zoom the model in fixed steps" : "Zoom is available after a model loads")
            Menu("Standard View") {
                ForEach(StandardOrientation.allCases) { orientation in
                    Button(orientation.title) { store.orientation = orientation }
                }
            }
            .disabled(!store.viewport.hasGeometry)
            .help(store.viewport.hasGeometry ? "Choose a standard model view" : "Standard views are available after a model loads")
            Toggle("Wireframe", isOn: $store.wireframe)
                .disabled(!store.viewport.hasGeometry)
                .help(store.viewport.hasGeometry ? "Show triangle edges on lower-density models; dense meshes remain shaded" : "Wireframe is available after a model loads")
        }
        .accessibilityElement(children: .contain)
    }
}

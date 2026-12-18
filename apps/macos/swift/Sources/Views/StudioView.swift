import AppKit
import SwiftUI

@MainActor
struct StudioView: View {
    @EnvironmentObject private var session: AppSession
    @StateObject private var store: WorkspaceStore
    @StateObject private var historyWindowPresenter = HistoryWindowPresenter()
    @State private var designMapSearchText = ""

    init(document: LatticeProjectDocument, documentURL: URL?) {
        _store = StateObject(wrappedValue: WorkspaceStore(
            document: document,
            documentURL: documentURL
        ))
    }

    init(store: WorkspaceStore) {
        _store = StateObject(wrappedValue: store)
    }

    var body: some View {
        Group {
            if isUIFixture {
                unifiedWorkspace
                    .sheet(isPresented: $store.isHistoryWorkspacePresented) {
                        HistoryWorkspaceView(
                            state: store.history,
                            actions: .unavailable
                        )
                        .latticeText(.body)
                        .environment(\.latticeTextScale, historyTextScale)
                    }
            } else {
                unifiedWorkspace
            }
        }
        .onAppear {
            session.register(store)
            if store.isHistoryWorkspacePresented, !isUIFixture {
                presentHistoryWindow()
            }
        }
        .focusedSceneValue(\.workspaceCommands, commandActions)
        .background {
            WindowLifecycleObserver {
                Task {
                    await store.close()
                    session.unregister(store)
                }
            }
        }
        .externalOpenRouting()
        .task {
            guard ProcessInfo.processInfo.environment["LATTICE_UI_FIXTURE"] == nil else { return }
            let importBatch = session.claimImports(for: store.id)
            store.perform { store in
                if let importBatch {
                    let completion = await store.importSTL(importBatch.imports)
                    session.completeImport(id: importBatch.id, completion: completion)
                }
                await store.start()
            }
        }
        .task {
            guard ProcessInfo.processInfo.environment["LATTICE_UI_FIXTURE"] == nil else {
                return
            }
            while !Task.isCancelled {
                do {
                    try await Task.sleep(for: .seconds(5))
                } catch {
                    return
                }
                await store.refreshRuntimeReachability()
            }
        }
        .onChange(of: session.importGeneration) { _, _ in
            guard let importBatch = session.claimImports(for: store.id) else { return }
            store.perform { store in
                let completion = await store.importSTL(importBatch.imports)
                session.completeImport(id: importBatch.id, completion: completion)
            }
        }
        .onChange(of: store.isHistoryWorkspacePresented) { _, isPresented in
            if isPresented, !isUIFixture {
                presentHistoryWindow()
            }
        }
        .onChange(of: store.forgeFocusGeneration) { _, _ in
            store.setInspectorPresented(true, manually: false)
        }
    }

    private var historyTextScale: Double {
        isUIFixture ? store.textScale : session.textScale
    }

    private var isUIFixture: Bool {
        ProcessInfo.processInfo.environment["LATTICE_UI_FIXTURE"] != nil
    }

    private var advancedWorkspace: some View {
        NavigationSplitView(columnVisibility: $store.navigationVisibility) {
            DesignMapSidebar(store: store, searchText: $designMapSearchText)
                .navigationSplitViewColumnWidth(
                    min: LatticeMetrics.sidebarMinimum,
                    ideal: LatticeMetrics.sidebarIdeal,
                    max: LatticeMetrics.sidebarMaximum
                )
        } detail: {
            VStack(spacing: 0) {
                WorkspaceJumpBar(store: store)
                Divider()
                MetalStage(store: store)
                    .frame(minWidth: LatticeMetrics.stageMinimum)
                    .clipped()
            }
            // Keep the complete detail surface continuous behind the system-owned
            // floating inspector chrome. This extends content, not Liquid Glass.
            .backgroundExtensionEffect()
            .inspector(isPresented: store.inspectorBinding) {
                AdvancedInspector(store: store, openHistory: historyOpenAction)
                    .inspectorColumnWidth(
                        min: LatticeMetrics.inspectorMinimum,
                        ideal: LatticeMetrics.inspectorIdeal,
                        max: LatticeMetrics.inspectorMaximum
                    )
            }
        }
        .navigationSplitViewStyle(.balanced)
        .onGeometryChange(for: Double.self) { proxy in
            proxy.size.width
        } action: { width in
            adapt(to: width)
        }
        .frame(
            minWidth: LatticeMetrics.windowMinimumWidth,
            minHeight: LatticeMetrics.windowMinimumHeight
        )
        .environment(\.latticeTextScale, session.textScale)
        .navigationTitle(store.designName)
        .toolbar {
            ToolbarItem(id: "activity", placement: .principal) {
                WorkspaceActivityArea(store: store)
            }

            ToolbarItem(id: "design-history", placement: .primaryAction) {
                Button(action: presentHistoryWindow) {
                    Label("Design History", systemImage: "clock.arrow.circlepath")
                }
                .help("Open Design History (Command-Shift-H)")
                .accessibilityHint("Opens local branches, commits, comparisons, remotes, and operation status in a separate window")
            }

            ToolbarItem(id: "evidence", placement: .primaryAction) {
                Button {
                    store.toggleInspector()
                } label: {
                    Label(inspectorActionTitle, systemImage: "sidebar.trailing")
                }
                .help(inspectorActionTitle)
                .accessibilityLabel(inspectorActionTitle)
            }
        }
        .focusedSceneValue(\.workspacePresentation, WorkspacePresentationActions(switchMode: { mode in
            store.chooseMode(mode)
        }))
    }

    private var unifiedWorkspace: some View {
        advancedWorkspace
            .onAppear {
                // Mode choice remains persisted for document migration/history,
                // but the native workspace is now one continuous surface.
                if !store.isModeChosen { store.modeChoice = .complete(store.mode) }
            }
    }

    private var commandActions: WorkspaceCommandActions {
        WorkspaceCommandActions(
            canCreate: store.canSendAssistant,
            canTryAgain: store.canTryAgain,
            canStopWatching: store.chat.activeTurnID != nil
                || !store.pendingAssistantSubmissionIDs.isEmpty
                || (store.selectedVersion?.monitoring == true
                    && store.selectedVersion?.runID != nil),
            canExport: hasSelectedExport,
            canFit: store.viewport.hasGeometry && store.viewport.isKeyboardFocused,
            canUseViewport: store.viewport.hasGeometry,
            canNudgeViewport: store.viewport.hasGeometry && store.viewport.isKeyboardFocused,
            wireframe: store.wireframe,
            importSTL: {
                store.perform { await $0.importSTLFromPanel() }
            },
            exportSelected: {
                let multiple = store.multipleSelectionCount > 1
                store.perform { workspace in
                    if multiple {
                        await workspace.saveMultipleSelectedArtifacts()
                    } else {
                        await workspace.saveSelectedArtifact()
                    }
                }
            },
            downloadPackage: {
                store.perform { await $0.downloadSelectedPackage() }
            },
            toggleSidebar: store.toggleSidebar,
            toggleInspector: store.toggleInspector,
            openHistory: presentHistoryWindow,
            focusForgeShelf: store.focusForgeShelf,
            create: {
                store.perform { await $0.submitAssistantTurn() }
            },
            tryAgain: {
                store.perform { await $0.tryAgain() }
            },
            refresh: {
                store.perform { await $0.refresh() }
            },
            stopWatching: {
                store.perform { await $0.stopWatching() }
            },
            fit: store.viewport.fit,
            orbit: { deltaX, deltaY in
                store.viewport.orbitBy(deltaX: deltaX, deltaY: deltaY)
            },
            pan: { deltaX, deltaY in
                store.viewport.panBy(deltaX: deltaX, deltaY: deltaY)
            },
            zoom: { logarithmicDelta in
                store.viewport.zoomBy(logarithmicDelta: logarithmicDelta)
            },
            setOrientation: { orientation in
                store.orientation = orientation
            },
            toggleWireframe: {
                store.wireframe.toggle()
            },
            copyDiagnostics: store.copyDiagnostics
        )
    }

    private var hasSelectedExport: Bool {
        store.selectedItems.contains { $0.kind == .export }
    }

    private var inspectorActionTitle: String {
        store.isInspectorPresented ? "Hide Evidence" : "Show Evidence"
    }

    private var historyOpenAction: @MainActor @Sendable () -> Void {
        let usesFixtureSheet = isUIFixture
        let textScale = historyTextScale
        return { @MainActor [store, historyWindowPresenter] in
            store.openHistoryWorkspace()
            guard !usesFixtureSheet else { return }
            historyWindowPresenter.present(
                store: store,
                textScale: textScale,
                actionsAvailable: true
            )
        }
    }

    private func presentHistoryWindow() {
        historyOpenAction()
    }

    private func adapt(to width: Double) {
        guard width > 0 else { return }
        store.adapt(to: width)
    }
}

private struct WorkspaceActivityArea: View {
    @ObservedObject var store: WorkspaceStore

    var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { timeline in
            HStack(spacing: LatticeMetrics.spacingS) {
                if isActive {
                    ProgressView()
                        .controlSize(.small)
                        .accessibilityHidden(true)
                }
                Text(title)
                    .font(.caption.weight(.semibold))
                    .lineLimit(1)
                Divider()
                    .frame(height: 14)
                ViewThatFits(in: .horizontal) {
                    activityDetail(detail(at: timeline.date))
                    activityDetail(compactDetail(at: timeline.date))
                    activityDetail(minimalDetail(at: timeline.date))
                }
            }
            .frame(minWidth: 250, idealWidth: 340, maxWidth: 440)
            .accessibilityElement(children: .combine)
            .accessibilityLabel("Workspace activity: \(title), \(detail(at: timeline.date))")
        }
    }

    private var isActive: Bool {
        store.chat.activeTurnID != nil || store.activeVersion != nil
    }

    private var title: String {
        if let telemetry = store.turnTelemetry {
            return switch telemetry.phase {
            case .done: "Report"
            case .failed: "Aborted"
            case .planning: "Planning"
            case .building: "Building"
            case .verifying: "Verifying"
            }
        }
        return isActive ? "Working" : "Ready"
    }

    private func activityDetail(_ value: String) -> some View {
        Text(value)
            .font(.caption)
            .foregroundStyle(LatticeTheme.secondary)
            .lineLimit(1)
            .fixedSize(horizontal: true, vertical: false)
    }

    private func compactDetail(at date: Date) -> String {
        guard let telemetry = store.turnTelemetry else {
            return detail(at: date)
        }
        var values: [String] = []
        if let elapsed = telemetry.elapsed(at: date) {
            values.append(duration(elapsed))
        }
        if let cost = telemetry.costUSD {
            values.append(cost.formatted(.currency(code: "USD")))
        }
        if values.isEmpty, let operations = telemetry.operationCount {
            values.append("\(operations.formatted()) operations")
        }
        return values.isEmpty ? title : values.joined(separator: " · ")
    }

    private func minimalDetail(at date: Date) -> String {
        guard let telemetry = store.turnTelemetry else { return title }
        if let cost = telemetry.costUSD {
            return cost.formatted(.currency(code: "USD"))
        }
        if let elapsed = telemetry.elapsed(at: date) {
            return duration(elapsed)
        }
        return title
    }

    private func detail(at date: Date) -> String {
        if let telemetry = store.turnTelemetry {
            var values: [String] = []
            let activeActivity: String? = store.chat.activities.reversed().compactMap { activity in
                guard !activity.isComplete else { return nil }
                return userFacingActivity(activity.title)
            }.first
            let latestStatus: String? = store.chat.messages.reversed().compactMap { message in
                guard message.role == .status else { return nil }
                return userFacingActivity(message.text)
            }.first
            if let activity = activeActivity ?? latestStatus {
                values.append(activity)
            }
            if let elapsed = telemetry.elapsed(at: date) {
                values.append("elapsed \(duration(elapsed))")
            }
            if let tokens = telemetry.consumedTokens {
                values.append("\(tokens.formatted()) tokens consumed")
            }
            if telemetry.phase == .verifying,
               let completed = telemetry.completedSteps,
               let total = telemetry.totalSteps,
               total > 0
            {
                values.append("\(completed) of \(total) checks")
            } else if let operations = telemetry.operationCount {
                values.append("\(operations.formatted()) operations recorded")
            }
            if let cost = telemetry.costUSD {
                values.append(cost.formatted(.currency(code: "USD")))
            }
            if values.isEmpty, let outcome = telemetry.outcome, !outcome.isEmpty {
                values.append(outcome)
            }
            return values.isEmpty ? "Waiting for a server status update" : values.joined(separator: " · ")
        }
        if let date = store.selectedVersion?.finishedAt ?? store.selectedVersion?.createdAt {
            return date.formatted(date: .abbreviated, time: .shortened)
        }
        return store.assistantAvailability.title
    }

    private func userFacingActivity(_ rawValue: String) -> String? {
        let value = rawValue.trimmingCharacters(in: .whitespacesAndNewlines)
        switch value.lowercased() {
        case "", "intake_recorded": return nil
        case "starting an engineering tool": return "Starting engineering tool"
        case "failed": return "Tool attempt failed"
        case "pass", "passed": return "Tool step completed"
        case "validation completed": return "Validation completed"
        case "planning", "plan_started": return "Planning the design"
        case "building", "generation_started": return "Building native geometry"
        case "verifying", "verification_started": return "Checking requirements"
        default:
            return value.contains("_") ? nil : value
        }
    }

    private func duration(_ interval: TimeInterval) -> String {
        let seconds = Int(max(interval, 0).rounded())
        if seconds < 60 { return "\(seconds)s" }
        let minutes = seconds / 60
        let remainder = seconds % 60
        return remainder == 0 ? "\(minutes)m" : "\(minutes)m \(remainder)s"
    }
}

private struct WorkspaceJumpBar: View {
    @ObservedObject var store: WorkspaceStore
    @State private var navigationHistory: [WorkspaceSelection] = []
    @State private var navigationIndex = 0
    @State private var isNavigatingHistory = false

    var body: some View {
        HStack(spacing: LatticeMetrics.spacingXS) {
            Button {
                store.toggleSidebar()
            } label: {
                Image(systemName: "square.grid.2x2")
                    .frame(width: 20, height: 20)
            }
            .buttonStyle(.borderless)
            .help("Show or hide Design Map")
            .accessibilityLabel("Toggle Design Map")

            Button(action: goBack) {
                Image(systemName: "chevron.backward")
                    .frame(width: 20, height: 20)
            }
            .buttonStyle(.borderless)
            .disabled(navigationIndex <= 0)
            .help("Go to previous selection")
            .accessibilityLabel("Previous Selection")

            Button(action: goForward) {
                Image(systemName: "chevron.forward")
                    .frame(width: 20, height: 20)
            }
            .buttonStyle(.borderless)
            .disabled(navigationHistory.isEmpty || navigationIndex >= navigationHistory.count - 1)
            .help("Go to next selection")
            .accessibilityLabel("Next Selection")

            Divider()
                .frame(height: 16)

            ScrollView(.horizontal) {
                HStack(spacing: LatticeMetrics.spacingXS) {
                    Button(store.designName) { store.selection = .design }
                        .buttonStyle(.plain)
                        .lineLimit(1)
                    if let version = selectedVersionBreadcrumb {
                        Image(systemName: "chevron.right")
                            .font(.caption2)
                            .foregroundStyle(LatticeTheme.tertiary)
                            .accessibilityHidden(true)
                        Button(version.displayName) {
                            store.selection = .version(version.id)
                        }
                        .buttonStyle(.plain)
                        .lineLimit(1)
                    }
                    if let leaf = selectedLeafBreadcrumb {
                        Image(systemName: "chevron.right")
                            .font(.caption2)
                            .foregroundStyle(LatticeTheme.tertiary)
                            .accessibilityHidden(true)
                        Text(leaf)
                            .lineLimit(1)
                    }
                }
            }
            .scrollIndicators(.hidden)

            Spacer(minLength: LatticeMetrics.spacingS)

            Menu {
                Button("Focus Assistant") { store.focusAssistantComposer() }
                Button("Import STL…") { store.perform { await $0.importSTLFromPanel() } }
            } label: {
                Image(systemName: "plus")
                    .frame(width: 20, height: 20)
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .help("Add to this design")
            .accessibilityLabel("Add to Design")
        }
        .font(.callout)
        .padding(.horizontal, LatticeMetrics.spacingS)
        .frame(minHeight: 30)
        .background(LatticeTheme.surfacePanel)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Jump bar")
        .onAppear {
            if navigationHistory.isEmpty {
                navigationHistory = [store.selection ?? .design]
                navigationIndex = 0
            }
        }
        .onChange(of: store.selection) { _, selection in
            record(selection ?? .design)
        }
    }

    private var selectedVersionBreadcrumb: VersionRecord? {
        guard store.selection?.kind != .design else { return nil }
        return store.selectedVersion
    }

    private var selectedLeafBreadcrumb: String? {
        switch store.selection?.kind {
        case .object: store.selectedObject?.name
        case .evidence: store.selectedEvidence?.requirement
        case .export: store.selectedArtifact?.name
        case .design, .version, .none: nil
        }
    }

    private func record(_ selection: WorkspaceSelection) {
        guard !isNavigatingHistory else {
            isNavigatingHistory = false
            return
        }
        guard navigationHistory[safe: navigationIndex] != selection else { return }
        if navigationIndex + 1 < navigationHistory.count {
            navigationHistory.removeSubrange((navigationIndex + 1)..<navigationHistory.count)
        }
        navigationHistory.append(selection)
        navigationIndex = navigationHistory.count - 1
    }

    private func goBack() {
        guard navigationIndex > 0 else { return }
        navigationIndex -= 1
        navigate(to: navigationHistory[navigationIndex])
    }

    private func goForward() {
        guard navigationIndex + 1 < navigationHistory.count else { return }
        navigationIndex += 1
        navigate(to: navigationHistory[navigationIndex])
    }

    private func navigate(to selection: WorkspaceSelection) {
        isNavigatingHistory = true
        store.selection = selection
    }
}

struct WorkspaceStatusBar: View {
    @ObservedObject var store: WorkspaceStore

    var body: some View {
        HStack(spacing: LatticeMetrics.spacingS) {
            Image(systemName: selectionSymbol)
                .foregroundStyle(LatticeTheme.secondary)
                .accessibilityHidden(true)
            Text(selectionTitle)
                .lineLimit(1)
                .truncationMode(.middle)
            Spacer(minLength: LatticeMetrics.spacingS)
            Text("\(store.versions.count) \(store.versions.count == 1 ? "version" : "versions")")
                .foregroundStyle(LatticeTheme.secondary)
                .lineLimit(1)
        }
        .font(.caption)
        .padding(.horizontal, LatticeMetrics.spacingS)
        .frame(height: LatticeMetrics.statusBarHeight)
        .background(LatticeTheme.surfaceRecessed)
        .overlay(alignment: .top) { Divider() }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("Status: \(selectionTitle), \(store.versions.count) versions")
    }

    private var selectionTitle: String {
        if let object = store.selectedObject { return object.name }
        if let evidence = store.selectedEvidence { return evidence.requirement }
        if let artifact = store.selectedArtifact { return artifact.name }
        if let version = store.selectedVersion { return version.displayName }
        return store.designName
    }

    private var selectionSymbol: String {
        switch store.selection?.kind {
        case .object: "cube"
        case .version: "point.3.connected.trianglepath.dotted"
        case .evidence: "checkmark.seal"
        case .export: "square.and.arrow.up"
        case .design, .none: "doc.badge.gearshape"
        }
    }
}

@MainActor
private final class HistoryWindowPresenter: NSObject, ObservableObject, NSWindowDelegate {
    private var window: NSWindow?

    func present(store: WorkspaceStore, textScale: Double, actionsAvailable: Bool) {
        if let window {
            window.makeKeyAndOrderFront(nil)
            return
        }

        let rootView = HistoryWindowContent(
            store: store,
            actionsAvailable: actionsAvailable
        )
        .latticeText(.body)
        .environment(\.latticeTextScale, textScale)
        .latticeAppSurface()

        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 900, height: 620),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "Design History"
        window.contentViewController = NSHostingController(rootView: rootView)
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.setFrameAutosaveName("Lattice.DesignHistory.\(store.id)")
        window.center()
        window.makeKeyAndOrderFront(nil)
        self.window = window
    }

    func windowWillClose(_ notification: Notification) {
        guard let closingWindow = notification.object as? NSWindow,
              closingWindow === window
        else { return }
        window = nil
    }
}

private struct HistoryWindowContent: View {
    @ObservedObject var store: WorkspaceStore
    let actionsAvailable: Bool

    var body: some View {
        HistoryWorkspaceView(
            state: store.history,
            actions: actionsAvailable ? store.historyViewActions : .unavailable
        )
    }
}

private extension Collection {
    subscript(safe index: Index) -> Element? {
        indices.contains(index) ? self[index] : nil
    }
}

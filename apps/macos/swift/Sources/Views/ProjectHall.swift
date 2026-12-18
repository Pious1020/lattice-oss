import AppKit
import SwiftUI

struct ProjectHall: View {
    @Environment(\.newDocument) private var newDocument
    @Environment(\.openDocument) private var openDocument
    @Environment(\.dismissWindow) private var dismissWindow
    @EnvironmentObject private var session: AppSession
    @State private var recentProjects: [URL] = []
    @State private var openError: String?
    @State private var selectedRecent: URL?

    var body: some View {
        // Xcode's welcome window: a fixed, non-resizable panel split into a
        // centred action column and a lighter recents panel. Copper does the job
        // Xcode's blue does — it marks the glyphs and the active row, clearly
        // visible, but never fills a large area.
        HStack(spacing: 0) {
            actionsColumn
                .frame(width: 420)
                .latticePane(fill: LatticeTheme.surfaceRecessed, separators: .trailing)
            recentsColumn
                .frame(maxWidth: .infinity)
                .latticePane(fill: LatticeTheme.surfacePanel)
        }
        .frame(width: 760, height: 460)
        .background {
            if ProcessInfo.processInfo.environment["LATTICE_UI_FIXTURE"]?.lowercased() == "welcome" {
                Goal9FixtureCaptureProbe(fixtureName: "welcome")
                    .frame(width: 0, height: 0)
                    .accessibilityHidden(true)
            }
        }
        .onAppear(perform: refreshRecents)
        .externalOpenRouting()
        .navigationTitle("Welcome to Lattice")
    }

    private var actionsColumn: some View {
        VStack(spacing: 0) {
            Spacer(minLength: LatticeMetrics.spacingXXL)

            Image(systemName: "cube.transparent")
                .font(.system(size: 76, weight: .ultraLight))
                .foregroundStyle(LatticeTheme.secondary)
                .accessibilityHidden(true)

            Text("Lattice")
                .font(.system(size: 38, weight: .bold))
                .padding(.top, LatticeMetrics.spacingS)
            Text(versionSummary)
                .latticeText(.body)
                .foregroundStyle(LatticeTheme.secondary)
                .padding(.top, 1)

            Text("AI-generated geometry can be incomplete or wrong. Lattice keeps measured evidence separate from unwitnessed claims; verify every result before manufacturing.")
                .font(.caption)
                .foregroundStyle(LatticeTheme.secondary)
                .multilineTextAlignment(.center)
                .fixedSize(horizontal: false, vertical: true)
                .padding(.horizontal, LatticeMetrics.spacingXXL)
                .padding(.top, LatticeMetrics.spacingM)

            VStack(spacing: LatticeMetrics.spacingS) {
                welcomeAction(
                    symbol: "plus.square",
                    title: "Create New Design…",
                    hint: "Choose where to keep the project, then describe the part.",
                    prominent: true
                ) { Task { await createNewDesign() } }
                welcomeAction(
                    symbol: "square.and.arrow.down",
                    title: "Import Model…",
                    hint: "Bring in one or more STL models and inspect them locally."
                ) { Task { await importModel() } }
                welcomeAction(
                    symbol: "folder",
                    title: "Open Existing Design…",
                    hint: "Continue a saved .latticeproject package on your Mac."
                ) { Task { await openFromPanel() } }
            }
            .padding(.top, LatticeMetrics.spacingXXL)
            .padding(.horizontal, LatticeMetrics.spacingXXL)

            if let openError {
                Label(openError, systemImage: "exclamationmark.triangle")
                    .latticeText(.secondary)
                    .foregroundStyle(LatticeTheme.failure)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, LatticeMetrics.spacingXXL)
                    .padding(.top, LatticeMetrics.spacingM)
                    .accessibilityLabel("Could not open project. \(openError)")
            }

            Spacer(minLength: LatticeMetrics.spacingXXL)
        }
    }

    private func welcomeAction(
        symbol: String,
        title: String,
        hint: String,
        prominent: Bool = false,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            HStack(spacing: LatticeMetrics.spacingS) {
                Image(systemName: symbol)
                    .font(.system(size: 15, weight: .regular))
                    .foregroundStyle(LatticeTheme.secondary)
                    .frame(width: 20)
                    .accessibilityHidden(true)
                Text(title)
                    .latticeText(.section)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, LatticeMetrics.spacingM)
            .frame(height: 40)
            .contentShape(Rectangle())
        }
        .hallActionStyle(prominent: prominent)
        .help(hint)
        .accessibilityLabel(title)
        .accessibilityHint(hint)
    }

    private var recentsColumn: some View {
        VStack(alignment: .leading, spacing: 0) {
            if recentProjects.isEmpty {
                Text("No Recent Designs")
                    .latticeText(.body)
                    .foregroundStyle(LatticeTheme.secondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                List(recentProjects, id: \.self, selection: $selectedRecent) { url in
                    HStack(spacing: LatticeMetrics.spacingS) {
                        Image(systemName: "shippingbox")
                            .foregroundStyle(LatticeTheme.secondary)
                            .accessibilityHidden(true)
                        VStack(alignment: .leading, spacing: 0) {
                            Text(url.deletingPathExtension().lastPathComponent)
                                .latticeText(.body)
                                .lineLimit(1)
                                .truncationMode(.middle)
                            Text(url.deletingLastPathComponent().path)
                                .latticeText(.caption)
                                .foregroundStyle(LatticeTheme.secondary)
                                .lineLimit(1)
                                .truncationMode(.head)
                        }
                        Spacer(minLength: 0)
                    }
                    .frame(height: 34)
                    .contentShape(Rectangle())
                    .onTapGesture(count: 2) { Task { await open(url) } }
                    .help(url.path)
                    .accessibilityLabel("Open recent design \(url.deletingPathExtension().lastPathComponent)")
                }
                .listStyle(.inset)
                .scrollContentBackground(.hidden)
            }
        }
    }

    private var versionSummary: String {
        let bundle = Bundle.main
        let short = bundle.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "1.0"
        let build = bundle.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "1"
        return "Version \(short) (\(build))"
    }

    /// Xcode asks where a new project should live before it opens one, so this
    /// does too. Writing the package up front means the design has a real home
    /// on disk from its first turn, rather than living as an untitled document
    /// that can be lost by closing a window.
    private func createNewDesign() async {
        guard let destination = await NativeFilePanels.saveDestination(
            suggestedName: "Untitled",
            contentType: .latticeProject
        ) else { return }
        do {
            try LatticeProjectDocument.createPackage(at: destination)
            await open(destination)
        } catch {
            openError = WorkspaceStore.scrub(error.localizedDescription)
        }
    }

    private func refreshRecents() {
        recentProjects = NSDocumentController.shared.recentDocumentURLs.filter { url in
            url.pathExtension.lowercased() == "latticeproject"
                && FileManager.default.fileExists(atPath: url.path)
        }
    }

    private func openFromPanel() async {
        guard let url = await NativeFilePanels.chooseProject() else { return }
        await open(url)
    }

    private func open(_ url: URL) async {
        do {
            try await openDocument(at: url)
            openError = nil
            refreshRecents()
            dismissWindow(id: "project-hall")
        } catch {
            openError = WorkspaceStore.scrub(error.localizedDescription)
        }
    }

    private func importModel() async {
        let urls = await NativeFilePanels.chooseSTLFiles()
        guard !urls.isEmpty else { return }
        do {
            let imports = try await WorkspaceStore.prepareSTLImports(urls: urls, validateMeshes: true)
            let document = LatticeProjectDocument()
            let ticket = session.enqueueImports(imports, for: document.runtimeWorkspaceID)
            newDocument { document }
            if case let .failure(message) = await session.waitForImport(id: ticket) {
                openError = message
            } else {
                openError = nil
                dismissWindow(id: "project-hall")
            }
        } catch {
            openError = WorkspaceStore.scrub(error.localizedDescription)
        }
    }

}

struct ExternalOpenRouter: ViewModifier {
    @Environment(\.newDocument) private var newDocument
    @ObservedObject private var session = AppSession.shared
    @State private var presentedAlert: ExternalOpenAlert?

    func body(content: Content) -> some View {
        content
            .onOpenURL { url in
                session.enqueueExternalOpenURL(url)
            }
            .onAppear {
                routePendingURLs()
                presentPendingAlert()
            }
            .onChange(of: session.externalOpenGeneration) { _, _ in
                routePendingURLs()
            }
            .onChange(of: session.externalOpenAlertGeneration) { _, _ in
                presentPendingAlert()
            }
            .onDisappear {
                dismissPresentedAlert()
            }
            .alert(
                "Could Not Open File",
                isPresented: Binding(
                    get: { presentedAlert != nil },
                    set: { if !$0 { dismissPresentedAlert() } }
                )
            ) {
                Button("OK", role: .cancel) {}
            } message: {
                Text(presentedAlert?.message ?? "The file could not be opened.")
            }
    }

    private func routePendingURLs() {
        guard let batch = session.claimExternalOpenBatch() else { return }
        let urls = batch.urls
        Task { @MainActor in
            var failures: [String] = []

            do {
                let imports = try await WorkspaceStore.prepareSTLImports(
                    urls: urls,
                    validateMeshes: true
                )
                let document = LatticeProjectDocument()
                let ticket = session.enqueueImports(
                    imports,
                    for: document.runtimeWorkspaceID
                )
                newDocument { document }
                switch await session.waitForImport(id: ticket) {
                case .success:
                    break
                case let .failure(message):
                    failures.append(message)
                }
            } catch {
                failures.append(WorkspaceStore.scrub(error.localizedDescription))
            }

            if failures.isEmpty {
                session.completeExternalRouting(id: batch.id)
            } else {
                session.completeExternalRouting(
                    id: batch.id,
                    errorMessage: failures.joined(separator: "\n")
                )
            }
        }
    }

    private func presentPendingAlert() {
        guard presentedAlert == nil else { return }
        presentedAlert = session.claimExternalOpenAlert()
    }

    private func dismissPresentedAlert() {
        guard let alert = presentedAlert else { return }
        presentedAlert = nil
        session.completeExternalOpenAlert(id: alert.id)
    }
}

extension View {
    func externalOpenRouting() -> some View {
        modifier(ExternalOpenRouter())
    }
}

private extension View {
    /// The Project Hall's two call-to-action weights. Exactly one action on
    /// this screen is prominent, per the HIG's instruction to reserve a colored
    /// control background for a single primary action.
    @ViewBuilder
    func hallActionStyle(prominent: Bool) -> some View {
        if prominent {
            buttonStyle(.glass)
        } else {
            buttonStyle(.glass)
        }
    }
}


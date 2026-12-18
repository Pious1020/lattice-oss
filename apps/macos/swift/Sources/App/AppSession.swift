import AppKit
import Foundation

struct ExternalOpenBatch: Identifiable {
    let id = UUID()
    let urls: [URL]
}

struct ExternalOpenAlert: Identifiable {
    let id = UUID()
    let message: String
}

struct PreparedSTLImport: Sendable {
    let source: ViewportMeshSource
    let bookmarkData: Data
}

struct PendingSTLImportBatch: Identifiable, Sendable {
    let id = UUID()
    let imports: [PreparedSTLImport]
}

enum STLImportCompletion: Sendable {
    case success
    case failure(String)
}

@MainActor
final class AppSession: ObservableObject {
    static let shared = AppSession()
    private static let textScaleDefaultsKey = "Lattice.TextScale"

    @Published private(set) var importGeneration = 0
    @Published private(set) var externalOpenGeneration = 0
    @Published private(set) var externalOpenAlertGeneration = 0
    @Published private(set) var textScale: Double {
        didSet { UserDefaults.standard.set(textScale, forKey: Self.textScaleDefaultsKey) }
    }
    private var pendingImports: [String: PendingSTLImportBatch] = [:]
    private var activeImportTickets: Set<UUID> = []
    private var claimedImportTickets: Set<UUID> = []
    private var completedImports: [UUID: STLImportCompletion] = [:]
    private var coalescedExternalOpenURLs: [URL] = []
    private var externalOpenCoalescingTask: Task<Void, Never>?
    private var pendingExternalBatches: [ExternalOpenBatch] = []
    private var externalOpenInFlight: UUID?
    private var pendingExternalOpenAlerts: [ExternalOpenAlert] = []
    private var externalOpenAlertInFlight: UUID?
    private var workspaces: [ObjectIdentifier: WeakWorkspaceStore] = [:]

    init(defaults: UserDefaults = .standard) {
        if defaults.object(forKey: Self.textScaleDefaultsKey) != nil {
            textScale = LatticeMetrics.clampedTextScale(defaults.double(forKey: Self.textScaleDefaultsKey))
        } else {
            textScale = 1
        }
    }

    func enqueueImports(_ imports: [PreparedSTLImport], for workspaceID: String) -> UUID {
        let batch = PendingSTLImportBatch(imports: imports)
        pendingImports[workspaceID] = batch
        activeImportTickets.insert(batch.id)
        importGeneration &+= 1
        return batch.id
    }

    func claimImports(for workspaceID: String) -> PendingSTLImportBatch? {
        guard let batch = pendingImports.removeValue(forKey: workspaceID),
              activeImportTickets.contains(batch.id)
        else { return nil }
        claimedImportTickets.insert(batch.id)
        return batch
    }

    func completeImport(id: UUID, completion: STLImportCompletion) {
        guard activeImportTickets.contains(id) else { return }
        completedImports[id] = completion
    }

    func waitForImport(id: UUID) async -> STLImportCompletion {
        let claimDeadline = ContinuousClock.now.advanced(by: .seconds(10))
        while !Task.isCancelled {
            if let completion = completedImports.removeValue(forKey: id) {
                activeImportTickets.remove(id)
                claimedImportTickets.remove(id)
                return completion
            }
            if !claimedImportTickets.contains(id), ContinuousClock.now >= claimDeadline {
                activeImportTickets.remove(id)
                completedImports.removeValue(forKey: id)
                pendingImports = pendingImports.filter { $0.value.id != id }
                return .failure("The STL document did not finish opening. No model was imported.")
            }
            try? await Task.sleep(for: .milliseconds(20))
        }
        activeImportTickets.remove(id)
        claimedImportTickets.remove(id)
        completedImports.removeValue(forKey: id)
        pendingImports = pendingImports.filter { $0.value.id != id }
        return .failure("The STL import was canceled before the document finished opening.")
    }

    func enqueueExternalOpenURL(_ url: URL) {
        // The DocumentGroup owns native .latticeproject routing. SwiftUI can
        // deliver the same URL to an already-presented scene, so do not turn a
        // successful native project open into a second, misleading alert.
        if url.pathExtension.lowercased() == "latticeproject" {
            return
        }
        guard WorkspaceStore.isSTL(url) else {
            enqueueExternalOpenAlert(
                "Lattice can open STL models and .latticeproject packages. This file type is not supported."
            )
            return
        }
        coalescedExternalOpenURLs.append(url)
        guard externalOpenCoalescingTask == nil else { return }
        externalOpenCoalescingTask = Task { @MainActor [weak self] in
            try? await Task.sleep(for: .milliseconds(40))
            guard let self, !Task.isCancelled else { return }
            self.flushExternalOpenURLs()
        }
    }

    func claimExternalOpenBatch() -> ExternalOpenBatch? {
        guard externalOpenInFlight == nil, !pendingExternalBatches.isEmpty else { return nil }
        let batch = pendingExternalBatches.removeFirst()
        externalOpenInFlight = batch.id
        return batch
    }

    func completeExternalRouting(
        id: UUID,
        errorMessage: String? = nil
    ) {
        guard externalOpenInFlight == id else { return }
        externalOpenInFlight = nil
        if let errorMessage {
            enqueueExternalOpenAlert(errorMessage)
        }
        if !pendingExternalBatches.isEmpty {
            externalOpenGeneration &+= 1
        }
    }

    private func flushExternalOpenURLs() {
        externalOpenCoalescingTask = nil
        guard !coalescedExternalOpenURLs.isEmpty else { return }
        pendingExternalBatches.append(ExternalOpenBatch(urls: coalescedExternalOpenURLs))
        coalescedExternalOpenURLs.removeAll()
        externalOpenGeneration &+= 1
    }

    func enqueueExternalOpenAlert(_ message: String) {
        pendingExternalOpenAlerts.append(ExternalOpenAlert(message: WorkspaceStore.scrub(message)))
        externalOpenAlertGeneration &+= 1
    }

    func claimExternalOpenAlert() -> ExternalOpenAlert? {
        guard externalOpenAlertInFlight == nil, !pendingExternalOpenAlerts.isEmpty else { return nil }
        let alert = pendingExternalOpenAlerts.removeFirst()
        externalOpenAlertInFlight = alert.id
        return alert
    }

    func completeExternalOpenAlert(id: UUID) {
        guard externalOpenAlertInFlight == id else { return }
        externalOpenAlertInFlight = nil
        if !pendingExternalOpenAlerts.isEmpty {
            externalOpenAlertGeneration &+= 1
        }
    }

    func register(_ store: WorkspaceStore) {
        workspaces[ObjectIdentifier(store)] = WeakWorkspaceStore(store)
        pruneClosedWorkspaces()
    }

    func unregister(_ store: WorkspaceStore) {
        workspaces.removeValue(forKey: ObjectIdentifier(store))
    }

    func closeAllWorkspaces() async {
        let stores = workspaces.values.compactMap(\.value)
        for store in stores {
            await store.close()
        }
        workspaces.removeAll()
    }

    func increaseTextScale() {
        textScale = LatticeMetrics.clampedTextScale(textScale + LatticeMetrics.textScaleStep)
    }

    func decreaseTextScale() {
        textScale = LatticeMetrics.clampedTextScale(textScale - LatticeMetrics.textScaleStep)
    }

    func resetTextScale() {
        textScale = 1
    }

    private func pruneClosedWorkspaces() {
        workspaces = workspaces.filter { $0.value.value != nil }
    }
}

@MainActor
private final class WeakWorkspaceStore {
    weak var value: WorkspaceStore?

    init(_ value: WorkspaceStore) {
        self.value = value
    }
}

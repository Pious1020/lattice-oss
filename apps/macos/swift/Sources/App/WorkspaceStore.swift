import AppKit
import Combine
import Foundation
import SwiftUI

enum RuntimeConnectionPresentation: Equatable, Sendable {
    case idle
    case connecting
    case ready(appOwned: Bool)
    case offline(String)

    var isReady: Bool {
        if case .ready = self { return true }
        return false
    }

    var title: String {
        switch self {
        case .idle: "Local"
        case .connecting: "Connecting"
        case .ready: "Ready"
        case .offline: "Offline"
        }
    }

    var symbolName: String {
        switch self {
        case .idle: "circle"
        case .connecting: "network"
        case .ready: "checkmark.circle"
        case .offline: "exclamationmark.triangle"
        }
    }
}

struct WorkspaceNotice: Equatable, Identifiable, Sendable {
    enum Kind: Sendable {
        case information
        case attention
        case error
    }

    let id = UUID()
    let kind: Kind
    let message: String
    let actionTitle: String?
}

enum PendingScalarValue: Equatable, Sendable {
    case boolean(Bool)
    case number(Double)
    case string(String)

    var JSON: JSONValue {
        switch self {
        case let .boolean(value):
            .object(["kind": .string("boolean"), "value": .bool(value)])
        case let .number(value):
            .object(["kind": .string("number"), "value": .number(value)])
        case let .string(value):
            .object(["kind": .string("string"), "value": .string(value)])
        }
    }
}

struct PendingEdit: Equatable, Identifiable, Sendable {
    var id: String { target.id }
    let target: EditTargetEvent
    var value: PendingScalarValue
}

enum PendingTransferIntent: Sendable {
    case view(
        versionID: String,
        artifactID: String,
        batchArtifactIDs: [String],
        selection: WorkspaceSelection?,
        selectionGeneration: UInt64,
        priorAvailability: ResourceAvailability
    )
    case save(
        versionID: String,
        artifactID: String,
        selection: WorkspaceSelection?,
        selectionGeneration: UInt64,
        priorAvailability: ResourceAvailability,
        destination: URL
    )
    case package(
        versionID: String,
        selection: WorkspaceSelection?,
        selectionGeneration: UInt64,
        destination: URL
    )
}

enum ReadRequestKey: Hashable, Sendable {
    case runDetails(String)
    case editTargets(String)
}

struct ReadRequestContext: Sendable {
    let key: ReadRequestKey
    let selection: WorkspaceSelection?
    let selectionGeneration: UInt64
}

struct SubmittedDraft: Sendable {
    let brief: String
    let startingPoint: StartingPoint
    let attachmentIDs: [String]
    let archivedAttachments: [AttachmentReference]
    let placeholderVersionID: String
    let clearForgeOnAcceptance: Bool
    let parentRunID: String?
    let parentGeneration: String?
}

@MainActor
final class WorkspaceStore: ObservableObject, Identifiable {
    let id: String
    let document: LatticeProjectDocument
    let documentURL: URL?
    let runtime: any RuntimeServing
    let viewport = MetalViewportModel()

    @Published var designName: String { didSet { persist() } }
    @Published var designSummary: String { didSet { persist() } }
    @Published var draftBrief: String {
        didSet {
            if !isHydrating,
               !isClearingAcceptedDraft,
               draftBrief != oldValue,
               resultReveal.versionID != nil
            {
                resultReveal.contextChanged = true
            }
            persist()
        }
    }
    @Published var attachments: [AttachmentReference] { didSet { persist() } }
    @Published var acceptedRequests: [AcceptedRequestSnapshot] { didSet { persist() } }
    @Published var versions: [VersionRecord] {
        didSet {
            syncHistoryRunToSelection()
            persist()
        }
    }
    @Published var selection: WorkspaceSelection? {
        didSet {
            guard selection != oldValue else { return }
            selectionGeneration &+= 1
            viewport.invalidatePendingReplacement()
            if !syncingSelection {
                syncingSelection = true
                selectedItems = selection.map { [$0] } ?? []
                syncingSelection = false
            }
            if !isApplyingViewportSelection {
                viewport.select(
                    selection,
                    focus: selection?.kind == .object
                )
            }
            if !isHydrating,
               let guardedVersion = resultReveal.versionID,
               selection?.versionID != guardedVersion
            {
                resultReveal.contextChanged = true
            }
            syncHistoryRunToSelection()
            persist()
            guard !isHydrating else { return }
            editTargets = []
            editTargetsRunID = nil
            editTargetsGeneration = nil
            let expectedSelection = selection
            let generation = selectionGeneration
            let revealInspector = selectionRevealOverride ?? true
            perform { store in
                await store.selectionDidChange(
                    expectedSelection: expectedSelection,
                    generation: generation,
                    revealInspector: revealInspector
                )
            }
        }
    }
    @Published var selectedItems: Set<WorkspaceSelection> {
        didSet {
            guard !syncingSelection, selectedItems != oldValue else { return }
            syncingSelection = true
            if selectedItems.isEmpty {
                selection = nil
            } else if let current = selection, selectedItems.contains(current) {
                selection = current
            } else {
                selection = selectedItems.sorted { $0.id < $1.id }.first
            }
            syncingSelection = false
            if selectedItems.count > 1 {
                setInspectorPresented(true, manually: false)
            }
        }
    }
    @Published var navigationVisibility: NavigationSplitViewVisibility {
        didSet { persist() }
    }
    @Published var isInspectorPresented: Bool { didSet { persist() } }
    @Published var inspectorTab: InspectorTab
    @Published var shelfExpanded: Bool { didSet { persist() } }
    @Published var startingPoint: StartingPoint { didSet { persist() } }
    @Published var textScale: Double {
        didSet {
            let clamped = LatticeMetrics.clampedTextScale(textScale)
            if textScale != clamped { textScale = clamped }
            persist()
        }
    }
    @Published var orientation: StandardOrientation {
        didSet {
            viewport.orientation = orientation
            persist()
        }
    }
    @Published var wireframe: Bool {
        didSet {
            viewport.wireframe = wireframe
            persist()
        }
    }
    @Published var cameraPose: ViewportCameraPose? { didSet { persist() } }
    @Published var resultReveal: ResultRevealState { didSet { persist() } }
    @Published var mode: WorkspaceMode { didSet { persist() } }
    @Published var modeChoice: WorkspaceModeChoice { didSet { persist() } }
    @Published var chat: ChatState { didSet { persist() } }
    @Published var history: HistoryState
    @Published var isHistoryWorkspacePresented = false
    @Published var cancellationRequested = false
    @Published var cancellationConfirmed = false
    /// Stream A will update this when per-turn usage and plan steps arrive.
    /// It is deliberately transient so absent backend facts remain unknown.
    @Published var turnTelemetry: TurnTelemetry? = nil

    @Published var runtimeConnection: RuntimeConnectionPresentation = .idle
    @Published var assistantAvailability: AssistantAvailability = .connecting
    @Published var assistantCapabilities = AssistantCapabilities()
    @Published var universalProject: UniversalProjectDocument?
    @Published var inlineError: String?
    @Published var notice: WorkspaceNotice?
    @Published var diagnostics: [BridgeDiagnostic] = []
    @Published var editTargets: [EditTargetEvent] = []
    @Published var pendingEdits: [PendingEdit] = []
    @Published var isDropTargeted = false
    @Published var forgeFocusGeneration = 0
    @Published var lastAccessibilityAnnouncement: String?
    @Published var lastSavedURL: URL?

    var pendingTransferIntents: [String: PendingTransferIntent] = [:]
    var pendingReadRequests: [String: ReadRequestContext] = [:]
    var latestReadRequestIDs: [ReadRequestKey: String] = [:]
    var obsoleteReadRequestIDs: [String] = []
    var handledCorrelatedErrorRequestIDs: [String] = []
    var pendingSubmittedDrafts: [String: SubmittedDraft] = [:]
    var pendingHistoryRequests: [String: HistoryRequestContext] = [:]
    var pendingHistoryRequestOrder: [String] = []
    var pendingAssistantSubmissionIDs: Set<String> = []
    var pendingAssistantTurnSubmissionID: String?
    var pendingAssistantTurnBeganAt: Date?
    var activeAssistantSubmissionID: String?
    var pendingClarificationSubmissionID: String?
    var assistantRecoveryNoticeID: UUID?
    var assistantRecoveryPriorSearchState: String?
    var requestedArtifactKeys: Set<String> = []
    var editTargetsRunID: String?
    var editTargetsGeneration: String?
    var subscriberID: UUID?
    var eventTask: Task<Void, Never>?
    var connectionTask: Task<Void, Never>?
    var connectionAttemptID: UUID?
    var reachabilityRefreshInFlight = false
    var operationTasks: [UUID: Task<Void, Never>] = [:]
    var closeTask: Task<Void, Never>?
    var started = false
    var closed = false
    var runtimeWorkspaceOpened = false
    var assistantCapabilitiesRequested = false
    var bridgeVersion = "unknown"
    var isHydrating = true
    var syncingSelection = false
    var isApplyingViewportSelection = false
    var selectionRevealOverride: Bool?
    var isClearingAcceptedDraft = false
    var selectionGeneration: UInt64 = 0
    private var viewportObservation: AnyCancellable?
    private var sidebarWasAdaptivelyHidden = false
    private var inspectorWasAdaptivelyHidden = false

    init(
        document: LatticeProjectDocument,
        documentURL: URL?,
        runtime: any RuntimeServing = RuntimeService.shared
    ) {
        self.document = document
        self.documentURL = documentURL
        self.runtime = runtime

        let manifest = document.manifest
        id = document.runtimeWorkspaceID
        guard let historyWorkspaceID = HistoryWorkspaceID(document.runtimeWorkspaceID) else {
            preconditionFailure("The runtime workspace identity is not valid for history")
        }
        history = HistoryState(workspaceID: historyWorkspaceID)
        designName = manifest.designName
        designSummary = manifest.designSummary
        draftBrief = manifest.draftBrief
        attachments = manifest.attachments
        acceptedRequests = manifest.acceptedRequests
        versions = manifest.versions.map { saved in
            var restored = saved
            // The bridge retry archive is intentionally workspace-session
            // scoped and is discarded by close_workspace.
            restored.retryAvailable = false
            return restored
        }
        let advancedRestoration = manifest.advanced
        let restoredSelection = manifest.mode == .advanced
            ? (advancedRestoration.selection ?? manifest.selection ?? .design)
            : (manifest.selection ?? .design)
        selection = restoredSelection
        selectedItems = [restoredSelection]
        let restoredPanes = manifest.mode == .advanced ? advancedRestoration.panes : manifest.panes
        navigationVisibility = restoredPanes.sidebarVisible ? .all : .detailOnly
        isInspectorPresented = restoredPanes.inspectorVisible
        let fixture = ProcessInfo.processInfo.environment["LATTICE_UI_FIXTURE"]?
            .lowercased() ?? ""
        inspectorTab = fixture.contains("assistant-focus") ? .details : .assistant
        shelfExpanded = (manifest.mode == .advanced ? advancedRestoration.forge : manifest.forge).isExpanded
        startingPoint = (manifest.mode == .advanced ? advancedRestoration.forge : manifest.forge).startingPoint
        textScale = LatticeMetrics.clampedTextScale(manifest.textScale)
        let restoredCamera = manifest.mode == .advanced ? advancedRestoration.camera : manifest.camera
        orientation = restoredCamera.orientation
        wireframe = restoredCamera.wireframe
        cameraPose = restoredCamera.pose
        resultReveal = manifest.resultReveal
        mode = manifest.mode
        modeChoice = manifest.modeChoice
        chat = manifest.chat
        if let admission = chat.assistantAdmission,
           chat.activeTurnID != nil
        {
            activeAssistantSubmissionID = admission.submissionID
            pendingSubmittedDrafts[admission.submissionID] = SubmittedDraft(
                brief: admission.brief,
                startingPoint: admission.startingPoint,
                attachmentIDs: admission.attachmentIDs,
                archivedAttachments: admission.archivedAttachments,
                placeholderVersionID: admission.placeholderVersionID,
                clearForgeOnAcceptance: admission.clearForgeOnAcceptance,
                parentRunID: admission.parentRunID,
                parentGeneration: admission.parentGeneration
            )
        }

        syncHistoryRunToSelection()
        if history.runID != nil {
            HistoryReducer.reduce(
                &history,
                .select(
                    workspaceID: history.workspaceID,
                    selection: manifest.history.selection
                )
            )
        }

        viewport.orientation = orientation
        viewport.wireframe = wireframe
        viewport.restoreCamera(cameraPose)
        viewport.select(selection, focus: false)
        viewport.onCameraChanged = { [weak self] pose in
            guard let self, self.cameraPose != pose else { return }
            self.cameraPose = pose
        }
        viewport.onSelectionChanged = { [weak self] selection in
            guard let self,
                  !self.closed,
                  self.selection != selection
            else { return }
            self.isApplyingViewportSelection = true
            defer { self.isApplyingViewportSelection = false }
            self.setSelection(selection, revealInspector: selection != nil)
        }
        viewportObservation = viewport.objectWillChange.sink { [weak self] _ in
            self?.objectWillChange.send()
        }
        isHydrating = false
    }

    var isModeChosen: Bool { modeChoice.selected != nil }
    var isAutopilot: Bool { mode == .autopilot }
    var hasUsableArtifact: Bool {
        guard viewport.hasGeometry, let identity = viewport.modelIdentity else { return false }
        guard let version = versions.first(where: { $0.id == identity || $0.runID == identity }) else { return false }
        return version.artifacts.contains { $0.isSTL && ($0.availability == .saved || $0.availability == .cached) }
    }

    func chooseMode(_ selected: WorkspaceMode) {
        mode = selected
        modeChoice = .complete(selected)
        // Presentation-only: pane, camera, selection, draft, and evidence
        // restoration remain untouched while switching modes.
    }

    func switchMode() {
        chooseMode(mode == .autopilot ? .advanced : .autopilot)
    }

    func reduceChat(_ action: ChatAction) {
        ChatReducer.reduce(&chat, action)
        draftBrief = chat.draft
        document.update { manifest in
            manifest.autopilot.pendingClarification = chat.pendingClarification
        }
    }

    func requestCancellation() {
        cancellationRequested = true
        chat.cancellation = .requested
        reduceChat(.cancel)
    }

    func confirmCancellation() {
        cancellationConfirmed = true
        cancellationRequested = false
        chat.cancellation = .confirmed
    }

    deinit {
        connectionTask?.cancel()
        eventTask?.cancel()
        for task in operationTasks.values { task.cancel() }
        closeTask?.cancel()
    }

    var selectedVersion: VersionRecord? {
        guard let versionID = selection?.versionID else {
            return versions.last
        }
        return versions.first { $0.id == versionID || $0.runID == versionID }
    }

    var displayedModelVersion: VersionRecord? {
        guard let modelIdentity = viewport.modelIdentity else { return selectedVersion }
        return versions.first { $0.id == modelIdentity || $0.runID == modelIdentity }
    }

    var selectedObject: DesignObjectRecord? {
        guard selection?.kind == .object, let resourceID = selection?.resourceID else { return nil }
        return selectedVersion?.objects.first { $0.id == resourceID }
    }

    var selectedEvidence: EvidenceRecord? {
        guard selection?.kind == .evidence, let resourceID = selection?.resourceID else { return nil }
        return selectedVersion?.evidence.first { $0.id == resourceID }
    }

    var selectedArtifact: ArtifactRecord? {
        guard selection?.kind == .export, let resourceID = selection?.resourceID else { return nil }
        return selectedVersion?.artifacts.first { $0.id == resourceID }
    }

    var activeVersion: VersionRecord? {
        versions.last { $0.state.isActive }
    }

    var submissionBlockingVersion: VersionRecord? {
        versions.last {
            $0.state.isActive || ($0.state == .watchingStopped && $0.submissionID != nil)
        }
    }

    var multipleSelectionCount: Int {
        selectedItems.count
    }

    var hasVersion: Bool { !versions.isEmpty }

    var createActionTitle: String {
        hasVersion ? "Create Version" : "Create Design"
    }

    var briefPlaceholder: String {
        hasVersion ? "Describe a change" : "Describe a design"
    }

    var canSubmit: Bool {
        !draftBrief.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && runtimeConnection.isReady
            && submissionBlockingVersion == nil
    }

    var canSubmitAssistant: Bool {
        assistantAvailability.isInteractive
            && chat.activeTurnID == nil
            && pendingAssistantTurnSubmissionID == nil
            && pendingClarificationSubmissionID == nil
            && !chat.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    var canSendAssistant: Bool {
        if chat.pendingClarification != nil {
            return assistantAvailability.isInteractive
                && assistantCapabilities.canClarify
                && chat.activeTurnID != nil
                && pendingClarificationSubmissionID == nil
                && !chat.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }
        return canSubmitAssistant
    }

    func submitAssistantTurn() async {
        let brief = chat.draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !brief.isEmpty else { return }
        if let clarification = chat.pendingClarification,
           let turnID = chat.activeTurnID,
           assistantCapabilities.canClarify
        {
            guard pendingClarificationSubmissionID == nil else { return }
            let requestID = UUID().uuidString
            pendingClarificationSubmissionID = requestID
            // Persist the exact payload before crossing the bridge. Draft
            // edits while this request is pending must not rewrite transcript
            // truth when its acceptance frame is replayed after reopen.
            reduceChat(.answerClarification(brief))
            do {
                try await sendCommand(
                    type: "assistant_resume_clarification",
                    payload: .object([
                        "turn_id": .string(turnID),
                        "clarification_id": .string(clarification.id),
                        "idempotency_key": .string(requestID),
                        "answer": .string(brief),
                    ]),
                    requestID: requestID
                )
            } catch {
                pendingClarificationSubmissionID = nil
                inlineError = "The clarification could not be resumed. Your answer is preserved."
            }
            return
        }
        guard canSubmitAssistant else {
            inlineError = assistantAvailability.isInteractive
                ? "The assistant is already working."
                : "\(assistantAvailability.title). Use Settings or Change Server to recover."
            return
        }
        await submit(asAssistant: true, brief: brief)
    }

    func reconnectAssistantTurn() async {
        guard let turnID = chat.activeTurnID else {
            await reconnect()
            return
        }
        guard runtimeConnection.isReady, assistantCapabilities.canReconnect else {
            inlineError = "Assistant replay is unavailable. Use Settings or Change Server to recover."
            return
        }
        let cursor = chat.lastEventSequence
        let priorStreamState = chat.searchPermission.state
        captureAssistantRecoveryBaseline()
        chat.searchPermission.state = "reconnecting"
        do {
            try await sendCommand(
                type: "assistant_reconnect_turn",
                payload: .object([
                    "turn_id": .string(turnID),
                    "after_sequence": .unsignedInteger(cursor),
                ])
            )
        } catch {
            if chat.activeTurnID == turnID,
               chat.lastEventSequence == cursor,
               chat.searchPermission.state == "reconnecting"
            {
                chat.searchPermission.state = priorStreamState
                if assistantRecoveryNoticeID == nil,
                   !Self.isAssistantRecoveryState(priorStreamState)
                {
                    assistantRecoveryPriorSearchState = nil
                }
            }
            inlineError = "The assistant stream could not reconnect. \(Self.scrub(error.localizedDescription))"
        }
    }

    func captureAssistantRecoveryBaseline() {
        guard assistantRecoveryPriorSearchState == nil,
              !Self.isAssistantRecoveryState(chat.searchPermission.state)
        else { return }
        assistantRecoveryPriorSearchState = chat.searchPermission.state
    }

    func finishAssistantRecoveryAfterFrame() {
        guard Self.isAssistantRecoveryState(chat.searchPermission.state)
            || assistantRecoveryNoticeID != nil
            || assistantRecoveryPriorSearchState != nil
        else { return }
        if Self.isAssistantRecoveryState(chat.searchPermission.state) {
            chat.searchPermission.state = assistantRecoveryPriorSearchState
                ?? (chat.searchPermission.allowed ? "authorized_for_active_turn" : "off")
        }
        if notice?.id == assistantRecoveryNoticeID {
            notice = nil
        }
        assistantRecoveryNoticeID = nil
        assistantRecoveryPriorSearchState = nil
    }

    static func isAssistantRecoveryState(_ state: String) -> Bool {
        ["exhausted", "gap_detected", "reconnecting", "retrying"].contains(state)
    }

    var submitDisabledReason: String? {
        if draftBrief.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return hasVersion ? "Describe the change before creating a version." : "Describe the design before creating it."
        }
        if let blockingVersion = submissionBlockingVersion {
            if blockingVersion.state == .watchingStopped {
                return "Local monitoring is stopped, but the server may still be running this version. Refresh until it reaches a terminal state before creating again."
            }
            return "\(blockingVersion.displayName) is still active. You can keep editing this draft and create it after monitoring finishes."
        }
        if case let .offline(message) = runtimeConnection {
            return "Creation is unavailable offline. \(message)"
        }
        if !runtimeConnection.isReady {
            return "Wait for the configured runtime to become ready."
        }
        return nil
    }

    var canTryAgain: Bool {
        guard let selectedVersion,
              let submissionID = selectedVersion.submissionID,
              selectedVersion.retryAvailable == true,
              versions.last(where: { $0.retryAvailable == true })?.id == selectedVersion.id,
              let snapshot = acceptedRequests.last(where: { $0.submissionID == submissionID })
        else { return false }
        let archived = snapshot.archivedAttachments ?? []
        return submissionBlockingVersion == nil
            && archived.count == snapshot.attachmentIDs.count
            && archived.allSatisfy { (try? SecurityScopedFiles.resolve($0)) != nil }
    }

    var canRetryAssistant: Bool {
        guard chat.activeTurnID == nil,
              pendingAssistantSubmissionIDs.isEmpty,
              runtimeConnection.isReady,
              !chat.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              let version = versions.last
        else { return false }
        return version.runID == nil && version.state == .failed
    }

    var tryAgainDisabledReason: String? {
        if canTryAgain { return nil }
        if submissionBlockingVersion != nil {
            return "Wait for the active or remotely continuing version to finish before trying again."
        }
        guard let selectedVersion, selectedVersion.retryAvailable == true else {
            return "Try Again is unavailable because this workspace session no longer holds the original runtime archive."
        }
        guard let submissionID = selectedVersion.submissionID,
              let snapshot = acceptedRequests.last(where: { $0.submissionID == submissionID })
        else {
            return "The original accepted request is not available in this project."
        }
        let archived = snapshot.archivedAttachments ?? []
        if archived.count != snapshot.attachmentIDs.count
            || archived.contains(where: { (try? SecurityScopedFiles.resolve($0)) == nil })
        {
            return "One or more original attachment references can no longer be reproduced."
        }
        return "Try Again is unavailable for this version."
    }

    var inspectorBinding: Binding<Bool> {
        Binding(
            get: { self.isInspectorPresented },
            set: { self.setInspectorPresented($0, manually: true) }
        )
    }

    func start() async {
        if let connectionTask {
            let joinedAttemptID = connectionAttemptID
            await connectionTask.value
            if connectionAttemptID == joinedAttemptID {
                connectionAttemptID = nil
                self.connectionTask = nil
            }
            return
        }
        guard !started, !closed else { return }
        started = true
        assistantAvailability = .connecting
        let initialSelection = selection
        let initialGeneration = selectionGeneration
        perform { store in
            await store.selectionDidChange(
                expectedSelection: initialSelection,
                generation: initialGeneration,
                requestRemoteDetails: false,
                revealInspector: false
            )
        }
        let attemptID = UUID()
        connectionAttemptID = attemptID
        let task = Task { @MainActor [weak self] in
            guard let self else { return }
            await self.performStart(attemptID: attemptID)
        }
        connectionTask = task
        await task.value
        if connectionAttemptID == attemptID {
            connectionAttemptID = nil
            connectionTask = nil
        }
    }

    private func performStart(attemptID: UUID) async {
        guard !closed, !Task.isCancelled else { return }
        runtimeConnection = .connecting
        do {
            let baseURL = try RuntimeEndpoint.resolve()
            let connection = try await runtime.connect(baseURL: baseURL, workspaceID: id)
            guard connectionAttemptID == attemptID,
                  !closed,
                  !Task.isCancelled
            else {
                await runtime.disconnect(subscriberID: connection.subscriberID)
                return
            }
            subscriberID = connection.subscriberID
            bridgeVersion = connection.bridgeVersion
            eventTask = Task { [weak self] in
                for await routed in connection.events {
                    guard let self, !Task.isCancelled else { return }
                    await self.apply(routed)
                }
            }
            try await sendCommand(type: "launch", payload: .object([:]))
            runtimeWorkspaceOpened = true
            guard connectionAttemptID == attemptID,
                  !closed,
                  !Task.isCancelled
            else { return }
            if let turnID = chat.activeTurnID {
                try await sendCommand(
                    type: "assistant_reconnect_turn",
                    payload: .object([
                        "turn_id": .string(turnID),
                        "after_sequence": .unsignedInteger(chat.lastEventSequence),
                    ])
                )
            }
            for version in versions where version.state.isActive {
                guard connectionAttemptID == attemptID,
                      !closed,
                      !Task.isCancelled
                else { return }
                guard let runID = version.runID else { continue }
                try await sendCommand(
                    type: "watch_run",
                    payload: .object(["run_id": .string(runID)])
                )
            }
            guard connectionAttemptID == attemptID,
                  !closed,
                  !Task.isCancelled
            else { return }
            if selectedVersion?.runID != nil {
                let expectedSelection = selection
                let generation = selectionGeneration
                perform { store in
                    await store.selectionDidChange(
                        expectedSelection: expectedSelection,
                        generation: generation,
                        revealInspector: false
                    )
                }
            }
        } catch {
            guard !closed, !Task.isCancelled else { return }
            let activeEventTask = eventTask
            activeEventTask?.cancel()
            eventTask = nil
            if let subscriberID {
                await runtime.disconnect(subscriberID: subscriberID)
                self.subscriberID = nil
            }
            await activeEventTask?.value
            let message = Self.scrub(error.localizedDescription)
            runtimeConnection = .offline(message)
            assistantCapabilities = AssistantCapabilities()
            assistantCapabilitiesRequested = false
            assistantAvailability = .offline(message)
            inlineError = "Local work remains available. \(Self.scrub(error.localizedDescription))"
        }
    }

    func refreshRuntimeReachability() async {
        guard !closed,
              !reachabilityRefreshInFlight
        else { return }
        reachabilityRefreshInFlight = true
        defer { reachabilityRefreshInFlight = false }

        do {
            if subscriberID == nil {
                started = false
                await start()
            } else {
                try await sendCommand(type: "launch", payload: .object([:]))
            }
        } catch {
            guard !closed, !Task.isCancelled else { return }
            let message = Self.scrub(error.localizedDescription)
            runtimeConnection = .offline(message)
            assistantCapabilities = AssistantCapabilities()
            assistantCapabilitiesRequested = false
            assistantAvailability = .offline(message)
        }
    }

    func close() async {
        if let closeTask {
            await closeTask.value
            return
        }
        HistoryReducer.reduce(
            &history,
            .closeRequested(workspaceID: history.workspaceID)
        )
        closed = true
        viewport.invalidatePendingReplacement()
        let task = Task { @MainActor [weak self] in
            guard let self else { return }
            await self.finishClose()
        }
        closeTask = task
        await task.value
    }

    private func finishClose() async {
        let activeConnectionTask = connectionTask
        activeConnectionTask?.cancel()
        connectionTask = nil
        connectionAttemptID = nil
        await activeConnectionTask?.value
        let activeEventTask = eventTask
        activeEventTask?.cancel()
        eventTask = nil
        if let subscriberID {
            await runtime.disconnect(subscriberID: subscriberID)
            self.subscriberID = nil
        }
        await activeEventTask?.value
        let tasks = Array(operationTasks.values)
        operationTasks.removeAll()
        for task in tasks { task.cancel() }
        for task in tasks { await task.value }
        if runtimeWorkspaceOpened {
            do {
                try await runtime.closeWorkspace(workspaceID: id)
                runtimeWorkspaceOpened = false
            } catch {
                diagnostics.append(BridgeDiagnostic(
                    eventType: "close_workspace",
                    message: Self.scrub(error.localizedDescription),
                    rawPayload: nil
                ))
            }
        }
        for intent in pendingTransferIntents.values {
            restoreArtifactRequestState(for: intent)
        }
        pendingTransferIntents.removeAll()
        pendingAssistantTurnBeganAt = nil
        pendingReadRequests.removeAll()
        pendingHistoryRequests.removeAll()
        pendingHistoryRequestOrder.removeAll()
        latestReadRequestIDs.removeAll()
        obsoleteReadRequestIDs.removeAll()
        handledCorrelatedErrorRequestIDs.removeAll()
        requestedArtifactKeys.removeAll()
        viewport.destroy()
        HistoryReducer.reduce(
            &history,
            .closeConfirmed(workspaceID: history.workspaceID)
        )
    }

    func adapt(to width: Double) {
        if width < 1_120, isInspectorPresented {
            inspectorWasAdaptivelyHidden = true
            setInspectorPresented(false, manually: false)
        } else if width >= 1_120, inspectorWasAdaptivelyHidden {
            inspectorWasAdaptivelyHidden = false
            setInspectorPresented(true, manually: false)
        }
        if width < 920, navigationVisibility != .detailOnly {
            sidebarWasAdaptivelyHidden = true
            navigationVisibility = .detailOnly
        } else if width >= 920, sidebarWasAdaptivelyHidden {
            sidebarWasAdaptivelyHidden = false
            navigationVisibility = .all
        }
    }

    func toggleSidebar() {
        sidebarWasAdaptivelyHidden = false
        navigationVisibility = navigationVisibility == .detailOnly ? .all : .detailOnly
    }

    func setInspectorPresented(_ presented: Bool, manually: Bool) {
        if manually {
            inspectorWasAdaptivelyHidden = false
        }
        if !presented, manually,
           let submissionID = resultReveal.submissionID,
           pendingSubmittedDrafts[submissionID] != nil || resultReveal.versionID != nil
        {
            resultReveal.inspectorDismissed = true
        }
        isInspectorPresented = presented
    }

    func toggleInspector() {
        setInspectorPresented(!isInspectorPresented, manually: true)
    }

    func focusForgeShelf() {
        focusAssistantComposer()
    }

    /// Compatibility name retained for older command registrations. The
    /// mounted workspace has one Assistant composer; there is no Forge Shelf
    /// pane to expand or focus.
    func focusAssistantComposer() {
        setInspectorPresented(true, manually: false)
        inspectorTab = .assistant
        forgeFocusGeneration &+= 1
    }

    func collapseForgeShelf() {
        shelfExpanded = false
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

    func clearNotice() {
        notice = nil
    }

    func setDropTargeted(_ targeted: Bool) {
        isDropTargeted = targeted
    }

    func showEvidence() {
        if selection == nil { selection = .design }
        setInspectorPresented(true, manually: true)
    }

    func setSelection(
        _ newSelection: WorkspaceSelection?,
        revealInspector: Bool
    ) {
        selectionRevealOverride = revealInspector
        selection = newSelection
        selectionRevealOverride = nil
    }

    func selectHistory(_ newSelection: HistoryPersistedSelection) {
        HistoryReducer.reduce(
            &history,
            .select(
                workspaceID: history.workspaceID,
                selection: newSelection
            )
        )
        persist()
    }

    private func syncHistoryRunToSelection() {
        let selectedRunID = selectedVersion?.runID.flatMap(HistoryRunID.init)
        if let selectedRunID {
            HistoryReducer.reduce(
                &history,
                .activateRun(
                    workspaceID: history.workspaceID,
                    runID: selectedRunID
                )
            )
        } else {
            HistoryReducer.reduce(
                &history,
                .deactivateRun(workspaceID: history.workspaceID)
            )
        }
    }

    func announce(_ message: String) {
        lastAccessibilityAnnouncement = message
        NSAccessibility.post(
            element: NSApp as Any,
            notification: .announcementRequested,
            userInfo: [.announcement: message, .priority: NSAccessibilityPriorityLevel.medium.rawValue]
        )
    }

    func perform(
        _ operation: @escaping @MainActor @Sendable (WorkspaceStore) async -> Void
    ) {
        guard !closed else { return }
        let token = UUID()
        operationTasks[token] = Task { [weak self] in
            guard let self else { return }
            await operation(self)
            self.operationTasks.removeValue(forKey: token)
        }
    }

    func sendCommand(
        type: String,
        payload: JSONValue,
        requestID: String = UUID().uuidString
    ) async throws {
        guard !closed else { throw RuntimeServiceError.unavailable }
        try await runtime.send(BridgeCommandEnvelope(
            workspaceID: id,
            requestID: requestID,
            type: type,
            payload: payload
        ))
    }

    func sendTrackedRead(
        key: ReadRequestKey,
        type: String,
        payload: JSONValue
    ) async throws {
        invalidatePendingRead(key)
        let requestID = UUID().uuidString
        let context = ReadRequestContext(
            key: key,
            selection: selection,
            selectionGeneration: selectionGeneration
        )
        pendingReadRequests[requestID] = context
        latestReadRequestIDs[key] = requestID
        do {
            try await sendCommand(type: type, payload: payload, requestID: requestID)
        } catch {
            pendingReadRequests.removeValue(forKey: requestID)
            if latestReadRequestIDs[key] == requestID {
                latestReadRequestIDs.removeValue(forKey: key)
            }
            rememberHandledCorrelatedError(requestID)
            throw error
        }
    }

    func claimLatestRead(
        requestID: String,
        key: ReadRequestKey
    ) -> ReadRequestContext? {
        guard let context = pendingReadRequests.removeValue(forKey: requestID),
              context.key == key,
              latestReadRequestIDs[key] == requestID
        else {
            _ = consumeObsoleteRead(requestID)
            return nil
        }
        latestReadRequestIDs.removeValue(forKey: key)
        return context
    }

    func invalidatePendingRead(_ key: ReadRequestKey) {
        latestReadRequestIDs.removeValue(forKey: key)
        let invalidatedIDs = pendingReadRequests.compactMap { requestID, context in
            context.key == key ? requestID : nil
        }
        pendingReadRequests = pendingReadRequests.filter { $0.value.key != key }
        for requestID in invalidatedIDs where !obsoleteReadRequestIDs.contains(requestID) {
            obsoleteReadRequestIDs.append(requestID)
        }
        if obsoleteReadRequestIDs.count > 256 {
            obsoleteReadRequestIDs.removeFirst(obsoleteReadRequestIDs.count - 256)
        }
    }

    func consumeObsoleteRead(_ requestID: String) -> Bool {
        guard let index = obsoleteReadRequestIDs.firstIndex(of: requestID) else { return false }
        obsoleteReadRequestIDs.remove(at: index)
        return true
    }

    func rememberHandledCorrelatedError(_ requestID: String) {
        guard !handledCorrelatedErrorRequestIDs.contains(requestID) else { return }
        handledCorrelatedErrorRequestIDs.append(requestID)
        // Rust accepts at most 4096 request IDs per open workspace, so retaining
        // the full authoritative horizon stays bounded and prevents a delayed
        // duplicate command_error from mutating newer UI context.
        if handledCorrelatedErrorRequestIDs.count > 4096 {
            handledCorrelatedErrorRequestIDs.removeFirst(
                handledCorrelatedErrorRequestIDs.count - 4096
            )
        }
    }

    func consumeHandledCorrelatedError(_ requestID: String) -> Bool {
        guard let index = handledCorrelatedErrorRequestIDs.firstIndex(of: requestID) else {
            return false
        }
        handledCorrelatedErrorRequestIDs.remove(at: index)
        return true
    }

    func readContextIsCurrent(_ context: ReadRequestContext) -> Bool {
        !closed
            && selection == context.selection
            && selectionGeneration == context.selectionGeneration
    }

    private func persist() {
        guard !isHydrating else { return }
        let designName = designName
        let designSummary = designSummary
        let draftBrief = draftBrief
        let attachments = attachments
        let acceptedRequests = acceptedRequests
        let versions = versions
        let selection = selection
        let sidebarVisible = navigationVisibility != .detailOnly
        let inspectorVisible = isInspectorPresented
        let shelfExpanded = shelfExpanded
        let startingPoint = startingPoint
        let textScale = textScale
        let orientation = orientation
        let wireframe = wireframe
        let cameraPose = cameraPose
        let resultReveal = resultReveal
        let mode = mode
        let modeChoice = modeChoice
        let chat = chat
        let historySelection = history.selection
        document.update { manifest in
            manifest.designName = designName
            manifest.designSummary = designSummary
            manifest.draftBrief = draftBrief
            manifest.attachments = attachments
            manifest.acceptedRequests = acceptedRequests
            manifest.versions = versions
            manifest.selection = selection
            manifest.panes.sidebarVisible = sidebarVisible
            manifest.panes.inspectorVisible = inspectorVisible
            manifest.forge.isExpanded = shelfExpanded
            manifest.forge.startingPoint = startingPoint
            manifest.textScale = textScale
            manifest.camera.orientation = orientation
            manifest.camera.wireframe = wireframe
            manifest.camera.pose = cameraPose
            manifest.resultReveal = resultReveal
            manifest.mode = mode
            manifest.modeChoice = modeChoice
            manifest.chat = chat
            manifest.history.selection = historySelection
            manifest.autopilot.transcript = chat.messages
            manifest.autopilot.assistantDraft = chat.draft
            manifest.autopilot.pendingClarification = chat.pendingClarification
            manifest.autopilot.searchPermission = chat.searchPermission
            manifest.autopilot.activities = chat.activities
            manifest.autopilot.artifacts = chat.artifacts
            manifest.autopilot.resultTruth = chat.resultTruth
            manifest.advanced.selection = selection
            manifest.advanced.panes = manifest.panes
            manifest.advanced.camera = manifest.camera
            manifest.advanced.forge = manifest.forge
        }
    }

    nonisolated static func scrub(_ value: String) -> String {
        RawBridgeEventEnvelope.scrubbed(value)
    }
}

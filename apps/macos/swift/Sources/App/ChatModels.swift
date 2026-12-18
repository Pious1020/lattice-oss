import CryptoKit
import Foundation

enum AssistantAvailability: Equatable, Sendable {
    case connecting
    case ready(model: String)
    case localOnly
    case unavailable(String)
    case offline(String)

    var title: String {
        switch self {
        case let .ready(model): return model.isEmpty ? "Assistant ready" : "Assistant ready · \(model)"
        case .localOnly: return "Local only"
        case .connecting: return "Assistant connecting"
        case let .unavailable(message), let .offline(message): return message
        }
    }

    var isInteractive: Bool {
        if case .ready = self { return true }
        return false
    }
}

struct AssistantCapabilities: Equatable, Sendable {
    static let supportedProtocolVersion: UInt64 = 1

    var protocolVersion: UInt64 = 0
    var backendHealthy = false
    var features: [String: Bool] = [:]
    var model = ""
    var available = false
    var reasonCode: String?
    var generatedCad: GeneratedCadCapability?

    var isProtocolSupported: Bool {
        protocolVersion == Self.supportedProtocolVersion
    }

    var canReconnect: Bool { isProtocolSupported && features["reconnect"] == true }
    var canCancel: Bool { isProtocolSupported && features["cancel"] == true }
    var canClarify: Bool { isProtocolSupported && features["clarifications"] == true }
    var canSearch: Bool { isProtocolSupported && features["search"] == true }
}

/// The two presentations share one document and one runtime.  This enum is
/// intentionally Codable so projects can be moved between machines without
/// losing the selected presentation.
enum WorkspaceMode: String, Codable, CaseIterable, Identifiable, Sendable {
    case autopilot
    case advanced

    var id: String { rawValue }
    var title: String { self == .autopilot ? "Autopilot" : "Advanced" }
}

enum WorkspaceModeChoice: Codable, Equatable, Sendable {
    case incomplete
    case complete(WorkspaceMode)

    var selected: WorkspaceMode? {
        guard case let .complete(mode) = self else { return nil }
        return mode
    }

    private enum CodingKeys: String, CodingKey { case state, mode }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        if try c.decodeIfPresent(String.self, forKey: .state) == "complete" {
            self = .complete(try c.decodeIfPresent(WorkspaceMode.self, forKey: .mode) ?? .autopilot)
        } else {
            self = .incomplete
        }
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        switch self {
        case .incomplete:
            try c.encode("incomplete", forKey: .state)
        case let .complete(mode):
            try c.encode("complete", forKey: .state)
            try c.encode(mode, forKey: .mode)
        }
    }
}

enum ChatRole: String, Codable, CaseIterable, Sendable {
    case user
    case assistant
    case tool
    case status
    case clarification
}

struct ChatCitation: Codable, Equatable, Identifiable, Sendable {
    enum VerificationState: String, Codable, Sendable {
        case retrievedUnverified = "retrieved_unverified"
        case independentlyVerified = "independently_verified"
    }

    let id: String
    var title: String
    var domain: String
    var date: String?
    var url: URL?
    var claim: String?
    var verificationState: VerificationState
    var hasConflict: Bool

    init(id: String = UUID().uuidString, title: String, domain: String,
         date: String? = nil, url: URL? = nil, claim: String? = nil,
         verificationState: VerificationState = .retrievedUnverified,
         hasConflict: Bool = false) {
        self.id = id
        self.title = title
        self.domain = domain
        self.date = date
        self.url = Self.publicHTTPSURL(url)
        self.claim = claim
        self.verificationState = verificationState
        self.hasConflict = hasConflict
    }

    static func publicHTTPSURL(_ url: URL?) -> URL? {
        guard let url,
              url.scheme?.lowercased() == "https",
              let rawHost = url.host?.lowercased(),
              url.user == nil,
              url.password == nil,
              url.port == nil || url.port == 443
        else { return nil }
        let host = rawHost.trimmingCharacters(in: CharacterSet(charactersIn: "."))
        guard host.contains("."),
              !host.contains(":"),
              !host.allSatisfy({ $0.isNumber || $0 == "." }),
              host != "localhost",
              !host.hasSuffix(".localhost"),
              !host.hasSuffix(".local"),
              !host.hasSuffix(".internal"),
              !host.hasSuffix(".lan"),
              !host.hasSuffix(".home")
        else { return nil }
        return url
    }

    private enum CodingKeys: String, CodingKey {
        case id, title, domain, date, url, claim, verificationState, hasConflict
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decodeIfPresent(String.self, forKey: .id) ?? UUID().uuidString
        title = try c.decodeIfPresent(String.self, forKey: .title) ?? "Source"
        domain = try c.decodeIfPresent(String.self, forKey: .domain) ?? ""
        date = try c.decodeIfPresent(String.self, forKey: .date)
        url = Self.publicHTTPSURL(try c.decodeIfPresent(URL.self, forKey: .url))
        claim = try c.decodeIfPresent(String.self, forKey: .claim)
        verificationState = try c.decodeIfPresent(
            VerificationState.self,
            forKey: .verificationState
        ) ?? .retrievedUnverified
        hasConflict = try c.decodeIfPresent(Bool.self, forKey: .hasConflict) ?? false
    }
}

struct ChatArtifactLink: Codable, Equatable, Identifiable, Sendable {
    let id: String
    var name: String
    var kind: String
    var status: String
    var byteCount: UInt64?
    var resultTruth: String

    init(id: String = UUID().uuidString, name: String, kind: String,
         status: String = "generated", byteCount: UInt64? = nil,
         resultTruth: String = "unverified") {
        self.id = id
        self.name = name
        self.kind = kind
        self.status = status
        self.byteCount = byteCount
        self.resultTruth = resultTruth
    }
}

struct ChatActivity: Codable, Equatable, Identifiable, Sendable {
    let id: String
    var title: String
    var detail: String?
    var isComplete: Bool

    init(id: String = UUID().uuidString, title: String, detail: String? = nil,
         isComplete: Bool = false) {
        self.id = id
        self.title = title
        self.detail = detail
        self.isComplete = isComplete
    }
}

struct ClarificationRequest: Codable, Equatable, Identifiable, Sendable {
    let id: String
    var prompt: String
    var options: [String]
    var answer: String?
    var isResolved: Bool

    init(id: String = UUID().uuidString, prompt: String, options: [String] = [],
         answer: String? = nil, isResolved: Bool = false) {
        self.id = id
        self.prompt = prompt
        self.options = options
        self.answer = answer
        self.isResolved = isResolved
    }
}

/// Durable identity for an admitted assistant turn whose verified geometry may
/// arrive after the project is saved and reopened. A run-less assistant turn
/// does not create a VersionRecord until a verified native artifact arrives,
/// so this snapshot preserves only the admission association needed at that
/// commit point.
struct AssistantAdmissionBinding: Codable, Equatable, Sendable {
    let submissionID: String
    let brief: String
    let startingPoint: StartingPoint
    let attachmentIDs: [String]
    let archivedAttachments: [AttachmentReference]
    let placeholderVersionID: String
    let clearForgeOnAcceptance: Bool
    let parentRunID: String?
    let parentGeneration: String?
}

struct ChatMessage: Codable, Equatable, Identifiable, Sendable {
    let id: String
    var role: ChatRole
    var text: String
    var sequence: UInt64
    var createdAt: Date
    var isStreaming: Bool
    var citations: [ChatCitation]
    var activities: [ChatActivity]
    var artifacts: [ChatArtifactLink]
    var clarification: ClarificationRequest?

    init(id: String = UUID().uuidString, role: ChatRole, text: String,
         sequence: UInt64, createdAt: Date = .now, isStreaming: Bool = false,
         citations: [ChatCitation] = [], activities: [ChatActivity] = [],
         artifacts: [ChatArtifactLink] = [], clarification: ClarificationRequest? = nil) {
        self.id = id
        self.role = role
        self.text = text
        self.sequence = sequence
        self.createdAt = createdAt
        self.isStreaming = isStreaming
        self.citations = citations
        self.activities = activities
        self.artifacts = artifacts
        self.clarification = clarification
    }
}

enum AttachmentTransferState: String, Codable, CaseIterable, Sendable {
    case pending
    case uploading
    case ready
    case canceled
    case failed
}

struct SearchPermission: Codable, Equatable, Sendable {
    var allowed = false
    var queryDisclosure: String?
    var state: String = "off"
}

struct AutopilotRestorationState: Codable, Equatable, Sendable {
    var transcript: [ChatMessage] = []
    var assistantDraft = ""
    var pendingClarification: ClarificationRequest?
    var searchPermission = SearchPermission()
    var activities: [ChatActivity] = []
    var resultTruth = "none"
    var artifacts: [ChatArtifactLink] = []
}

struct AdvancedRestorationState: Codable, Equatable, Sendable {
    var selection: WorkspaceSelection? = .design
    var panes = PaneRestorationState()
    var camera = CameraRestorationState()
    var forge = ForgeRestorationState()
}

struct ChatState: Codable, Equatable, Sendable {
    var messages: [ChatMessage] = []
    var sequence: UInt64 = 0
    var draft = ""
    var pendingClarification: ClarificationRequest?
    var searchPermission = SearchPermission()
    var activities: [ChatActivity] = []
    var artifacts: [ChatArtifactLink] = []
    var resultTruth = "none"
    var conversationID: String = UUID().uuidString
    var activeTurnID: String?
    var lastEventSequence: UInt64 = 0
    var cancellation: CancellationTruth = .idle
    var assistantAdmission: AssistantAdmissionBinding?

    init(messages: [ChatMessage] = [], sequence: UInt64 = 0, draft: String = "",
         pendingClarification: ClarificationRequest? = nil,
         searchPermission: SearchPermission = SearchPermission(),
         activities: [ChatActivity] = [], artifacts: [ChatArtifactLink] = [],
         resultTruth: String = "none", conversationID: String = UUID().uuidString,
         activeTurnID: String? = nil, lastEventSequence: UInt64 = 0,
         cancellation: CancellationTruth = .idle,
         assistantAdmission: AssistantAdmissionBinding? = nil) {
        self.messages = messages
        self.sequence = sequence
        self.draft = draft
        self.pendingClarification = pendingClarification
        self.searchPermission = searchPermission
        self.activities = activities
        self.artifacts = artifacts
        self.resultTruth = resultTruth
        self.conversationID = conversationID
        self.activeTurnID = activeTurnID
        self.lastEventSequence = lastEventSequence
        self.cancellation = cancellation
        self.assistantAdmission = assistantAdmission
    }

    var hasUsableArtifact: Bool {
        artifacts.contains { ["generated", "measured", "partial"].contains($0.status) }
    }

    private enum CodingKeys: String, CodingKey {
        case messages, sequence, draft, pendingClarification, searchPermission
        case activities, artifacts, resultTruth, conversationID, activeTurnID
        case lastEventSequence, cancellation, assistantAdmission
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        messages = try c.decodeIfPresent([ChatMessage].self, forKey: .messages) ?? []
        sequence = try c.decodeIfPresent(UInt64.self, forKey: .sequence) ?? 0
        draft = try c.decodeIfPresent(String.self, forKey: .draft) ?? ""
        pendingClarification = try c.decodeIfPresent(ClarificationRequest.self, forKey: .pendingClarification)
        searchPermission = try c.decodeIfPresent(SearchPermission.self, forKey: .searchPermission) ?? SearchPermission()
        activities = try c.decodeIfPresent([ChatActivity].self, forKey: .activities) ?? []
        artifacts = try c.decodeIfPresent([ChatArtifactLink].self, forKey: .artifacts) ?? []
        resultTruth = try c.decodeIfPresent(String.self, forKey: .resultTruth) ?? "none"
        conversationID = try c.decodeIfPresent(String.self, forKey: .conversationID) ?? UUID().uuidString
        activeTurnID = try c.decodeIfPresent(String.self, forKey: .activeTurnID)
        lastEventSequence = try c.decodeIfPresent(UInt64.self, forKey: .lastEventSequence) ?? 0
        cancellation = try c.decodeIfPresent(CancellationTruth.self, forKey: .cancellation) ?? .idle
        assistantAdmission = try c.decodeIfPresent(
            AssistantAdmissionBinding.self,
            forKey: .assistantAdmission
        )
    }
}

enum CancellationTruth: String, Codable, Sendable {
    case idle
    case requested
    case confirmed
    case serverMayContinue = "server_may_continue"
}

struct ChatStreamContext: Equatable, Sendable {
    let workspaceID: String
    let conversationID: String
    let turnID: String
    let sequence: UInt64

    func accepts(workspaceID: String, conversationID: String, turnID: String, sequence: UInt64) -> Bool {
        self.workspaceID == workspaceID && self.conversationID == conversationID
            && self.turnID == turnID && sequence >= self.sequence
    }
}

enum ChatAction: Sendable {
    case appendUser(String)
    case beginAssistant
    case appendAssistant(String, sequence: UInt64)
    case finishAssistant
    case status(String)
    case clarification(ClarificationRequest)
    case answerClarification(String)
    case resolveClarification(String, clarificationID: String)
    case setSearchPermission(Bool)
    case setDraft(String)
    case attachArtifact(ChatArtifactLink)
    case cancel
    case clearActivity
}

/// Pure reducer used by the UI and deterministic fixture tests. Sequence
/// guards prevent late streaming batches from mutating a newer turn.
struct ChatReducer: Sendable {
    private static let maximumMessages = 2_000
    private static let maximumActivities = 512

    static func reduce(_ state: inout ChatState, _ action: ChatAction) {
        switch action {
        case let .appendUser(text):
            guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
            state.sequence &+= 1
            state.messages.append(ChatMessage(role: .user, text: text, sequence: state.sequence))
        case .beginAssistant:
            state.sequence &+= 1
            // The server owns stream sequence numbers; keep the local turn
            // sequence separate until the first batch arrives.
            state.messages.append(ChatMessage(role: .assistant, text: "", sequence: 0, isStreaming: true))
        case let .appendAssistant(text, sequence):
            guard let index = state.messages.lastIndex(where: { $0.role == .assistant && $0.isStreaming }),
                  sequence >= state.messages[index].sequence
            else { return }
            state.messages[index].text.append(text)
            state.messages[index].sequence = sequence
        case .finishAssistant:
            guard let index = state.messages.lastIndex(where: { $0.role == .assistant && $0.isStreaming }) else { return }
            state.messages[index].isStreaming = false
            for activityIndex in state.activities.indices {
                state.activities[activityIndex].isComplete = true
            }
        case let .status(text):
            for activityIndex in state.activities.indices where !state.activities[activityIndex].isComplete {
                state.activities[activityIndex].isComplete = true
            }
            state.activities.append(ChatActivity(title: text, isComplete: false))
            state.messages.append(ChatMessage(role: .status, text: text, sequence: state.sequence))
        case let .clarification(request):
            state.pendingClarification = request
            state.messages.append(ChatMessage(role: .clarification, text: request.prompt, sequence: state.sequence, clarification: request))
        case let .answerClarification(answer):
            guard var clarification = state.pendingClarification else { return }
            clarification.answer = answer
            // Capturing an answer is intentionally distinct from admission.
            // The server's clarification_submitted frame is the commit point.
            clarification.isResolved = false
            state.pendingClarification = clarification
            if let index = state.messages.lastIndex(where: {
                $0.role == .clarification && $0.clarification?.id == clarification.id
            }) {
                state.messages[index].clarification = clarification
            }
        case let .resolveClarification(answer, clarificationID):
            guard var clarification = state.pendingClarification,
                  clarification.id == clarificationID
            else { return }
            clarification.answer = answer
            clarification.isResolved = true
            state.pendingClarification = nil
            if let index = state.messages.lastIndex(where: {
                $0.role == .clarification && $0.clarification?.id == clarificationID
            }) {
                state.messages[index].clarification = clarification
            }
        case let .setSearchPermission(allowed):
            state.searchPermission.allowed = allowed
            state.searchPermission.state = allowed ? "allowed" : "off"
        case let .setDraft(draft): state.draft = draft
        case let .attachArtifact(artifact):
            state.artifacts.removeAll { $0.id == artifact.id }
            state.artifacts.append(artifact)
            state.resultTruth = artifact.resultTruth
        case .cancel:
            state.activities.append(ChatActivity(title: "Cancellation requested", isComplete: false))
        case .clearActivity:
            state.activities.removeAll()
        }
        if state.messages.count > maximumMessages {
            state.messages.removeFirst(state.messages.count - maximumMessages)
        }
        if state.activities.count > maximumActivities {
            state.activities.removeFirst(state.activities.count - maximumActivities)
        }
    }
}

enum AttachmentPolicy {
    static let maximumCount = 8
    static let maximumBytes: UInt64 = 5 * 1024 * 1024
    static let allowedExtensions: Set<String> = ["stl", "step", "stp", "pdf", "txt", "md", "json", "png", "jpg", "jpeg", "heic", "latticeproject"]

    static func accepts(_ url: URL) -> Bool {
        url.isFileURL && allowedExtensions.contains(url.pathExtension.lowercased())
    }

    static func sha256(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }
}

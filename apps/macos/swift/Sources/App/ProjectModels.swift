import Foundation
import UniformTypeIdentifiers

extension UTType {
    static let latticeProject = UTType(
        exportedAs: "com.lattice.project",
        conformingTo: .package
    )

    static let stereolithography = UTType(filenameExtension: "stl") ?? .threeDContent
}

enum VersionState: String, Codable, CaseIterable, Sendable {
    case draft
    case connecting
    case submitting
    case accepted
    case generating
    case recovering
    case finished
    case needsAttention = "needs_attention"
    case failed
    case partial
    case refused
    case missingGeometry = "missing_geometry"
    case watchingStopped = "watching_stopped"
    case unknown

    var isActive: Bool {
        switch self {
        case .connecting, .submitting, .accepted, .generating, .recovering: true
        default: false
        }
    }

    var isTerminal: Bool {
        switch self {
        case .finished, .needsAttention, .failed, .partial, .refused, .missingGeometry: true
        default: false
        }
    }
}

enum ResourceAvailability: String, Codable, Sendable {
    case remote
    case requested
    case transferring
    case cached
    case saved
    case failed
    case unavailable
}

struct AttachmentReference: Codable, Equatable, Identifiable, Sendable {
    let id: String
    var displayName: String
    var contentTypeIdentifier: String
    var bookmarkData: Data
    var byteCount: UInt64?
    var addedAt: Date
    var sha256: String?
    var transferState: AttachmentTransferState
    var transferProgress: Double
    var transferError: String?

    init(
        id: String = UUID().uuidString,
        displayName: String,
        contentTypeIdentifier: String,
        bookmarkData: Data,
        byteCount: UInt64?,
        sha256: String? = nil,
        transferState: AttachmentTransferState = .pending,
        transferProgress: Double = 0,
        transferError: String? = nil,
        addedAt: Date = .now
    ) {
        self.id = id
        self.displayName = displayName
        self.contentTypeIdentifier = contentTypeIdentifier
        self.bookmarkData = bookmarkData
        self.byteCount = byteCount
        self.sha256 = sha256
        self.transferState = transferState
        self.transferProgress = transferProgress
        self.transferError = transferError
        self.addedAt = addedAt
    }

    private enum CodingKeys: String, CodingKey {
        case id, displayName, contentTypeIdentifier, bookmarkData, byteCount, addedAt
        case sha256, transferState, transferProgress, transferError
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decodeIfPresent(String.self, forKey: .id) ?? UUID().uuidString
        displayName = try c.decode(String.self, forKey: .displayName)
        contentTypeIdentifier = try c.decodeIfPresent(String.self, forKey: .contentTypeIdentifier) ?? UTType.data.identifier
        bookmarkData = try c.decodeIfPresent(Data.self, forKey: .bookmarkData) ?? Data()
        byteCount = try c.decodeIfPresent(UInt64.self, forKey: .byteCount)
        addedAt = try c.decodeIfPresent(Date.self, forKey: .addedAt) ?? .now
        sha256 = try c.decodeIfPresent(String.self, forKey: .sha256)
        transferState = try c.decodeIfPresent(AttachmentTransferState.self, forKey: .transferState) ?? .pending
        transferProgress = try c.decodeIfPresent(Double.self, forKey: .transferProgress) ?? 0
        transferError = try c.decodeIfPresent(String.self, forKey: .transferError)
    }
}

struct AcceptedRequestSnapshot: Codable, Equatable, Identifiable, Sendable {
    let id: String
    let submissionID: String
    var requestID: String
    var brief: String
    var startingPoint: StartingPoint
    var attachmentIDs: [String]
    var archivedAttachments: [AttachmentReference]?
    var parentRunID: String?
    var parentGeneration: String?
    var acceptedRunID: String?
    var createdAt: Date

    init(
        id: String = UUID().uuidString,
        submissionID: String,
        requestID: String,
        brief: String,
        startingPoint: StartingPoint,
        attachmentIDs: [String],
        archivedAttachments: [AttachmentReference]? = nil,
        parentRunID: String?,
        parentGeneration: String?,
        acceptedRunID: String? = nil,
        createdAt: Date = .now
    ) {
        self.id = id
        self.submissionID = submissionID
        self.requestID = requestID
        self.brief = brief
        self.startingPoint = startingPoint
        self.attachmentIDs = attachmentIDs
        self.archivedAttachments = archivedAttachments
        self.parentRunID = parentRunID
        self.parentGeneration = parentGeneration
        self.acceptedRunID = acceptedRunID
        self.createdAt = createdAt
    }
}

struct DesignObjectRecord: Codable, Equatable, Identifiable, Sendable {
    let id: String
    var name: String
    var kind: String
    var disposition: String
    var quantity: UInt64
    var material: String?
    var vendor: String?
    var manufacturerPartNumber: String?
    var specification: String?
    var CADFiles: [String]
    var metadata: [String: JSONValue]
    var boundsSummary: String?
    var isVisible: Bool
}

struct EvidenceRecord: Codable, Equatable, Identifiable, Sendable {
    let id: String
    var requirement: String
    var severity: String
    var status: String
    var measured: String?
    var expected: String?
    var tolerance: String?
    var source: String?
    var message: String?
    var suggestedFix: String?
}

struct ArtifactRecord: Codable, Equatable, Identifiable, Sendable {
    let id: String
    var name: String
    var kind: String
    var generation: String?
    var availability: ResourceAvailability
    var byteCount: UInt64?
    var sha256: String? = nil
    var savedBookmarkData: Data?
    var lastError: String?

    var isSTL: Bool {
        name.lowercased().hasSuffix(".stl") || kind.lowercased() == "stl"
    }
}

struct ProjectionIssueRecord: Codable, Equatable, Identifiable, Sendable {
    var id: String { resource }
    var resource: String
    var message: String
}

struct DesignHistoryRecord: Codable, Equatable, Sendable {
    let status: String
    let branch: String?
    let commitOID: String?
    let objectFormat: String?
    let errorCode: String?

    init?(
        status: String,
        branch: String?,
        commitOID: String?,
        objectFormat: String?,
        errorCode: String?
    ) {
        let normalizedStatus = status.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard
            Self.isBoundedToken(normalizedStatus),
            ["recorded", "conflict", "unavailable"].contains(normalizedStatus)
        else { return nil }
        self.status = normalizedStatus
        self.errorCode = errorCode.flatMap(Self.boundedText)

        if normalizedStatus == "recorded" {
            guard
                let branch,
                Self.isValidBranch(branch),
                let commitOID,
                let objectFormat,
                Self.isValidOID(commitOID, format: objectFormat)
            else { return nil }
            self.branch = branch
            self.commitOID = commitOID
            self.objectFormat = objectFormat
        } else if normalizedStatus == "conflict" {
            self.branch = branch.flatMap { Self.isValidBranch($0) ? $0 : nil }
            self.commitOID = nil
            self.objectFormat = nil
        } else {
            self.branch = nil
            self.commitOID = nil
            self.objectFormat = nil
        }
    }

    init(from decoder: Decoder) throws {
        do {
            let container = try decoder.container(keyedBy: CodingKeys.self)
            let decoded = DesignHistoryRecord(
                status: try container.decode(String.self, forKey: .status),
                branch: try container.decodeIfPresent(String.self, forKey: .branch),
                commitOID: try container.decodeIfPresent(String.self, forKey: .commitOID),
                objectFormat: try container.decodeIfPresent(String.self, forKey: .objectFormat),
                errorCode: try container.decodeIfPresent(String.self, forKey: .errorCode)
            )
            self = decoded ?? .invalidProjection
        } catch {
            self = .invalidProjection
        }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(status, forKey: .status)
        try container.encodeIfPresent(branch, forKey: .branch)
        try container.encodeIfPresent(commitOID, forKey: .commitOID)
        try container.encodeIfPresent(objectFormat, forKey: .objectFormat)
        try container.encodeIfPresent(errorCode, forKey: .errorCode)
    }

    static var invalidProjection: DesignHistoryRecord {
        DesignHistoryRecord(
            status: "unavailable",
            branch: nil,
            commitOID: nil,
            objectFormat: nil,
            errorCode: "invalid_projection"
        )!
    }

    var summary: String {
        switch status {
        case "recorded":
            return "\(branch!) · \(commitOID!.prefix(12))"
        case "conflict":
            return branch.map { "History conflict · \($0)" } ?? "History conflict"
        case "unavailable":
            return "History unavailable"
        default:
            return "History \(status.replacingOccurrences(of: "_", with: " "))"
        }
    }

    var accessibilityDescription: String {
        guard status == "recorded", let branch, let commitOID, let objectFormat else {
            return summary
        }
        return "Recorded design history branch \(branch), \(objectFormat) commit \(commitOID)"
    }

    private static func boundedText(_ value: String) -> String? {
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty || trimmed.utf8.count > 128 ? nil : trimmed
    }

    private static func isBoundedToken(_ value: String) -> Bool {
        !value.isEmpty && value.utf8.count <= 32 && value.utf8.allSatisfy {
            (97 ... 122).contains($0) || (48 ... 57).contains($0) || $0 == 95 || $0 == 45
        }
    }

    private static func isValidBranch(_ value: String) -> Bool {
        let parts = value.split(separator: "/", omittingEmptySubsequences: false)
        guard (1 ... 4).contains(parts.count) else { return false }
        return parts.allSatisfy { part in
            let bytes = Array(part.utf8)
            guard let first = bytes.first, (1 ... 63).contains(bytes.count) else { return false }
            let startsCorrectly = (97 ... 122).contains(first) || (48 ... 57).contains(first)
            return startsCorrectly && bytes.allSatisfy {
                (97 ... 122).contains($0) || (48 ... 57).contains($0) || $0 == 45
            }
        }
    }

    private static func isValidOID(_ value: String, format: String) -> Bool {
        let expectedLength: Int
        switch format {
        case "sha1": expectedLength = 40
        case "sha256": expectedLength = 64
        default: return false
        }
        return value.utf8.count == expectedLength && value.utf8.allSatisfy {
            (48 ... 57).contains($0) || (97 ... 102).contains($0)
        }
    }

    private enum CodingKeys: String, CodingKey {
        case status
        case branch
        case commitOID
        case objectFormat
        case errorCode
    }
}

enum VerificationDispositionStatus: String, Codable, Equatable, Sendable {
    case verifiedCorrect = "verified_correct"
    case verifiedWrong = "verified_wrong"
    case notVerifiable = "not_verifiable"
    case notAttempted = "not_attempted"
}

enum BriefVerificationCoverage: String, Codable, Equatable, Sendable {
    case fullBrief = "full_brief"
    case notCheckedAgainstFullBrief = "not_checked_against_full_brief"
}

enum GeometryIntegrityStatus: String, Codable, Equatable, Sendable {
    case verifiedCorrect = "verified_correct"
    case verifiedWrong = "verified_wrong"
    case notVerifiable = "not_verifiable"
    case notAttempted = "not_attempted"
    case notChecked = "not_checked"
}

struct RequirementVerificationRecord: Codable, Equatable, Sendable {
    let requirementID: String
    let assertionID: String?
    let status: VerificationDispositionStatus
    let expected: JSONValue
    let actual: JSONValue
    let units: String?
    let tolerance: JSONValue?
    let method: String
    let claimFromUserBrief: Bool
}

struct VersionVerificationRecord: Codable, Equatable, Sendable {
    let contractVersion: String
    let reportStatus: String
    let geometryIntegrity: GeometryIntegrityStatus
    let requirements: [RequirementVerificationRecord]
    let briefCoverage: BriefVerificationCoverage
    let evidenceIDs: [String]?
    let validationIDs: [String]?

    init(
        contractVersion: String,
        reportStatus: String,
        geometryIntegrity: GeometryIntegrityStatus,
        requirements: [RequirementVerificationRecord],
        briefCoverage: BriefVerificationCoverage,
        evidenceIDs: [String] = [],
        validationIDs: [String] = []
    ) {
        self.contractVersion = contractVersion
        self.reportStatus = reportStatus
        self.geometryIntegrity = geometryIntegrity
        self.requirements = requirements
        self.briefCoverage = briefCoverage
        self.evidenceIDs = evidenceIDs
        self.validationIDs = validationIDs
    }

    var reportedEvidenceIDs: [String] { evidenceIDs ?? [] }
    var reportedValidationIDs: [String] { validationIDs ?? [] }

    var passed: Bool? {
        if geometryIntegrity == .verifiedWrong
            || requirements.contains(where: { $0.status == .verifiedWrong })
        {
            return false
        }
        guard reportStatus == "pass",
              geometryIntegrity == .verifiedCorrect,
              briefCoverage == .fullBrief,
              !requirements.isEmpty,
              requirements.allSatisfy({ $0.status == .verifiedCorrect })
        else { return nil }
        return true
    }
}

struct VersionRecord: Codable, Equatable, Identifiable, Sendable {
    let id: String
    var displayName: String
    var runID: String?
    var submissionID: String?
    var requestID: String?
    var parentVersionID: String?
    var parentRunID: String?
    var generation: String?
    var history: DesignHistoryRecord?
    var state: VersionState
    private var completionPassed: Bool?
    var verification: VersionVerificationRecord?
    var passed: Bool? {
        get {
            if completionPassed == false { return false }
            if let verification { return verification.passed }
            return nil
        }
        // Deliberately write-only for true: terminal completion cannot create
        // verification evidence, so a subsequent read remains nil without it.
        set { completionPassed = newValue }
    }
    var partial: Bool
    var refusal: String?
    var assumptions: [String]
    var tier: String?
    var intent: String
    var createdAt: Date
    var acceptedAt: Date?
    var finishedAt: Date?
    var objects: [DesignObjectRecord]
    var evidence: [EvidenceRecord]
    var artifacts: [ArtifactRecord]
    var report: String?
    var projectionIssues: [ProjectionIssueRecord]
    var lastError: String?
    var retryAvailable: Bool?
    var monitoring = false

    init(
        id: String = UUID().uuidString,
        displayName: String,
        runID: String? = nil,
        submissionID: String? = nil,
        requestID: String? = nil,
        parentVersionID: String? = nil,
        parentRunID: String? = nil,
        generation: String? = nil,
        history: DesignHistoryRecord? = nil,
        state: VersionState,
        passed: Bool? = nil,
        verification: VersionVerificationRecord? = nil,
        partial: Bool = false,
        refusal: String? = nil,
        assumptions: [String] = [],
        tier: String? = nil,
        intent: String,
        createdAt: Date = .now,
        acceptedAt: Date? = nil,
        finishedAt: Date? = nil,
        objects: [DesignObjectRecord] = [],
        evidence: [EvidenceRecord] = [],
        artifacts: [ArtifactRecord] = [],
        report: String? = nil,
        projectionIssues: [ProjectionIssueRecord] = [],
        lastError: String? = nil,
        retryAvailable: Bool? = nil,
        monitoring: Bool = false
    ) {
        self.id = id
        self.displayName = displayName
        self.runID = runID
        self.submissionID = submissionID
        self.requestID = requestID
        self.parentVersionID = parentVersionID
        self.parentRunID = parentRunID
        self.generation = generation
        self.history = history
        self.state = state
        completionPassed = passed
        self.verification = verification
        self.partial = partial
        self.refusal = refusal
        self.assumptions = assumptions
        self.tier = tier
        self.intent = intent
        self.createdAt = createdAt
        self.acceptedAt = acceptedAt
        self.finishedAt = finishedAt
        self.objects = objects
        self.evidence = evidence
        self.artifacts = artifacts
        self.report = report
        self.projectionIssues = projectionIssues
        self.lastError = lastError
        self.retryAvailable = retryAvailable
        self.monitoring = monitoring
    }

    private enum CodingKeys: String, CodingKey {
        case id
        case displayName
        case runID
        case submissionID
        case requestID
        case parentVersionID
        case parentRunID
        case generation
        case history
        case state
        case completionPassed = "passed"
        case verification
        case partial
        case refusal
        case assumptions
        case tier
        case intent
        case createdAt
        case acceptedAt
        case finishedAt
        case objects
        case evidence
        case artifacts
        case report
        case projectionIssues
        case lastError
        case retryAvailable
        case monitoring
    }
}

struct ProjectManifest: Codable, Equatable, Sendable {
    static let currentSchemaVersion = 3

    var schemaVersion = currentSchemaVersion
    var workspaceID: String
    var designName: String
    var designSummary: String
    var draftBrief: String
    var attachments: [AttachmentReference]
    var acceptedRequests: [AcceptedRequestSnapshot]
    var versions: [VersionRecord]
    var selection: WorkspaceSelection?
    var panes: PaneRestorationState
    var camera: CameraRestorationState
    var forge: ForgeRestorationState
    var textScale: Double
    var resultReveal: ResultRevealState
    // Goal 9 v2 state. Optional mode is intentionally not used: an incomplete
    // choice is represented by modeChoice while mode retains the last truthful
    // presentation for lossless switching.
    var mode: WorkspaceMode
    var modeChoice: WorkspaceModeChoice
    var chat: ChatState
    var autopilot: AutopilotRestorationState
    var advanced: AdvancedRestorationState
    // v3 persists only a closed history selection. Remote locations,
    // credentials, fetched resources, and operation payloads are session-only.
    var history: HistoryRestorationState
    var createdAt: Date
    var updatedAt: Date

    init(
        workspaceID: String = UUID().uuidString,
        designName: String = "Untitled Design",
        designSummary: String = "",
        draftBrief: String = "",
        attachments: [AttachmentReference] = [],
        acceptedRequests: [AcceptedRequestSnapshot] = [],
        versions: [VersionRecord] = [],
        selection: WorkspaceSelection? = .design,
        panes: PaneRestorationState = PaneRestorationState(),
        camera: CameraRestorationState = CameraRestorationState(),
        forge: ForgeRestorationState = ForgeRestorationState(),
        textScale: Double = 1,
        resultReveal: ResultRevealState = ResultRevealState(),
        mode: WorkspaceMode = .autopilot,
        modeChoice: WorkspaceModeChoice = .incomplete,
        chat: ChatState = ChatState(),
        autopilot: AutopilotRestorationState = AutopilotRestorationState(),
        advanced: AdvancedRestorationState = AdvancedRestorationState(),
        history: HistoryRestorationState = HistoryRestorationState(),
        createdAt: Date = .now,
        updatedAt: Date = .now
    ) {
        self.workspaceID = workspaceID
        self.designName = designName
        self.designSummary = designSummary
        self.draftBrief = draftBrief
        self.attachments = attachments
        self.acceptedRequests = acceptedRequests
        self.versions = versions
        self.selection = selection
        self.panes = panes
        self.camera = camera
        self.forge = forge
        self.textScale = textScale
        self.resultReveal = resultReveal
        self.mode = mode
        self.modeChoice = modeChoice
        self.chat = chat
        self.autopilot = autopilot
        self.advanced = advanced
        self.history = history
        self.createdAt = createdAt
        self.updatedAt = updatedAt
    }

    private enum CodingKeys: String, CodingKey {
        case schemaVersion, workspaceID, designName, designSummary, draftBrief
        case attachments, acceptedRequests, versions, selection, panes, camera, forge
        case textScale, resultReveal, createdAt, updatedAt
        case mode, modeChoice, chat, autopilot, advanced, history
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let version = try c.decodeIfPresent(Int.self, forKey: .schemaVersion) ?? 1
        schemaVersion = version <= Self.currentSchemaVersion ? Self.currentSchemaVersion : version
        workspaceID = try c.decodeIfPresent(String.self, forKey: .workspaceID) ?? UUID().uuidString
        designName = try c.decodeIfPresent(String.self, forKey: .designName) ?? "Untitled Design"
        designSummary = try c.decodeIfPresent(String.self, forKey: .designSummary) ?? ""
        draftBrief = try c.decodeIfPresent(String.self, forKey: .draftBrief) ?? ""
        attachments = try c.decodeIfPresent([AttachmentReference].self, forKey: .attachments) ?? []
        acceptedRequests = try c.decodeIfPresent([AcceptedRequestSnapshot].self, forKey: .acceptedRequests) ?? []
        versions = try c.decodeIfPresent([VersionRecord].self, forKey: .versions) ?? []
        selection = try c.decodeIfPresent(WorkspaceSelection.self, forKey: .selection) ?? .design
        panes = try c.decodeIfPresent(PaneRestorationState.self, forKey: .panes) ?? PaneRestorationState()
        camera = try c.decodeIfPresent(CameraRestorationState.self, forKey: .camera) ?? CameraRestorationState()
        forge = try c.decodeIfPresent(ForgeRestorationState.self, forKey: .forge) ?? ForgeRestorationState()
        textScale = try c.decodeIfPresent(Double.self, forKey: .textScale) ?? 1
        resultReveal = try c.decodeIfPresent(ResultRevealState.self, forKey: .resultReveal) ?? ResultRevealState()
        createdAt = try c.decodeIfPresent(Date.self, forKey: .createdAt) ?? .now
        updatedAt = try c.decodeIfPresent(Date.self, forKey: .updatedAt) ?? createdAt
        history = try c.decodeIfPresent(
            HistoryRestorationState.self,
            forKey: .history
        ) ?? HistoryRestorationState()

        if version <= 1 {
            // v1 was the engineering studio. Opening it must never present a
            // new-project chooser or silently resubmit an old request.
            mode = .advanced
            modeChoice = .complete(.advanced)
            chat = ChatState()
            autopilot = AutopilotRestorationState()
            advanced = AdvancedRestorationState(selection: selection, panes: panes, camera: camera, forge: forge)
        } else {
            mode = try c.decodeIfPresent(WorkspaceMode.self, forKey: .mode) ?? .autopilot
            modeChoice = try c.decodeIfPresent(WorkspaceModeChoice.self, forKey: .modeChoice) ?? .incomplete
            chat = try c.decodeIfPresent(ChatState.self, forKey: .chat) ?? ChatState()
            autopilot = try c.decodeIfPresent(AutopilotRestorationState.self, forKey: .autopilot) ?? AutopilotRestorationState()
            advanced = try c.decodeIfPresent(AdvancedRestorationState.self, forKey: .advanced) ?? AdvancedRestorationState(selection: selection, panes: panes, camera: camera, forge: forge)
        }
    }
}

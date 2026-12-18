import Foundation

enum JSONValue: Codable, Equatable, Sendable {
    case object([String: JSONValue])
    case array([JSONValue])
    case string(String)
    case integer(Int64)
    case unsignedInteger(UInt64)
    case number(Double)
    case bool(Bool)
    case null

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() {
            self = .null
        } else if let value = try? container.decode(Bool.self) {
            self = .bool(value)
        } else if let value = try? container.decode(Int64.self) {
            self = .integer(value)
        } else if let value = try? container.decode(UInt64.self) {
            self = .unsignedInteger(value)
        } else if let value = try? container.decode(Double.self) {
            self = .number(value)
        } else if let value = try? container.decode(String.self) {
            self = .string(value)
        } else if let value = try? container.decode([String: JSONValue].self) {
            self = .object(value)
        } else if let value = try? container.decode([JSONValue].self) {
            self = .array(value)
        } else {
            throw DecodingError.dataCorruptedError(
                in: container,
                debugDescription: "Unsupported JSON value"
            )
        }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case let .object(value): try container.encode(value)
        case let .array(value): try container.encode(value)
        case let .string(value): try container.encode(value)
        case let .integer(value): try container.encode(value)
        case let .unsignedInteger(value): try container.encode(value)
        case let .number(value): try container.encode(value)
        case let .bool(value): try container.encode(value)
        case .null: try container.encodeNil()
        }
    }

    var objectValue: [String: JSONValue]? {
        guard case let .object(value) = self else { return nil }
        return value
    }

    var arrayValue: [JSONValue]? {
        guard case let .array(value) = self else { return nil }
        return value
    }

    var stringValue: String? {
        switch self {
        case let .string(value): value
        case let .integer(value): String(value)
        case let .unsignedInteger(value): String(value)
        case let .number(value): String(value)
        case let .bool(value): String(value)
        default: nil
        }
    }

    var boolValue: Bool? {
        guard case let .bool(value) = self else { return nil }
        return value
    }

    var integerValue: UInt64? {
        switch self {
        case let .unsignedInteger(value):
            value
        case let .integer(value) where value >= 0:
            UInt64(value)
        case let .number(value) where value.isFinite && value >= 0 && value.rounded() == value:
            UInt64(exactly: value)
        case let .string(value):
            UInt64(value)
        default:
            nil
        }
    }

    var doubleValue: Double? {
        switch self {
        case let .number(value):
            value
        case let .integer(value):
            Double(value)
        case let .unsignedInteger(value):
            Double(value)
        case let .string(value):
            Double(value)
        default:
            nil
        }
    }

    subscript(key: String) -> JSONValue? {
        objectValue?[key]
    }

    var conciseDescription: String {
        switch self {
        case let .string(value): value
        case let .integer(value): value.formatted()
        case let .unsignedInteger(value): value.formatted()
        case let .number(value): value.formatted()
        case let .bool(value): value ? "true" : "false"
        case .null: "Unavailable"
        case let .array(values): values.map(\.conciseDescription).joined(separator: ", ")
        case let .object(values):
            values
                .sorted { $0.key < $1.key }
                .map { "\($0.key): \($0.value.conciseDescription)" }
                .joined(separator: ", ")
        }
    }
}

/// Lossless Swift envelope for Python's canonical universal engineering schema.
///
/// Domain views read bounded fields from `root`; encoding writes the untouched
/// JSON tree so fields introduced by a newer server survive a native round trip.
struct UniversalProjectDocument: Codable, Equatable, Sendable {
    let root: JSONValue
    let engineeringProgram: EngineeringProgramProjection?
    /// Separate server projection; it is never decoded from engineering-program JSON.
    let releaseAuthority: VerifiedReleaseAuthorityProjection?
    let competencyAuthority: VerifiedCompetencyAuthorityProjection?

    init(from decoder: Decoder) throws {
        try self.init(root: JSONValue(from: decoder))
    }

    init(
        root value: JSONValue,
        releaseAuthority: VerifiedReleaseAuthorityProjection? = nil,
        competencyAuthority: VerifiedCompetencyAuthorityProjection? = nil
    ) throws {
        guard
            value["contract_id"]?.stringValue
                == "lattice.universal-mechanical-engineering-project",
            value["contract_version"]?.stringValue?.split(separator: ".").first == "1",
            value["spec"]?.objectValue != nil,
            value["graph"]?.objectValue != nil
        else {
            throw DecodingError.dataCorrupted(
                .init(codingPath: [], debugDescription: "Incompatible universal project contract")
            )
        }
        engineeringProgram = try value["engineering_program"].map {
            try EngineeringProgramProjection($0)
        }
        self.releaseAuthority = releaseAuthority
        self.competencyAuthority = competencyAuthority
        root = value
    }

    func encode(to encoder: Encoder) throws {
        try root.encode(to: encoder)
    }

    var originalRequest: String {
        root["spec"]?["original_user_request"]?.stringValue ?? ""
    }

    var hierarchy: [JSONValue] {
        root["graph"]?["nodes"]?.arrayValue ?? []
    }
}

struct VerifiedCompetencySubjectProjection: Equatable, Sendable {
    let subjectID: String
    let authorityGeneration: String?
    let verifiedGapCount: UInt64
    let activeAwardCount: Int
    let withdrawnAwardCount: Int
}
struct VerifiedCompetencyAuthorityProjection: Equatable, Sendable {
    let subjectsTruncated: Bool
    let subjects: [VerifiedCompetencySubjectProjection]
    init(_ value: JSONValue) throws {
        let root = try EngineeringProgramDecoder.object(value, label: "competency_authority")
        if let typedSubjects = root["subjects"]?.arrayValue, root["projection_version"] == nil {
            subjectsTruncated = try EngineeringProgramDecoder.boolean(root, "subjects_truncated", label: "competency_authority")
            subjects = try typedSubjects.map { value in
                let subject = try EngineeringProgramDecoder.object(value, label: "competency subject")
                let active = subject["active_awards"]?.arrayValue ?? []
                let history = subject["award_history"]?.arrayValue ?? []
                guard let gap = subject["verified_gap_count"]?.integerValue else { throw EngineeringProgramDecoder.failure("competency subject gap is invalid") }
                return VerifiedCompetencySubjectProjection(subjectID: try EngineeringProgramDecoder.id(subject, "subject_id", label: "competency subject"), authorityGeneration: subject["authority_generation"]?.stringValue, verifiedGapCount: gap, activeAwardCount: active.count, withdrawnAwardCount: history.filter { $0["withdrawal"] != .null }.count)
            }
            return
        }
        guard root["projection_version"]?.integerValue == 1,
              root["requested_subject_id"] == .null,
              let subjects = root["subjects"]?.arrayValue,
              let available = root["available_subject_ids"]?.arrayValue,
              subjects.count <= 256, available.count == subjects.count
        else { throw EngineeringProgramDecoder.failure("competency authority is incompatible") }
        subjectsTruncated = try EngineeringProgramDecoder.boolean(root, "subjects_truncated", label: "competency_authority")
        self.subjects = try subjects.map { value in
            let subject = try EngineeringProgramDecoder.object(value, label: "competency subject")
            let id = try EngineeringProgramDecoder.id(subject, "subject_id", label: "competency subject")
            guard subject["verified"]?.objectValue != nil, available.contains(.string(id)) else { throw EngineeringProgramDecoder.failure("competency subject is invalid") }
            let verified = subject["verified"]!.objectValue!
            guard verified["authority"]?.stringValue == "CompetencyAwardService", let active = verified["active_awards"]?.arrayValue, let history = verified["award_history"]?.arrayValue, active.count <= 256, history.count <= 256 else { throw EngineeringProgramDecoder.failure("verified competency authority is invalid") }
            let withdrawn = history.filter { $0["active"]?.boolValue == false }.count
            guard let gap = verified["gap_count"]?.integerValue else { throw EngineeringProgramDecoder.failure("verified competency gap is invalid") }
            return VerifiedCompetencySubjectProjection(subjectID: id, authorityGeneration: subject["projection"]?["authority_generation"]?.stringValue, verifiedGapCount: gap, activeAwardCount: active.count, withdrawnAwardCount: withdrawn)
        }
    }
}

enum ReleaseAuthorityStatus: String, Equatable, Sendable {
    case reviewing
    case authorized
    case withdrawn
}

struct ReleaseAuditOriginProjection: Equatable, Sendable {
    let generation: String
    let parentGeneration: String?
    let stateHash: String
    let createdAt: String
}

struct ReleaseAuthorizationProjection: Equatable, Sendable {
    let id: String
    let authorizationHash: String
    let projectID: String
    let revisionID: String
    let reviewedGenerationID: String
    let reviewedGenerationStateHash: String
    let verifiedStateID: String
    let verifiedStateHash: String
}

/// Strict, server-produced release authority. No native state can create it.
struct VerifiedReleaseAuthorityProjection: Equatable, Sendable {
    let projectID: String
    let stateID: String
    let generation: String
    let revisionID: String
    let stateHash: String
    let reviewedGenerationStateHash: String
    let status: ReleaseAuthorityStatus
    let authorization: ReleaseAuthorizationProjection?
    let authorizationOrigin: ReleaseAuditOriginProjection?
    let withdrawalID: String?
    let withdrawalHash: String?
    let withdrawalOrigin: ReleaseAuditOriginProjection?

    init(_ value: JSONValue) throws {
        let label = "release_authority"
        let root = try EngineeringProgramDecoder.object(value, label: label)
        if let audit = root["audit"]?.objectValue {
            let baseline = try EngineeringProgramDecoder.requiredObject(root, "baseline", label: label)
            projectID = try EngineeringProgramDecoder.id(baseline, "project_id", label: label)
            stateID = try EngineeringProgramDecoder.id(baseline, "state_id", label: label)
            generation = try EngineeringProgramDecoder.id(baseline, "generation", label: label)
            revisionID = try EngineeringProgramDecoder.id(baseline, "revision_id", label: label)
            stateHash = try Self.digest(baseline, "state_hash", label: label)
            reviewedGenerationStateHash = try Self.digest(baseline, "reviewed_generation_state_hash", label: label)
            guard let parsed = ReleaseAuthorityStatus(rawValue: try EngineeringProgramDecoder.id(root, "authority_status", label: label)) else { throw EngineeringProgramDecoder.failure("release authority status is invalid") }
            status = parsed
            authorization = try Self.authorization(root["authorization"], projectID: projectID, stateID: stateID, generation: generation, revisionID: revisionID, stateHash: stateHash, reviewedGenerationStateHash: reviewedGenerationStateHash)
            authorizationOrigin = try Self.origin(audit["authorization_origin"], label: "\(label).authorization_origin")
            withdrawalID = try Self.requiredOptionalID(audit, "withdrawal_id", label: "\(label).audit")
            withdrawalHash = try Self.requiredOptionalDigest(audit, "withdrawal_hash", label: "\(label).audit")
            withdrawalOrigin = try Self.origin(audit["withdrawal_origin"], label: "\(label).withdrawal_origin")
            return
        }
        try Self.exactKeys(
            root,
            [
                "baseline", "decision_status", "authority_status", "authorization",
                "projection", "authorization_origin", "withdrawal_origin",
            ],
            label: label
        )
        _ = try EngineeringProgramDecoder.requiredObject(root, "decision_status", label: label)
        let baseline = try EngineeringProgramDecoder.requiredObject(
            root,
            "baseline",
            label: label
        )
        try Self.exactKeys(
            baseline,
            [
                "project_id", "state_id", "generation", "revision_id", "state_hash",
                "reviewed_generation_state_hash",
            ],
            label: "\(label).baseline"
        )
        projectID = try EngineeringProgramDecoder.id(baseline, "project_id", label: "\(label).baseline")
        stateID = try EngineeringProgramDecoder.id(baseline, "state_id", label: "\(label).baseline")
        generation = try EngineeringProgramDecoder.id(baseline, "generation", label: "\(label).baseline")
        revisionID = try EngineeringProgramDecoder.id(baseline, "revision_id", label: "\(label).baseline")
        stateHash = try Self.digest(baseline, "state_hash", label: "\(label).baseline")
        reviewedGenerationStateHash = try Self.digest(
            baseline,
            "reviewed_generation_state_hash",
            label: "\(label).baseline"
        )
        guard let parsedStatus = ReleaseAuthorityStatus(
            rawValue: try EngineeringProgramDecoder.id(root, "authority_status", label: label)
        ) else {
            throw EngineeringProgramDecoder.failure("\(label).authority_status is unsupported")
        }
        status = parsedStatus
        let projection = try EngineeringProgramDecoder.requiredObject(root, "projection", label: label)
        try Self.exactKeys(
            projection,
            [
                "status", "authorization_id", "authorization_hash", "authorization_generation",
                "withdrawal_id", "withdrawal_hash", "withdrawal_generation", "in_sync",
            ],
            label: "\(label).projection"
        )
        guard try EngineeringProgramDecoder.id(projection, "status", label: "\(label).projection") == status.rawValue,
              try EngineeringProgramDecoder.boolean(projection, "in_sync", label: "\(label).projection")
        else {
            throw EngineeringProgramDecoder.failure("\(label) is not an in-sync authority result")
        }
        authorization = try Self.authorization(
            root["authorization"],
            projectID: projectID,
            stateID: stateID,
            generation: generation,
            revisionID: revisionID,
            stateHash: stateHash,
            reviewedGenerationStateHash: reviewedGenerationStateHash
        )
        authorizationOrigin = try Self.origin(root["authorization_origin"], label: "\(label).authorization_origin")
        withdrawalID = try Self.requiredOptionalID(
            projection,
            "withdrawal_id",
            label: "\(label).projection"
        )
        withdrawalHash = try Self.requiredOptionalDigest(
            projection,
            "withdrawal_hash",
            label: "\(label).projection"
        )
        withdrawalOrigin = try Self.origin(root["withdrawal_origin"], label: "\(label).withdrawal_origin")
        let authorizationID = try Self.requiredOptionalID(
            projection,
            "authorization_id",
            label: "\(label).projection"
        )
        let authorizationHash = try Self.requiredOptionalDigest(
            projection,
            "authorization_hash",
            label: "\(label).projection"
        )
        let authorizationGeneration = try Self.requiredOptionalID(
            projection,
            "authorization_generation",
            label: "\(label).projection"
        )
        let withdrawalGeneration = try Self.requiredOptionalID(
            projection,
            "withdrawal_generation",
            label: "\(label).projection"
        )
        switch status {
        case .reviewing:
            guard authorization == nil, authorizationOrigin == nil,
                  authorizationID == nil, authorizationHash == nil, authorizationGeneration == nil,
                  withdrawalID == nil, withdrawalHash == nil, withdrawalGeneration == nil,
                  withdrawalOrigin == nil
            else { throw EngineeringProgramDecoder.failure("\(label) reviewing provenance is invalid") }
        case .authorized:
            guard let authorization, let authorizationOrigin,
                  authorizationID == authorization.id,
                  authorizationHash == authorization.authorizationHash,
                  authorizationGeneration == authorizationOrigin.generation,
                  withdrawalID == nil, withdrawalHash == nil, withdrawalGeneration == nil,
                  withdrawalOrigin == nil
            else { throw EngineeringProgramDecoder.failure("\(label) authorized provenance is invalid") }
        case .withdrawn:
            guard authorization == nil, authorizationOrigin != nil,
                  authorizationID != nil, authorizationHash != nil,
                  authorizationGeneration == authorizationOrigin?.generation,
                  withdrawalID != nil, withdrawalHash != nil,
                  withdrawalGeneration == withdrawalOrigin?.generation,
                  withdrawalOrigin != nil
            else { throw EngineeringProgramDecoder.failure("\(label) withdrawal provenance is invalid") }
        }
    }

    private static func authorization(
        _ value: JSONValue?,
        projectID: String,
        stateID: String,
        generation: String,
        revisionID: String,
        stateHash: String,
        reviewedGenerationStateHash: String
    ) throws -> ReleaseAuthorizationProjection? {
        guard let value else { throw EngineeringProgramDecoder.failure("release_authority.authorization is missing") }
        if case .null = value { return nil }
        let record = try EngineeringProgramDecoder.object(value, label: "release_authority.authorization")
        let result = ReleaseAuthorizationProjection(
            id: try EngineeringProgramDecoder.id(record, "id", label: "release_authority.authorization"),
            authorizationHash: try digest(record, "authorization_hash", label: "release_authority.authorization"),
            projectID: try EngineeringProgramDecoder.id(record, "project_id", label: "release_authority.authorization"),
            revisionID: try EngineeringProgramDecoder.id(record, "revision_id", label: "release_authority.authorization"),
            reviewedGenerationID: try EngineeringProgramDecoder.id(record, "reviewed_generation_id", label: "release_authority.authorization"),
            reviewedGenerationStateHash: try digest(record, "reviewed_generation_state_hash", label: "release_authority.authorization"),
            verifiedStateID: try EngineeringProgramDecoder.id(record, "verified_state_id", label: "release_authority.authorization"),
            verifiedStateHash: try digest(record, "verified_state_hash", label: "release_authority.authorization")
        )
        guard result.projectID == projectID,
              result.revisionID == revisionID,
              result.reviewedGenerationID == generation,
              result.reviewedGenerationStateHash == reviewedGenerationStateHash,
              result.verifiedStateID == stateID,
              result.verifiedStateHash == stateHash
        else { throw EngineeringProgramDecoder.failure("release authorization does not bind its baseline") }
        return result
    }

    private static func origin(_ value: JSONValue?, label: String) throws -> ReleaseAuditOriginProjection? {
        guard let value else { throw EngineeringProgramDecoder.failure("\(label) is missing") }
        if case .null = value { return nil }
        let record = try EngineeringProgramDecoder.object(value, label: label)
        try exactKeys(record, ["generation", "parent_generation", "state_hash", "created_at"], label: label)
        return ReleaseAuditOriginProjection(
            generation: try EngineeringProgramDecoder.id(record, "generation", label: label),
            parentGeneration: try EngineeringProgramDecoder.optionalID(record, "parent_generation", label: label),
            stateHash: try digest(record, "state_hash", label: label),
            createdAt: try canonicalTimestamp(
                EngineeringProgramDecoder.text(record, "created_at", label: label),
                label: "\(label).created_at"
            )
        )
    }

    private static func exactKeys(
        _ object: [String: JSONValue],
        _ keys: Set<String>,
        label: String
    ) throws {
        guard Set(object.keys) == keys else {
            throw EngineeringProgramDecoder.failure("\(label) has an incompatible field set")
        }
    }

    private static func digest(
        _ object: [String: JSONValue],
        _ key: String,
        label: String
    ) throws -> String {
        let value = try EngineeringProgramDecoder.id(object, key, label: label)
        return try normalizeDigest(value, label: "\(label).\(key)")
    }

    private static func requiredOptionalID(
        _ object: [String: JSONValue],
        _ key: String,
        label: String
    ) throws -> String? {
        guard object[key] != nil else { throw EngineeringProgramDecoder.failure("\(label).\(key) is missing") }
        return try EngineeringProgramDecoder.optionalID(object, key, label: label)
    }

    private static func requiredOptionalDigest(
        _ object: [String: JSONValue],
        _ key: String,
        label: String
    ) throws -> String? {
        guard let value = object[key] else { throw EngineeringProgramDecoder.failure("\(label).\(key) is missing") }
        if case .null = value { return nil }
        guard case let .string(text) = value else {
            throw EngineeringProgramDecoder.failure("\(label).\(key) must be a digest or null")
        }
        return try normalizeDigest(text, label: "\(label).\(key)")
    }

    private static func normalizeDigest(_ value: String, label: String) throws -> String {
        let normalized = value.hasPrefix("sha256:") ? String(value.dropFirst(7)) : value
        guard normalized.count == 64,
              normalized.unicodeScalars.allSatisfy({
                  CharacterSet(charactersIn: "0123456789abcdefABCDEF").contains($0)
              })
        else { throw EngineeringProgramDecoder.failure("\(label) must be a SHA-256 digest") }
        return normalized.lowercased()
    }

    private static func canonicalTimestamp(_ value: String, label: String) throws -> String {
        let bytes = Array(value.utf8)
        let timezoneStart = bytes.last == 90 ? bytes.count - 1 : bytes.count - 6
        guard (20...32).contains(bytes.count),
              bytes.last == 90 || (bytes.count >= 25 && bytes[timezoneStart] == 43 && bytes[timezoneStart + 3] == 58),
              bytes[4] == 45, bytes[7] == 45, bytes[10] == 84,
              bytes[13] == 58, bytes[16] == 58
        else { throw EngineeringProgramDecoder.failure("\(label) must be a canonical RFC3339 UTC timestamp") }
        func digits(_ range: Range<Int>) -> Bool {
            bytes[range].allSatisfy { (48...57).contains($0) }
        }
        guard digits(0..<4), digits(5..<7), digits(8..<10), digits(11..<13),
              digits(14..<16), digits(17..<19),
              (timezoneStart == 19 || (timezoneStart >= 21 && bytes[19] == 46 && digits(20..<timezoneStart)))
        else { throw EngineeringProgramDecoder.failure("\(label) must be a canonical RFC3339 UTC timestamp") }
        func number(_ range: Range<Int>) -> Int {
            Int(String(decoding: bytes[range], as: UTF8.self)) ?? -1
        }
        let year = number(0..<4)
        let month = number(5..<7)
        let day = number(8..<10)
        let hour = number(11..<13)
        let minute = number(14..<16)
        let second = number(17..<19)
        let leapYear = year % 4 == 0 && (year % 100 != 0 || year % 400 == 0)
        let maximumDay: Int
        switch month {
        case 1, 3, 5, 7, 8, 10, 12: maximumDay = 31
        case 4, 6, 9, 11: maximumDay = 30
        case 2: maximumDay = leapYear ? 29 : 28
        default: maximumDay = 0
        }
        guard year > 0, day >= 1, day <= maximumDay, hour <= 23, minute <= 59, second <= 59
        else { throw EngineeringProgramDecoder.failure("\(label) must be a canonical RFC3339 UTC timestamp") }
        return value
    }
}

struct EngineeringCheckpointCounts: Equatable, Sendable {
    var completed = 0
    var notApplicable = 0
    var completedPartial = 0
    var blocked = 0
    var refused = 0
    var executed = 0
    var reused = 0
    var pending = 0
    var unknown = 0
}

struct EngineeringLifecycleProjection: Equatable, Sendable, Identifiable {
    let id: String
    let stage: String
    let sequence: UInt64
    let status: String
    let entryCriteriaCount: Int
    let exitCriteriaCount: Int
    let requiredEvidenceCount: Int
    let authorityCount: Int
}

struct EngineeringWorkPackageProjection: Equatable, Sendable, Identifiable {
    let id: String
    let title: String
    let stage: String
    let status: String
    let taskCount: Int
    let dependencyCount: Int
    let competencyCount: Int
    let riskCount: Int
}

struct EngineeringGraphSummaryProjection: Equatable, Sendable {
    let requirementCount: Int
    let requirementNodeCount: Int
    let analysisTaskCount: Int
    let analysisTaskNodeCount: Int
    let analysisClaimCount: Int
    let productNodeCount: Int
    let productEdgeCount: Int
    let interfaceCount: Int
    let parameterCount: Int
    let artifactCount: Int
    let configurationCount: Int
    let claimCount: Int
    let passedClaimCount: Int
    let staleClaimCount: Int
    let evidenceBindingCount: Int
    let currentEvidenceBindingCount: Int
    let truthStateCounts: [String: Int]
}

struct EngineeringCompetencyRequirementProjection: Equatable, Sendable, Identifiable {
    let id: String
    let taskID: String
    let competencyID: String
    let requiredLevel: UInt64
    /// Raw engineering-program assessment; it is not a verified competency award.
    let programDeclaredAssessedLevel: UInt64?
    let gap: UInt64
    let rationale: String
    let riskDriverCount: Int
    let matchedSignalCount: Int
}

struct EngineeringCompetencyProjection: Equatable, Sendable {
    let taxonomyID: String
    let taxonomyVersion: String
    let requirements: [EngineeringCompetencyRequirementProjection]
    let requirementTotal: Int
    let assessmentTotal: Int
    let gapTotal: UInt64
    let unmetRequirementCount: Int
}

struct EngineeringCapabilityProjection: Equatable, Sendable, Identifiable {
    let id: String
    let capabilityKey: String
    let version: String
    let availability: String
    let acquisitionMode: String
    let acquisitionSource: String
    let acquiredAt: String
    let approvalRequired: Bool
    let acquisitionRequested: Bool
    let limitations: [String]
    let limitationTotal: Int
}

struct EngineeringCapabilityRegistryProjection: Equatable, Sendable {
    let registryVersion: String
    let capturedAt: String
    let records: [EngineeringCapabilityProjection]
    let recordTotal: Int
    let availableCount: Int
    let acquisitionRequestCount: Int
    let limitationTotal: Int
}

struct EngineeringNotebookActionProjection: Equatable, Sendable, Identifiable {
    let id: String
    let sequence: UInt64
    let createdAt: String
    let author: String
    let entryType: String
    let text: String
    let limitationCount: Int
}

struct EngineeringRiskProjection: Equatable, Sendable, Identifiable {
    let id: String
    let description: String
    let likelihood: String
    let severity: String
    let owner: String
    let status: String
    let mitigationCount: Int
}

struct EngineeringConfigurationProjection: Equatable, Sendable, Identifiable {
    let id: String
    let name: String
    let baseline: String
    let status: String
    let fingerprint: String
    let nodeCount: Int
    let parameterCount: Int
}

struct EngineeringReleaseBoundaryProjection: Equatable, Sendable, Identifiable {
    let id: String
    let kind: String
    /// Raw engineering-program workflow label; it is not release authority.
    let programDeclaredStatus: String
    let configurationCount: Int
    let mandatoryRequirementCount: Int
    let claimCount: Int
    let authorityCount: Int
}

struct EngineeringInvalidationProjection: Equatable, Sendable, Identifiable {
    let id: String
    let reason: String
    let priorRevisionID: String
    let newRevisionID: String
    let createdAt: String
    let changedCount: Int
    let staleDescendantCount: Int
    let carriedEvidenceCount: Int
}

struct EngineeringProgramProjection: Equatable, Sendable {
    private static let lifecycleStages = [
        "need",
        "stakeholder_requirements",
        "concept_of_operations",
        "system_requirements",
        "architecture_definition",
        "concept_design",
        "preliminary_design",
        "detailed_design",
        "analysis_and_simulation",
        "prototype_realization",
        "verification",
        "validation",
        "production_release",
        "operation_and_sustainment",
        "retirement_and_disposal",
    ]
    private static let truthStates = Set([
        "deterministic",
        "solver",
        "physical",
        "visual",
        "estimated",
        "assumed",
        "failed",
        "blocked",
        "unsupported",
        "specialist_authority",
    ])
    private static let rowLimit = 16

    let programID: String
    let projectID: String
    let revisionID: String
    let lifecycle: [EngineeringLifecycleProjection]
    let workPackages: [EngineeringWorkPackageProjection]
    let workPackageTotal: Int
    let graphs: EngineeringGraphSummaryProjection
    let competency: EngineeringCompetencyProjection
    let capabilities: EngineeringCapabilityRegistryProjection
    let notebookActions: [EngineeringNotebookActionProjection]
    let notebookActionTotal: Int
    let risks: [EngineeringRiskProjection]
    let riskTotal: Int
    let configurations: [EngineeringConfigurationProjection]
    let configurationTotal: Int
    let releaseBoundaries: [EngineeringReleaseBoundaryProjection]
    let releaseBoundaryTotal: Int
    let authorityRecordTotal: Int
    let invalidations: [EngineeringInvalidationProjection]
    let invalidationTotal: Int
    let staleRecordCount: Int
    let checkpointCounts: EngineeringCheckpointCounts

    init(_ value: JSONValue) throws {
        let program = try EngineeringProgramDecoder.object(
            value,
            label: "engineering_program"
        )
        guard try EngineeringProgramDecoder.id(
            program,
            "contract_id",
            label: "engineering_program"
        ) == "lattice.engineering-program",
            try EngineeringProgramDecoder.id(
                program,
                "contract_version",
                label: "engineering_program"
            ).split(separator: ".").first == "1"
        else {
            throw EngineeringProgramDecoder.failure(
                "engineering_program contract is incompatible"
            )
        }
        programID = try EngineeringProgramDecoder.id(
            program,
            "program_id",
            label: "engineering_program"
        )
        projectID = try EngineeringProgramDecoder.id(
            program,
            "project_id",
            label: "engineering_program"
        )
        revisionID = try EngineeringProgramDecoder.id(
            program,
            "revision_id",
            label: "engineering_program"
        )

        let lifecycleResult = try Self.decodeLifecycle(program)
        lifecycle = lifecycleResult.rows
        checkpointCounts = lifecycleResult.counts
        let workPackageResult = try Self.decodeWorkPackages(program)
        workPackages = workPackageResult.rows
        workPackageTotal = workPackageResult.total
        graphs = try Self.decodeGraphs(program)
        competency = try Self.decodeCompetency(program)
        capabilities = try Self.decodeCapabilities(program)
        let notebookResult = try Self.decodeNotebook(program)
        notebookActions = notebookResult.rows
        notebookActionTotal = notebookResult.total
        let riskResult = try Self.decodeRisks(program)
        risks = riskResult.rows
        riskTotal = riskResult.total
        let configurationResult = try Self.decodeConfigurations(program)
        configurations = configurationResult.rows
        configurationTotal = configurationResult.total
        let authorities = try Self.decodeAuthorities(program)
        authorityRecordTotal = authorities.count
        let releaseResult = try Self.decodeReleases(program, authorities: authorities)
        releaseBoundaries = releaseResult.rows
        releaseBoundaryTotal = releaseResult.total
        let invalidationResult = try Self.decodeInvalidations(program)
        invalidations = invalidationResult.rows
        invalidationTotal = invalidationResult.total
        staleRecordCount = try EngineeringProgramDecoder.strings(
            program,
            "stale_record_ids",
            label: "engineering_program"
        ).count
    }

    private static func decodeLifecycle(
        _ program: [String: JSONValue]
    ) throws -> (rows: [EngineeringLifecycleProjection], counts: EngineeringCheckpointCounts) {
        let values = try EngineeringProgramDecoder.array(
            program,
            "lifecycle_checkpoints",
            label: "engineering_program"
        )
        guard values.count == lifecycleStages.count else {
            throw EngineeringProgramDecoder.failure(
                "engineering_program lifecycle_checkpoints must contain 15 stages"
            )
        }
        var counts = EngineeringCheckpointCounts()
        var rows: [EngineeringLifecycleProjection] = []
        for (index, value) in values.enumerated() {
            let label = "engineering_program.lifecycle_checkpoints[\(index)]"
            let record = try EngineeringProgramDecoder.object(value, label: label)
            let stage = try EngineeringProgramDecoder.id(record, "stage", label: label)
            let sequence = try EngineeringProgramDecoder.integer(
                record,
                "sequence",
                label: label
            )
            guard stage == lifecycleStages[index], sequence == UInt64(index + 1) else {
                throw EngineeringProgramDecoder.failure(
                    "\(label) is out of canonical lifecycle order"
                )
            }
            let status = try EngineeringProgramDecoder.id(record, "status", label: label)
            switch status {
            case "completed": counts.completed += 1
            case "not_applicable": counts.notApplicable += 1
            case "completed_partial": counts.completedPartial += 1
            case "blocked": counts.blocked += 1
            case "refused": counts.refused += 1
            case "executed": counts.executed += 1
            case "reused": counts.reused += 1
            case "pending": counts.pending += 1
            default: counts.unknown += 1
            }
            rows.append(EngineeringLifecycleProjection(
                id: try EngineeringProgramDecoder.id(record, "id", label: label),
                stage: stage,
                sequence: sequence,
                status: status,
                entryCriteriaCount: try EngineeringProgramDecoder.strings(
                    record,
                    "entry_criteria",
                    label: label
                ).count,
                exitCriteriaCount: try EngineeringProgramDecoder.strings(
                    record,
                    "exit_criteria",
                    label: label
                ).count,
                requiredEvidenceCount: try EngineeringProgramDecoder.strings(
                    record,
                    "required_evidence_ids",
                    label: label
                ).count,
                authorityCount: try EngineeringProgramDecoder.strings(
                    record,
                    "authority_record_ids",
                    label: label
                ).count
            ))
        }
        return (rows, counts)
    }

    private static func decodeWorkPackages(
        _ program: [String: JSONValue]
    ) throws -> (rows: [EngineeringWorkPackageProjection], total: Int) {
        let values = try EngineeringProgramDecoder.array(
            program,
            "work_packages",
            label: "engineering_program"
        )
        var rows: [EngineeringWorkPackageProjection] = []
        for (index, value) in values.enumerated() {
            let label = "engineering_program.work_packages[\(index)]"
            let record = try EngineeringProgramDecoder.object(value, label: label)
            let row = EngineeringWorkPackageProjection(
                id: try EngineeringProgramDecoder.id(record, "id", label: label),
                title: try EngineeringProgramDecoder.text(record, "title", label: label),
                stage: try EngineeringProgramDecoder.id(record, "stage", label: label),
                status: try EngineeringProgramDecoder.id(record, "status", label: label),
                taskCount: try EngineeringProgramDecoder.strings(
                    record,
                    "task_ids",
                    label: label
                ).count,
                dependencyCount: try EngineeringProgramDecoder.strings(
                    record,
                    "dependency_work_package_ids",
                    label: label
                ).count,
                competencyCount: try EngineeringProgramDecoder.strings(
                    record,
                    "required_competency_ids",
                    label: label
                ).count,
                riskCount: try EngineeringProgramDecoder.strings(
                    record,
                    "risk_ids",
                    label: label
                ).count
            )
            if rows.count < rowLimit { rows.append(row) }
        }
        return (rows, values.count)
    }

    private static func decodeGraphs(
        _ program: [String: JSONValue]
    ) throws -> EngineeringGraphSummaryProjection {
        let requirement = try EngineeringProgramDecoder.requiredObject(
            program,
            "requirement_graph",
            label: "engineering_program"
        )
        let analysis = try EngineeringProgramDecoder.requiredObject(
            program,
            "analysis_graph",
            label: "engineering_program"
        )
        let product = try EngineeringProgramDecoder.requiredObject(
            program,
            "product_definition_graph",
            label: "engineering_program"
        )
        let claimGraph = try EngineeringProgramDecoder.requiredObject(
            program,
            "claim_evidence_graph",
            label: "engineering_program"
        )
        _ = try EngineeringProgramDecoder.id(
            requirement,
            "id",
            label: "engineering_program.requirement_graph"
        )
        _ = try EngineeringProgramDecoder.id(
            analysis,
            "id",
            label: "engineering_program.analysis_graph"
        )
        _ = try EngineeringProgramDecoder.id(
            product,
            "id",
            label: "engineering_program.product_definition_graph"
        )
        _ = try EngineeringProgramDecoder.id(
            claimGraph,
            "id",
            label: "engineering_program.claim_evidence_graph"
        )
        let claims = try EngineeringProgramDecoder.array(
            claimGraph,
            "claims",
            label: "engineering_program.claim_evidence_graph"
        )
        var passedClaimCount = 0
        var staleClaimCount = 0
        var truthStateCounts: [String: Int] = [:]
        for (index, value) in claims.enumerated() {
            let label = "engineering_program.claim_evidence_graph.claims[\(index)]"
            let claim = try EngineeringProgramDecoder.object(value, label: label)
            _ = try EngineeringProgramDecoder.id(claim, "id", label: label)
            if try EngineeringProgramDecoder.id(claim, "status", label: label) == "passed" {
                passedClaimCount += 1
            }
            if try EngineeringProgramDecoder.boolean(claim, "stale", label: label) {
                staleClaimCount += 1
            }
            let truthState = try EngineeringProgramDecoder.id(
                claim,
                "truth_state",
                label: label
            )
            guard truthStates.contains(truthState) else {
                throw EngineeringProgramDecoder.failure(
                    "\(label).truth_state is unsupported"
                )
            }
            truthStateCounts[truthState, default: 0] += 1
            _ = try EngineeringProgramDecoder.strings(
                claim,
                "evidence_binding_ids",
                label: label
            )
            _ = try EngineeringProgramDecoder.strings(
                claim,
                "limitations",
                label: label
            )
        }
        let bindings = try EngineeringProgramDecoder.array(
            claimGraph,
            "evidence_bindings",
            label: "engineering_program.claim_evidence_graph"
        )
        var currentBindingCount = 0
        for (index, value) in bindings.enumerated() {
            let label = "engineering_program.claim_evidence_graph.evidence_bindings[\(index)]"
            let binding = try EngineeringProgramDecoder.object(value, label: label)
            _ = try EngineeringProgramDecoder.id(binding, "id", label: label)
            _ = try EngineeringProgramDecoder.id(binding, "evidence_id", label: label)
            _ = try EngineeringProgramDecoder.id(binding, "claim_id", label: label)
            _ = try EngineeringProgramDecoder.id(binding, "revision_id", label: label)
            let validity = try EngineeringProgramDecoder.id(
                binding,
                "validity",
                label: label
            )
            if ["current", "carried_forward"].contains(validity) {
                currentBindingCount += 1
            }
        }
        return EngineeringGraphSummaryProjection(
            requirementCount: try EngineeringProgramDecoder.strings(
                requirement,
                "requirement_ids",
                label: "engineering_program.requirement_graph"
            ).count,
            requirementNodeCount: try EngineeringProgramDecoder.strings(
                requirement,
                "requirement_node_ids",
                label: "engineering_program.requirement_graph"
            ).count,
            analysisTaskCount: try EngineeringProgramDecoder.strings(
                analysis,
                "task_ids",
                label: "engineering_program.analysis_graph"
            ).count,
            analysisTaskNodeCount: try EngineeringProgramDecoder.strings(
                analysis,
                "task_node_ids",
                label: "engineering_program.analysis_graph"
            ).count,
            analysisClaimCount: try EngineeringProgramDecoder.strings(
                analysis,
                "claim_ids",
                label: "engineering_program.analysis_graph"
            ).count,
            productNodeCount: try EngineeringProgramDecoder.strings(
                product,
                "node_ids",
                label: "engineering_program.product_definition_graph"
            ).count,
            productEdgeCount: try EngineeringProgramDecoder.strings(
                product,
                "edge_ids",
                label: "engineering_program.product_definition_graph"
            ).count,
            interfaceCount: try EngineeringProgramDecoder.strings(
                product,
                "interface_ids",
                label: "engineering_program.product_definition_graph"
            ).count,
            parameterCount: try EngineeringProgramDecoder.strings(
                product,
                "parameter_ids",
                label: "engineering_program.product_definition_graph"
            ).count,
            artifactCount: try EngineeringProgramDecoder.strings(
                product,
                "artifact_ids",
                label: "engineering_program.product_definition_graph"
            ).count,
            configurationCount: try EngineeringProgramDecoder.strings(
                product,
                "configuration_ids",
                label: "engineering_program.product_definition_graph"
            ).count,
            claimCount: claims.count,
            passedClaimCount: passedClaimCount,
            staleClaimCount: staleClaimCount,
            evidenceBindingCount: bindings.count,
            currentEvidenceBindingCount: currentBindingCount,
            truthStateCounts: truthStateCounts
        )
    }

    private static func decodeCompetency(
        _ program: [String: JSONValue]
    ) throws -> EngineeringCompetencyProjection {
        let label = "engineering_program.competency_graph"
        let graph = try EngineeringProgramDecoder.requiredObject(
            program,
            "competency_graph",
            label: "engineering_program"
        )
        let assessments = try EngineeringProgramDecoder.array(
            graph,
            "assessments",
            label: label
        )
        var assessedLevels: [String: UInt64] = [:]
        for (index, value) in assessments.enumerated() {
            let itemLabel = "\(label).assessments[\(index)]"
            let assessment = try EngineeringProgramDecoder.object(value, label: itemLabel)
            _ = try EngineeringProgramDecoder.id(assessment, "id", label: itemLabel)
            let competencyID = try EngineeringProgramDecoder.id(
                assessment,
                "competency_id",
                label: itemLabel
            )
            let level = try EngineeringProgramDecoder.level(
                assessment,
                "level",
                minimum: 0,
                label: itemLabel
            )
            let evidenceCount = try EngineeringProgramDecoder.strings(
                assessment,
                "evidence_ids",
                label: itemLabel
            ).count
            let independentCount = try EngineeringProgramDecoder.strings(
                assessment,
                "independent_evidence_ids",
                label: itemLabel
            ).count
            guard level < 3 || (evidenceCount > 0 && independentCount > 0) else {
                throw EngineeringProgramDecoder.failure(
                    "\(itemLabel) advanced level lacks independent evidence"
                )
            }
            assessedLevels[competencyID] = max(assessedLevels[competencyID] ?? 0, level)
        }
        let values = try EngineeringProgramDecoder.array(
            graph,
            "requirements",
            label: label
        )
        var rows: [EngineeringCompetencyRequirementProjection] = []
        var gapTotal: UInt64 = 0
        var unmet = 0
        for (index, value) in values.enumerated() {
            let itemLabel = "\(label).requirements[\(index)]"
            let requirement = try EngineeringProgramDecoder.object(value, label: itemLabel)
            let competencyID = try EngineeringProgramDecoder.id(
                requirement,
                "competency_id",
                label: itemLabel
            )
            let gap = try EngineeringProgramDecoder.level(
                requirement,
                "gap",
                minimum: 0,
                label: itemLabel
            )
            gapTotal += gap
            if gap > 0 { unmet += 1 }
            let row = EngineeringCompetencyRequirementProjection(
                id: try EngineeringProgramDecoder.id(requirement, "id", label: itemLabel),
                taskID: try EngineeringProgramDecoder.id(
                    requirement,
                    "task_id",
                    label: itemLabel
                ),
                competencyID: competencyID,
                requiredLevel: try EngineeringProgramDecoder.level(
                    requirement,
                    "required_level",
                    minimum: 1,
                    label: itemLabel
                ),
                programDeclaredAssessedLevel: assessedLevels[competencyID],
                gap: gap,
                rationale: try EngineeringProgramDecoder.text(
                    requirement,
                    "rationale",
                    label: itemLabel
                ),
                riskDriverCount: try EngineeringProgramDecoder.strings(
                    requirement,
                    "risk_drivers",
                    label: itemLabel
                ).count,
                matchedSignalCount: try EngineeringProgramDecoder.strings(
                    requirement,
                    "matched_signals",
                    label: itemLabel
                ).count
            )
            if rows.count < rowLimit { rows.append(row) }
        }
        _ = try EngineeringProgramDecoder.strings(
            graph,
            "dependency_link_ids",
            label: label
        )
        return EngineeringCompetencyProjection(
            taxonomyID: try EngineeringProgramDecoder.id(
                graph,
                "taxonomy_id",
                label: label
            ),
            taxonomyVersion: try EngineeringProgramDecoder.id(
                graph,
                "taxonomy_version",
                label: label
            ),
            requirements: rows,
            requirementTotal: values.count,
            assessmentTotal: assessments.count,
            gapTotal: gapTotal,
            unmetRequirementCount: unmet
        )
    }

    private static func decodeCapabilities(
        _ program: [String: JSONValue]
    ) throws -> EngineeringCapabilityRegistryProjection {
        let label = "engineering_program.capability_registry"
        let registry = try EngineeringProgramDecoder.requiredObject(
            program,
            "capability_registry",
            label: "engineering_program"
        )
        let values = try EngineeringProgramDecoder.array(
            registry,
            "records",
            label: label
        )
        var rows: [EngineeringCapabilityProjection] = []
        var availableCount = 0
        var acquisitionCount = 0
        var limitationTotal = 0
        for (index, value) in values.enumerated() {
            let itemLabel = "\(label).records[\(index)]"
            let record = try EngineeringProgramDecoder.object(value, label: itemLabel)
            let availability = try EngineeringProgramDecoder.id(
                record,
                "availability",
                label: itemLabel
            )
            if ["available", "installed"].contains(availability) {
                availableCount += 1
            }
            let acquisitionLabel = "\(itemLabel).acquisition"
            let acquisition = try EngineeringProgramDecoder.requiredObject(
                record,
                "acquisition",
                label: itemLabel
            )
            let mode = try EngineeringProgramDecoder.id(
                acquisition,
                "mode",
                label: acquisitionLabel
            )
            let approvalRequired = try EngineeringProgramDecoder.boolean(
                acquisition,
                "approval_required",
                label: acquisitionLabel
            )
            let requested = approvalRequired
                || ["requested", "pending", "acquire", "install"].contains(mode)
            if requested { acquisitionCount += 1 }
            let limitations = try EngineeringProgramDecoder.strings(
                record,
                "limits",
                label: itemLabel
            )
            limitationTotal += limitations.count
            _ = try EngineeringProgramDecoder.text(
                acquisition,
                "license_or_terms",
                label: acquisitionLabel
            )
            let row = EngineeringCapabilityProjection(
                id: try EngineeringProgramDecoder.id(record, "id", label: itemLabel),
                capabilityKey: try EngineeringProgramDecoder.id(
                    record,
                    "capability_key",
                    label: itemLabel
                ),
                version: try EngineeringProgramDecoder.id(
                    record,
                    "version",
                    label: itemLabel
                ),
                availability: availability,
                acquisitionMode: mode,
                acquisitionSource: try EngineeringProgramDecoder.text(
                    acquisition,
                    "source",
                    label: acquisitionLabel
                ),
                acquiredAt: try EngineeringProgramDecoder.text(
                    acquisition,
                    "acquired_at",
                    label: acquisitionLabel
                ),
                approvalRequired: approvalRequired,
                acquisitionRequested: requested,
                limitations: Array(limitations.prefix(8)),
                limitationTotal: limitations.count
            )
            if rows.count < rowLimit { rows.append(row) }
        }
        return EngineeringCapabilityRegistryProjection(
            registryVersion: try EngineeringProgramDecoder.id(
                registry,
                "registry_version",
                label: label
            ),
            capturedAt: try EngineeringProgramDecoder.text(
                registry,
                "captured_at",
                label: label
            ),
            records: rows,
            recordTotal: values.count,
            availableCount: availableCount,
            acquisitionRequestCount: acquisitionCount,
            limitationTotal: limitationTotal
        )
    }

    private static func decodeNotebook(
        _ program: [String: JSONValue]
    ) throws -> (rows: [EngineeringNotebookActionProjection], total: Int) {
        let label = "engineering_program.notebook"
        let notebook = try EngineeringProgramDecoder.requiredObject(
            program,
            "notebook",
            label: "engineering_program"
        )
        _ = try EngineeringProgramDecoder.id(notebook, "id", label: label)
        let values = try EngineeringProgramDecoder.array(
            notebook,
            "entries",
            label: label
        )
        var rows: [EngineeringNotebookActionProjection] = []
        var previous: UInt64 = 0
        for (index, value) in values.enumerated() {
            let itemLabel = "\(label).entries[\(index)]"
            let entry = try EngineeringProgramDecoder.object(value, label: itemLabel)
            let sequence = try EngineeringProgramDecoder.integer(
                entry,
                "sequence",
                label: itemLabel
            )
            guard sequence > previous else {
                throw EngineeringProgramDecoder.failure(
                    "\(itemLabel).sequence is not strictly increasing"
                )
            }
            previous = sequence
            rows.append(EngineeringNotebookActionProjection(
                id: try EngineeringProgramDecoder.id(entry, "id", label: itemLabel),
                sequence: sequence,
                createdAt: try EngineeringProgramDecoder.text(
                    entry,
                    "created_at",
                    label: itemLabel
                ),
                author: try EngineeringProgramDecoder.text(
                    entry,
                    "author",
                    label: itemLabel
                ),
                entryType: try EngineeringProgramDecoder.id(
                    entry,
                    "entry_type",
                    label: itemLabel
                ),
                text: try EngineeringProgramDecoder.text(
                    entry,
                    "text",
                    label: itemLabel
                ),
                limitationCount: try EngineeringProgramDecoder.strings(
                    entry,
                    "limitations",
                    label: itemLabel
                ).count
            ))
        }
        return (Array(rows.reversed().prefix(rowLimit)), values.count)
    }

    private static func decodeRisks(
        _ program: [String: JSONValue]
    ) throws -> (rows: [EngineeringRiskProjection], total: Int) {
        let values = try EngineeringProgramDecoder.array(
            program,
            "risks",
            label: "engineering_program"
        )
        var rows: [EngineeringRiskProjection] = []
        for (index, value) in values.enumerated() {
            let label = "engineering_program.risks[\(index)]"
            let record = try EngineeringProgramDecoder.object(value, label: label)
            _ = try EngineeringProgramDecoder.text(record, "cause", label: label)
            _ = try EngineeringProgramDecoder.text(record, "consequence", label: label)
            _ = try EngineeringProgramDecoder.strings(
                record,
                "dependency_ids",
                label: label
            )
            let row = EngineeringRiskProjection(
                id: try EngineeringProgramDecoder.id(record, "id", label: label),
                description: try EngineeringProgramDecoder.text(
                    record,
                    "description",
                    label: label
                ),
                likelihood: try EngineeringProgramDecoder.id(
                    record,
                    "likelihood",
                    label: label
                ),
                severity: try EngineeringProgramDecoder.id(
                    record,
                    "severity",
                    label: label
                ),
                owner: try EngineeringProgramDecoder.text(record, "owner", label: label),
                status: try EngineeringProgramDecoder.id(
                    record,
                    "status",
                    label: label
                ),
                mitigationCount: try EngineeringProgramDecoder.strings(
                    record,
                    "mitigation_ids",
                    label: label
                ).count
            )
            if rows.count < rowLimit { rows.append(row) }
        }
        return (rows, values.count)
    }

    private static func decodeConfigurations(
        _ program: [String: JSONValue]
    ) throws -> (rows: [EngineeringConfigurationProjection], total: Int) {
        let values = try EngineeringProgramDecoder.array(
            program,
            "configurations",
            label: "engineering_program"
        )
        var rows: [EngineeringConfigurationProjection] = []
        for (index, value) in values.enumerated() {
            let label = "engineering_program.configurations[\(index)]"
            let record = try EngineeringProgramDecoder.object(value, label: label)
            _ = try EngineeringProgramDecoder.optionalID(
                record,
                "parent_configuration_id",
                label: label
            )
            let row = EngineeringConfigurationProjection(
                id: try EngineeringProgramDecoder.id(record, "id", label: label),
                name: try EngineeringProgramDecoder.text(record, "name", label: label),
                baseline: try EngineeringProgramDecoder.id(
                    record,
                    "baseline",
                    label: label
                ),
                status: try EngineeringProgramDecoder.id(
                    record,
                    "status",
                    label: label
                ),
                fingerprint: try EngineeringProgramDecoder.id(
                    record,
                    "fingerprint",
                    label: label
                ),
                nodeCount: try EngineeringProgramDecoder.strings(
                    record,
                    "node_ids",
                    label: label
                ).count,
                parameterCount: try EngineeringProgramDecoder.strings(
                    record,
                    "parameter_ids",
                    label: label
                ).count
            )
            if rows.count < rowLimit { rows.append(row) }
        }
        return (rows, values.count)
    }

    private static func decodeAuthorities(
        _ program: [String: JSONValue]
    ) throws -> Set<String> {
        let values = try EngineeringProgramDecoder.array(
            program,
            "authority_records",
            label: "engineering_program"
        )
        var result: Set<String> = []
        for (index, value) in values.enumerated() {
            let label = "engineering_program.authority_records[\(index)]"
            let record = try EngineeringProgramDecoder.object(value, label: label)
            let id = try EngineeringProgramDecoder.id(record, "id", label: label)
            guard !result.contains(id) else {
                throw EngineeringProgramDecoder.failure(
                    "engineering_program authority IDs are not unique"
                )
            }
            _ = try EngineeringProgramDecoder.text(record, "actor_id", label: label)
            _ = try EngineeringProgramDecoder.text(record, "actor_name", label: label)
            _ = try EngineeringProgramDecoder.text(record, "signed_at", label: label)
            _ = try EngineeringProgramDecoder.strings(
                record,
                "evidence_ids",
                label: label
            )
            _ = try EngineeringProgramDecoder.strings(
                record,
                "limitations",
                label: label
            )
            _ = try EngineeringProgramDecoder.boolean(
                record,
                "human",
                label: label
            )
            _ = try EngineeringProgramDecoder.id(record, "scope", label: label)
            _ = try EngineeringProgramDecoder.id(record, "decision", label: label)
            result.insert(id)
        }
        return result
    }

    private static func decodeReleases(
        _ program: [String: JSONValue],
        authorities: Set<String>
    ) throws -> (rows: [EngineeringReleaseBoundaryProjection], total: Int) {
        let values = try EngineeringProgramDecoder.array(
            program,
            "release_boundaries",
            label: "engineering_program"
        )
        var rows: [EngineeringReleaseBoundaryProjection] = []
        for (index, value) in values.enumerated() {
            let label = "engineering_program.release_boundaries[\(index)]"
            let record = try EngineeringProgramDecoder.object(value, label: label)
            let authorityIDs = try EngineeringProgramDecoder.strings(
                record,
                "authority_record_ids",
                label: label
            )
            guard authorityIDs.allSatisfy({ authorities.contains($0) }) else {
                throw EngineeringProgramDecoder.failure(
                    "\(label).authority_record_ids contains an unknown authority"
                )
            }
            let row = EngineeringReleaseBoundaryProjection(
                id: try EngineeringProgramDecoder.id(record, "id", label: label),
                kind: try EngineeringProgramDecoder.id(record, "kind", label: label),
                programDeclaredStatus: try EngineeringProgramDecoder.id(
                    record,
                    "status",
                    label: label
                ),
                configurationCount: try EngineeringProgramDecoder.strings(
                    record,
                    "configuration_ids",
                    label: label
                ).count,
                mandatoryRequirementCount: try EngineeringProgramDecoder.strings(
                    record,
                    "mandatory_requirement_ids",
                    label: label
                ).count,
                claimCount: try EngineeringProgramDecoder.strings(
                    record,
                    "claim_ids",
                    label: label
                ).count,
                authorityCount: authorityIDs.count
            )
            _ = try EngineeringProgramDecoder.strings(
                record,
                "limitations",
                label: label
            )
            if rows.count < rowLimit { rows.append(row) }
        }
        return (rows, values.count)
    }

    private static func decodeInvalidations(
        _ program: [String: JSONValue]
    ) throws -> (rows: [EngineeringInvalidationProjection], total: Int) {
        let values = try EngineeringProgramDecoder.array(
            program,
            "invalidations",
            label: "engineering_program"
        )
        var all: [EngineeringInvalidationProjection] = []
        for (index, value) in values.enumerated() {
            let label = "engineering_program.invalidations[\(index)]"
            let record = try EngineeringProgramDecoder.object(value, label: label)
            all.append(EngineeringInvalidationProjection(
                id: try EngineeringProgramDecoder.id(record, "id", label: label),
                reason: try EngineeringProgramDecoder.text(record, "reason", label: label),
                priorRevisionID: try EngineeringProgramDecoder.id(
                    record,
                    "prior_revision_id",
                    label: label
                ),
                newRevisionID: try EngineeringProgramDecoder.id(
                    record,
                    "new_revision_id",
                    label: label
                ),
                createdAt: try EngineeringProgramDecoder.text(
                    record,
                    "created_at",
                    label: label
                ),
                changedCount: try EngineeringProgramDecoder.strings(
                    record,
                    "changed_ids",
                    label: label
                ).count,
                staleDescendantCount: try EngineeringProgramDecoder.strings(
                    record,
                    "stale_descendant_ids",
                    label: label
                ).count,
                carriedEvidenceCount: try EngineeringProgramDecoder.strings(
                    record,
                    "carried_forward_evidence_binding_ids",
                    label: label
                ).count
            ))
        }
        return (Array(all.suffix(rowLimit)), values.count)
    }
}

private enum EngineeringProgramDecoder {
    static let maximumRecords = 1_024
    static let maximumTextCharacters = 2_048
    static let maximumIDCharacters = 160

    static func failure(_ message: String) -> DecodingError {
        DecodingError.dataCorrupted(
            .init(codingPath: [], debugDescription: message)
        )
    }

    static func object(
        _ value: JSONValue?,
        label: String
    ) throws -> [String: JSONValue] {
        guard case let .object(result) = value else {
            throw failure("\(label) must be an object")
        }
        return result
    }

    static func requiredObject(
        _ object: [String: JSONValue],
        _ key: String,
        label: String
    ) throws -> [String: JSONValue] {
        try self.object(object[key], label: "\(label).\(key)")
    }

    static func array(
        _ object: [String: JSONValue],
        _ key: String,
        label: String
    ) throws -> [JSONValue] {
        guard case let .array(values) = object[key],
              values.count <= maximumRecords
        else {
            throw failure("\(label).\(key) must be a bounded array")
        }
        return values
    }

    static func id(
        _ object: [String: JSONValue],
        _ key: String,
        label: String
    ) throws -> String {
        guard case let .string(value) = object[key],
              !value.isEmpty,
              value.count <= maximumIDCharacters
        else {
            throw failure("\(label).\(key) must be a bounded non-empty string")
        }
        return value
    }

    static func optionalID(
        _ object: [String: JSONValue],
        _ key: String,
        label: String
    ) throws -> String? {
        guard let value = object[key] else { return nil }
        if case .null = value { return nil }
        guard case let .string(result) = value,
              !result.isEmpty,
              result.count <= maximumIDCharacters
        else {
            throw failure("\(label).\(key) must be a bounded string or null")
        }
        return result
    }

    static func text(
        _ object: [String: JSONValue],
        _ key: String,
        label: String
    ) throws -> String {
        guard case let .string(value) = object[key],
              value.count <= maximumTextCharacters
        else {
            throw failure("\(label).\(key) must be bounded text")
        }
        return value
    }

    static func strings(
        _ object: [String: JSONValue],
        _ key: String,
        label: String
    ) throws -> [String] {
        let values = try array(object, key, label: label)
        return try values.enumerated().map { index, value in
            guard case let .string(result) = value,
                  result.count <= maximumTextCharacters
            else {
                throw failure("\(label).\(key)[\(index)] must be bounded text")
            }
            return result
        }
    }

    static func integer(
        _ object: [String: JSONValue],
        _ key: String,
        label: String
    ) throws -> UInt64 {
        switch object[key] {
        case let .integer(value) where value >= 0:
            return UInt64(value)
        case let .unsignedInteger(value):
            return value
        default:
            throw failure("\(label).\(key) must be an unsigned integer")
        }
    }

    static func level(
        _ object: [String: JSONValue],
        _ key: String,
        minimum: UInt64,
        label: String
    ) throws -> UInt64 {
        let value = try integer(object, key, label: label)
        guard (minimum ... 4).contains(value) else {
            throw failure("\(label).\(key) is outside its level bound")
        }
        return value
    }

    static func boolean(
        _ object: [String: JSONValue],
        _ key: String,
        label: String
    ) throws -> Bool {
        guard case let .bool(value) = object[key] else {
            throw failure("\(label).\(key) must be a boolean")
        }
        return value
    }
}

/// A validated projection of the public CAD verification report. Version 2
/// preserves the report's requirement-level evidence; version 1 remains
/// decodable but can never claim coverage of the user's full brief.
struct VerificationReportProjection: Equatable, Sendable {
    let contractVersion: String
    let reportStatus: String
    let geometryIntegrity: GeometryIntegrityStatus
    let requirements: [RequirementVerificationRecord]
    let briefCoverage: BriefVerificationCoverage
    let evidenceIDs: [String]
    let validationIDs: [String]

    private static let canonicalViewIDs = Set([
        "iso", "front", "back", "left", "right", "top", "bottom",
    ])
    private static let maximumEntries = 128
    private static let maximumImageBytes: UInt64 = 16 * 1024 * 1024
    private static let version1 = "lattice.cad-verification/1"
    private static let version2 = "lattice.cad-verification/2"
    private static let artifactIntegrityID = "artifact_integrity"

    private struct ParsedChecks {
        let requiredStatuses: [String: VerificationDispositionStatus]
        let requirements: [RequirementVerificationRecord]
        let geometryIntegrity: GeometryIntegrityStatus
    }

    init?(
        _ value: JSONValue,
        evidenceIDs: [String] = [],
        validationIDs: [String] = []
    ) {
        guard let report: [String: JSONValue] = value.objectValue else { return nil }

        guard let contractVersion: String = Self.string(report["contract_version"]),
              contractVersion == Self.version1 || contractVersion == Self.version2,
              let reportStatus: String = Self.string(report["status"]),
              reportStatus == "pass" || reportStatus == "fail"
        else { return nil }

        guard let iteration: UInt64 = Self.unsignedInteger(report["iteration"]),
              let maximum: UInt64 = Self.unsignedInteger(report["max_iterations"]),
              (1 ... 5).contains(iteration),
              (1 ... 5).contains(maximum),
              iteration <= maximum
        else { return nil }

        guard let requiredFeatures: [String] = Self.identifiers(
            report["required_feature_ids"]
        ),
            let requiredChecks: [String] = Self.identifiers(report["required_check_ids"]),
            !requiredFeatures.isEmpty,
            !requiredChecks.isEmpty
        else { return nil }

        let requiredFeatureSet: Set<String> = Set(requiredFeatures)
        let requiredCheckSet: Set<String> = Set(requiredChecks)
        guard Self.validViews(report["rendered_views"]),
              let featureStatuses: [String: String] = Self.featureStatuses(
                  report["feature_inspections"],
                  required: requiredFeatureSet
              ),
              let parsedChecks: ParsedChecks = Self.parseChecks(
                  report["measured_checks"],
                  required: requiredCheckSet,
                  contractVersion: contractVersion
              )
        else { return nil }

        guard let missingOrFailed: [String] = Self.boundedStrings(
            report["missing_or_failed"]
        ),
            Self.validUsage(report["model_usage"]),
            let totalCost: Double = Self.number(report["total_cost_usd"]),
            totalCost.isFinite,
            totalCost >= 0
        else { return nil }

        let featuresPass: Bool = featureStatuses.values.allSatisfy { $0 == "pass" }
        let checksPass: Bool = requiredChecks.allSatisfy { checkID in
            parsedChecks.requiredStatuses[checkID] == .verifiedCorrect
        }
        let computedPass: Bool = featuresPass && checksPass && missingOrFailed.isEmpty
        guard (reportStatus == "pass") == computedPass else { return nil }

        // The v2 producer derives required check IDs from the authored brief.
        // artifact_integrity is its documented structural-only fallback, not a
        // claim that the brief itself was mapped.
        var briefRequirementIDs: Set<String> = []
        for checkID in requiredChecks where checkID != Self.artifactIntegrityID {
            briefRequirementIDs.insert(checkID)
        }
        var mappedBriefIDs: Set<String> = []
        for requirement in parsedChecks.requirements where requirement.claimFromUserBrief {
            mappedBriefIDs.insert(requirement.requirementID)
        }
        let hasCompleteV2Mapping: Bool = contractVersion == Self.version2
            && !briefRequirementIDs.isEmpty
            && briefRequirementIDs.isSubset(of: mappedBriefIDs)
        let coverage: BriefVerificationCoverage
        if hasCompleteV2Mapping {
            coverage = .fullBrief
        } else {
            coverage = .notCheckedAgainstFullBrief
        }

        self.contractVersion = contractVersion
        self.reportStatus = reportStatus
        geometryIntegrity = parsedChecks.geometryIntegrity
        requirements = parsedChecks.requirements
        briefCoverage = coverage
        self.evidenceIDs = evidenceIDs
        self.validationIDs = validationIDs
    }

    var versionRecord: VersionVerificationRecord {
        VersionVerificationRecord(
            contractVersion: contractVersion,
            reportStatus: reportStatus,
            geometryIntegrity: geometryIntegrity,
            requirements: requirements,
            briefCoverage: briefCoverage,
            evidenceIDs: evidenceIDs,
            validationIDs: validationIDs
        )
    }

    private static func string(_ value: JSONValue?) -> String? {
        guard case let .string(result) = value else { return nil }
        return result
    }

    private static func unsignedInteger(_ value: JSONValue?) -> UInt64? {
        switch value {
        case let .integer(result) where result >= 0:
            return UInt64(result)
        case let .unsignedInteger(result):
            return result
        default:
            return nil
        }
    }

    private static func number(_ value: JSONValue?) -> Double? {
        switch value {
        case let .integer(result): return Double(result)
        case let .unsignedInteger(result): return Double(result)
        case let .number(result): return result
        default: return nil
        }
    }

    private static func identifiers(_ value: JSONValue?) -> [String]? {
        guard let values = value?.arrayValue,
              values.count <= maximumEntries
        else { return nil }
        var result: [String] = []
        var unique = Set<String>()
        for value in values {
            guard let identifier = string(value),
                  !identifier.isEmpty,
                  identifier.utf8.count <= 128,
                  unique.insert(identifier).inserted
            else { return nil }
            result.append(identifier)
        }
        return result
    }

    private static func boundedStrings(_ value: JSONValue?) -> [String]? {
        guard let values = value?.arrayValue,
              values.count <= maximumEntries
        else { return nil }
        var result: [String] = []
        for value in values {
            guard let item = string(value), item.utf8.count <= 1_000 else { return nil }
            result.append(item)
        }
        return result
    }

    private static func objects(_ value: JSONValue?) -> [[String: JSONValue]]? {
        guard let values = value?.arrayValue,
              values.count <= maximumEntries
        else { return nil }
        var result: [[String: JSONValue]] = []
        for value in values {
            guard let object = value.objectValue else { return nil }
            result.append(object)
        }
        return result
    }

    private static func validViews(_ value: JSONValue?) -> Bool {
        guard let views = objects(value),
              views.count == canonicalViewIDs.count
        else { return false }
        var seen = Set<String>()
        for view in views {
            guard let viewID = string(view["view_id"]),
                  canonicalViewIDs.contains(viewID),
                  seen.insert(viewID).inserted,
                  let mediaType = string(view["media_type"]),
                  ["image/png", "image/jpeg"].contains(mediaType),
                  let digest = string(view["sha256"]),
                  digest.utf8.count == 64,
                  digest.utf8.allSatisfy({
                      (48 ... 57).contains($0) || (97 ... 102).contains($0)
                  }),
                  let byteCount = unsignedInteger(view["byte_count"]),
                  byteCount > 0,
                  byteCount <= maximumImageBytes
            else { return false }
        }
        return seen == canonicalViewIDs
    }

    private static func featureStatuses(
        _ value: JSONValue?,
        required: Set<String>
    ) -> [String: String]? {
        guard let features = objects(value),
              features.count == required.count
        else { return nil }
        var statuses: [String: String] = [:]
        for feature in features {
            guard let featureID = string(feature["feature_id"]),
                  required.contains(featureID),
                  statuses[featureID] == nil,
                  let status = string(feature["status"]),
                  ["pass", "fail", "not_verifiable"].contains(status),
                  let note = string(feature["note"]),
                  note.utf8.count <= 1_000
            else { return nil }
            if status == "pass"
                && note.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            {
                return nil
            }
            statuses[featureID] = status
        }
        return Set(statuses.keys) == required ? statuses : nil
    }

    private static func parseChecks(
        _ value: JSONValue?,
        required: Set<String>,
        contractVersion: String
    ) -> ParsedChecks? {
        guard let checks: [[String: JSONValue]] = objects(value), !checks.isEmpty else {
            return nil
        }
        let allowedStatuses: Set<String>
        if contractVersion == version1 {
            allowedStatuses = ["pass", "fail", "not_run"]
        } else {
            allowedStatuses = [
                "pass", "fail", "not_run", "verified_correct", "verified_wrong",
                "not_verifiable", "not_attempted",
            ]
        }
        var seen: Set<String> = []
        var requiredStatuses: [String: VerificationDispositionStatus] = [:]
        var requirements: [RequirementVerificationRecord] = []
        var geometryIntegrity: GeometryIntegrityStatus = .notChecked

        for check in checks {
            guard let checkID: String = string(check["check_id"]),
                  !checkID.isEmpty,
                  checkID.utf8.count <= 128,
                  seen.insert(checkID).inserted
            else { return nil }
            guard let toolID: String = string(check["tool_id"]),
                  !toolID.isEmpty,
                  toolID.utf8.count <= 128
            else { return nil }
            guard let rawStatus: String = string(check["status"]),
                  allowedStatuses.contains(rawStatus),
                  let status: VerificationDispositionStatus = disposition(rawStatus)
            else { return nil }
            guard let expected: [String: JSONValue] = check["expected"]?.objectValue,
                  let actual: [String: JSONValue] = check["actual"]?.objectValue,
                  let method: String = string(check["method"]),
                  method.utf8.count <= 1_000,
                  validOptionalLocation(check["failure_location_mm"])
            else { return nil }

            let mayOmitActual: Bool = rawStatus == "not_run" || rawStatus == "not_attempted"
            if !mayOmitActual && actual.isEmpty { return nil }
            if let message = check["message"] {
                guard let text: String = string(message), text.utf8.count <= 1_000 else {
                    return nil
                }
            }

            let isRequired: Bool = required.contains(checkID)
            if isRequired {
                requiredStatuses[checkID] = status
            }
            let fromUserBrief: Bool = isRequired && checkID != artifactIntegrityID

            if contractVersion == version2, let assertions: JSONValue = actual["assertions"] {
                guard let parsed: [RequirementVerificationRecord] = assertionRecords(
                    assertions,
                    requirementID: checkID,
                    method: method,
                    fromUserBrief: fromUserBrief
                ) else { return nil }
                requirements.append(contentsOf: parsed)
            } else {
                let expectedKeys: [String] = Array(expected.keys)
                let actualKeys: [String] = Array(actual.keys)
                let payloadKeys: [String] = expectedKeys + actualKeys
                let record = RequirementVerificationRecord(
                    requirementID: checkID,
                    assertionID: nil,
                    status: status,
                    expected: .object(expected),
                    actual: .object(actual),
                    units: inferredUnits(payloadKeys),
                    tolerance: firstTolerance(expected),
                    method: method,
                    claimFromUserBrief: fromUserBrief
                )
                requirements.append(record)
            }
            if checkID == artifactIntegrityID {
                geometryIntegrity = geometryStatus(status)
            }
        }

        let parsedRequiredIDs: Set<String> = Set(requiredStatuses.keys)
        guard parsedRequiredIDs == required else { return nil }
        return ParsedChecks(
            requiredStatuses: requiredStatuses,
            requirements: requirements,
            geometryIntegrity: geometryIntegrity
        )
    }

    private static func assertionRecords(
        _ value: JSONValue,
        requirementID: String,
        method: String,
        fromUserBrief: Bool
    ) -> [RequirementVerificationRecord]? {
        guard let assertions = value.objectValue,
              !assertions.isEmpty,
              assertions.count <= maximumEntries
        else { return nil }
        var records: [RequirementVerificationRecord] = []
        for assertionID in assertions.keys.sorted() {
            guard !assertionID.isEmpty,
                  assertionID.utf8.count <= 128,
                  let assertion = assertions[assertionID]?.objectValue,
                  let rawStatus = string(assertion["status"]),
                  let status = disposition(rawStatus),
                  !["pass", "fail", "not_run"].contains(rawStatus)
            else { return nil }
            let expected = assertionFields(assertion, kind: .expected)
            let actual = assertionFields(assertion, kind: .actual)
            let tolerance = firstTolerance(assertion)
            records.append(RequirementVerificationRecord(
                requirementID: requirementID,
                assertionID: assertionID,
                status: status,
                expected: expected.isEmpty ? .null : .object(expected),
                actual: actual.isEmpty ? .null : .object(actual),
                units: inferredUnits(Array(assertion.keys)),
                tolerance: tolerance,
                method: method,
                claimFromUserBrief: fromUserBrief
            ))
        }
        return records
    }

    private enum AssertionFieldKind {
        case expected
        case actual
    }

    private static func assertionFields(
        _ assertion: [String: JSONValue],
        kind: AssertionFieldKind
    ) -> [String: JSONValue] {
        var result: [String: JSONValue] = [:]
        for (key, value) in assertion {
            switch kind {
            case .expected:
                if key == "expected" || key.hasPrefix("expected_")
                    || key == "rotation_direction"
                {
                    result[key] = value
                }
            case .actual:
                if key == "measured" || key.hasPrefix("measured_") {
                    result[key] = value
                }
            }
        }
        return result
    }

    private static func firstTolerance(_ object: [String: JSONValue]) -> JSONValue? {
        let key = object.keys.sorted().first {
            $0 == "tolerance" || $0.hasPrefix("tolerance_")
        }
        return key.flatMap { object[$0] }
    }

    private static func inferredUnits(_ keys: [String]) -> String? {
        let units = Set(keys.compactMap { key -> String? in
            if key.hasSuffix("_deg") { return "deg" }
            if key.hasSuffix("_mm") { return "mm" }
            if key.hasSuffix("_mm2") { return "mm2" }
            if key.hasSuffix("_mm3") { return "mm3" }
            return nil
        })
        return units.count == 1 ? units.first : nil
    }

    private static func disposition(_ value: String) -> VerificationDispositionStatus? {
        switch value {
        case "pass", "verified_correct": return .verifiedCorrect
        case "fail", "verified_wrong": return .verifiedWrong
        case "not_verifiable": return .notVerifiable
        case "not_run", "not_attempted": return .notAttempted
        default: return nil
        }
    }

    private static func geometryStatus(
        _ value: VerificationDispositionStatus
    ) -> GeometryIntegrityStatus {
        switch value {
        case .verifiedCorrect: return .verifiedCorrect
        case .verifiedWrong: return .verifiedWrong
        case .notVerifiable: return .notVerifiable
        case .notAttempted: return .notAttempted
        }
    }

    private static func validOptionalLocation(_ value: JSONValue?) -> Bool {
        guard let value else { return true }
        if case .null = value { return true }
        guard let coordinates = value.arrayValue, coordinates.count == 3 else { return false }
        return coordinates.allSatisfy { coordinate in
            guard let value = number(coordinate) else { return false }
            return value.isFinite
        }
    }

    private static func validUsage(_ value: JSONValue?) -> Bool {
        guard let entries = objects(value), !entries.isEmpty else { return false }
        var containsVisionInspection = false
        for entry in entries {
            guard let provider = string(entry["provider"]), !provider.isEmpty,
                  let modelID = string(entry["model_id"]), !modelID.isEmpty,
                  let purpose = string(entry["purpose"]), !purpose.isEmpty,
                  let inputTokens = unsignedInteger(entry["input_tokens"]),
                  inputTokens <= 1_000_000_000,
                  let outputTokens = unsignedInteger(entry["output_tokens"]),
                  outputTokens <= 1_000_000_000,
                  let inputRate = number(entry["input_usd_per_mtok"]),
                  inputRate.isFinite,
                  inputRate >= 0,
                  let outputRate = number(entry["output_usd_per_mtok"]),
                  outputRate.isFinite,
                  outputRate >= 0,
                  let cost = number(entry["usd"]),
                  cost.isFinite,
                  cost >= 0
            else { return false }
            containsVisionInspection = containsVisionInspection || purpose == "vision_inspection"
        }
        return containsVisionInspection
    }
}

struct BridgeCommandEnvelope: Encodable, Sendable {
    static let protocolVersion = 4
    static let supportedProtocolVersions: Set<Int> = [1, 2, 3, 4]

    let version: Int
    let workspaceID: String
    let requestID: String
    let type: String
    let payload: JSONValue

    init(workspaceID: String, requestID: String, type: String, payload: JSONValue,
         version: Int = protocolVersion) {
        self.version = Self.supportedProtocolVersions.contains(version) ? version : Self.protocolVersion
        self.workspaceID = workspaceID
        self.requestID = requestID
        self.type = type
        self.payload = payload
    }

    enum CodingKeys: String, CodingKey {
        case version
        case workspaceID = "workspace_id"
        case requestID = "request_id"
        case type
        case payload
    }
}

struct BackendStatusEvent: Equatable, Sendable {
    let isReady: Bool
    let appOwnsBackend: Bool
    let message: String?
}

struct RunSummaryEvent: Equatable, Identifiable, Sendable {
    let id: String
    let name: String
    let status: String
    let parentID: String?
    let generation: String?
}

struct HistoryProjectionEvent: Equatable, Sendable {
    let status: String
    let branch: String?
    let commitOID: String?
    let objectFormat: String?
    let errorCode: String?
}

struct SubmissionStatusEvent: Equatable, Sendable {
    let submissionID: String?
    let runID: String?
    let status: String
    let passed: Bool?
    let partial: Bool
    let refusal: String?
    let assumptions: [String]
    let tier: String?
    let parentID: String?
    let generation: String?
    let history: HistoryProjectionEvent?
    let message: String?

    init(
        submissionID: String?,
        runID: String?,
        status: String,
        passed: Bool?,
        partial: Bool,
        refusal: String?,
        assumptions: [String],
        tier: String? = nil,
        parentID: String?,
        generation: String?,
        history: HistoryProjectionEvent?,
        message: String?
    ) {
        self.submissionID = submissionID
        self.runID = runID
        self.status = status
        self.passed = passed
        self.partial = partial
        self.refusal = refusal
        self.assumptions = assumptions
        self.tier = tier
        self.parentID = parentID
        self.generation = generation
        self.history = history
        self.message = message
    }
}

struct PartEvent: Equatable, Identifiable, Sendable {
    let id: String
    let name: String
    let kind: String
    let disposition: String
    let quantity: UInt64
    let material: String?
    let vendor: String?
    let manufacturerPartNumber: String?
    let specification: String?
    let CADFiles: [String]
    let metadata: [String: JSONValue]
}

struct EvidenceEvent: Equatable, Identifiable, Sendable {
    let id: String
    let requirement: String
    let severity: String
    let status: String
    let measured: String?
    let expected: String?
    let tolerance: String?
    let source: String?
    let message: String?
    let suggestedFix: String?
}

struct ArtifactEvent: Equatable, Identifiable, Sendable {
    let id: String
    let name: String
    let kind: String
    let generation: String?
    let state: String
    let byteCount: UInt64?
}

struct ResourceProjectionEvent: Equatable, Sendable {
    let resource: String
    let errorMessage: String
}

struct RunDetailsEvent: Equatable, Sendable {
    enum Source: Equatable, Sendable {
        case terminalEvent
        case requestedProjection
    }

    let runID: String
    let status: SubmissionStatusEvent
    let parts: [PartEvent]
    let evidence: [EvidenceEvent]
    let artifacts: [ArtifactEvent]
    let report: String?
    let projectionErrors: [ResourceProjectionEvent]
    let missingSTL: Bool?
    let retryAvailable: Bool?
    let universalProject: UniversalProjectDocument?
    var source: Source = .terminalEvent
}

struct TransferReadyEvent: Equatable, Sendable {
    enum Purpose: String, Sendable {
        case view
        case save
        case package
        case unknown
    }

    let transferID: UInt64
    let runID: String?
    let filename: String
    let purpose: Purpose
    let byteCount: UInt64
}

struct GeneratedCadCapability: Equatable, Sendable {
    let available: Bool
    let configured: Bool
    let containmentAvailable: Bool
    let reasonCode: String?
    let scope: String
    let standardFallback: Bool
    let experimental: Bool
    let optInPrefix: String?
    let extra: [String: JSONValue]

    init?(_ value: JSONValue) {
        guard let object = value.objectValue,
              let available = object["available"]?.boolValue,
              let configured = object["configured"]?.boolValue,
              let containmentAvailable = object["containment_available"]?.boolValue,
              let scope = Self.exactString(object["scope"]),
              !scope.isEmpty,
              scope.count <= 128,
              let standardFallback = object["standard_fallback"]?.boolValue
        else { return nil }
        let reasonCode: String?
        switch object["reason_code"] {
        case nil, .null:
            reasonCode = nil
        case let value?:
            guard let reason = Self.exactString(value),
                  !reason.isEmpty,
                  reason.count <= 128
            else { return nil }
            reasonCode = reason
        }
        let optInPrefix: String?
        switch object["opt_in_prefix"] {
        case nil, .null:
            optInPrefix = nil
        case let value?:
            guard let prefix = Self.exactString(value),
                  !prefix.isEmpty,
                  prefix.utf8.count <= 128
            else { return nil }
            optInPrefix = prefix
        }
        let experimental: Bool
        if let value = object["experimental"] {
            guard let decoded = value.boolValue else { return nil }
            experimental = decoded
        } else {
            experimental = false
        }
        guard !available || (configured && containmentAvailable && reasonCode == nil),
              !standardFallback || (!experimental && optInPrefix == nil)
        else { return nil }

        self.available = available
        self.configured = configured
        self.containmentAvailable = containmentAvailable
        self.reasonCode = reasonCode
        self.scope = scope
        self.standardFallback = standardFallback
        self.experimental = experimental
        self.optInPrefix = optInPrefix
        let known = Set([
            "available",
            "configured",
            "containment_available",
            "reason_code",
            "scope",
            "standard_fallback",
            "experimental",
            "opt_in_prefix",
        ])
        extra = object.filter { !known.contains($0.key) }
    }

    private static func exactString(_ value: JSONValue?) -> String? {
        guard case let .string(result) = value else { return nil }
        return result
    }
}

enum AssistantBridgeEvent: Equatable, Sendable {
    case capabilities(
        protocolVersion: UInt64,
        backendHealthy: Bool,
        available: Bool,
        model: String?,
        reasonCode: String?,
        generatedCad: GeneratedCadCapability?,
        features: [String: Bool]
    )
    case turnAdmitted(submissionID: String, conversationID: String, turnID: String, runID: String?)
    case streamState(turnID: String, state: String, afterSequence: UInt64?, attempt: UInt64, recoveryRequired: Bool, error: String?)
    case cancelUncertain(turnID: String, error: String?)
    case turnStarted(turnID: String, sequence: UInt64)
    case textDelta(turnID: String, sequence: UInt64, text: String)
    case status(turnID: String, sequence: UInt64, text: String)
    case validation(
        turnID: String,
        sequence: UInt64,
        text: String,
        verificationReport: VerificationReportProjection?
    )
    case turnStatus(
        turnID: String,
        sequence: UInt64,
        phase: String,
        completedSteps: UInt64,
        totalSteps: UInt64,
        costUSD: Double?,
        modelUsage: JSONValue?
    )
    case search(turnID: String, sequence: UInt64, state: String, query: String?)
    case clarification(turnID: String, sequence: UInt64, clarificationID: String, prompt: String, options: [String])
    case clarificationSubmitted(turnID: String, sequence: UInt64, clarificationID: String, answer: String)
    case citation(
        turnID: String,
        sequence: UInt64,
        title: String,
        domain: String,
        date: String?,
        claim: String?,
        url: URL?,
        verificationState: ChatCitation.VerificationState,
        hasConflict: Bool
    )
    case artifact(
        turnID: String,
        sequence: UInt64,
        artifactID: String,
        name: String,
        kind: String,
        status: String,
        truth: String,
        byteCount: UInt64?,
        sha256: String?,
        generation: String?,
        transferID: UInt64?
    )
    case finished(turnID: String, sequence: UInt64, finalText: String?)
    case canceled(turnID: String, sequence: UInt64, serverMayContinue: Bool)
    case failed(turnID: String, sequence: UInt64?, message: String, submissionID: String?)
    case attachmentState(attachmentID: String, displayName: String, state: AttachmentTransferState, progress: Double, message: String?)
}

enum EditableScalar: Equatable, Sendable {
    case boolean(Bool)
    case number(value: Double, minimum: Double?, maximum: Double?, unit: String?, allowed: [Double])
    case string(value: String, allowed: [String])
    case unsupported(reason: String)
}

struct EditTargetEvent: Equatable, Identifiable, Sendable {
    let id: String
    let runID: String
    let generation: String
    let entity: String
    let component: String
    let label: String
    let field: String
    let value: EditableScalar
}

struct BridgeDiagnostic: Equatable, Identifiable, Sendable {
    let id = UUID()
    let eventType: String
    let message: String
    let rawPayload: JSONValue?
}

enum BridgeEvent: Equatable, Sendable {
    case backendStatus(BackendStatusEvent)
    case runsLoaded([RunSummaryEvent])
    case submission(SubmissionStatusEvent)
    case runDetails(RunDetailsEvent)
    case transferReady(TransferReadyEvent)
    case editTargets(runID: String, generation: String, targets: [EditTargetEvent])
    case stoppedWatching(runID: String?, serverMayContinue: Bool)
    case staleEditConflict(
        submissionID: String?,
        runID: String,
        reloadEditTargets: Bool,
        message: String
    )
    case operationFailed(
        operation: String,
        submissionID: String?,
        runID: String?,
        retryAvailable: Bool?,
        message: String
    )
    case historyResult(runID: String, result: HistoryRequestPayload)
    case historyFailed(runID: String?, error: HistoryErrorState)
    case historyObservationFailed(
        runID: String?,
        operationID: String?,
        error: HistoryErrorState
    )
    case historyOperationObserved(
        runID: String,
        operationID: String,
        terminal: Bool,
        operation: HistoryDurableOperation
    )
    case assistant(AssistantBridgeEvent)
    case diagnostic(BridgeDiagnostic)
}

struct RoutedBridgeEvent: Equatable, Sendable {
    let workspaceID: String
    let requestID: String
    let event: BridgeEvent
}

struct RawBridgeEventEnvelope: Decodable, Sendable {
    let version: Int
    let workspaceID: String
    let requestID: String
    let type: String
    let payload: JSONValue

    enum CodingKeys: String, CodingKey {
        case version
        case workspaceID = "workspace_id"
        case requestID = "request_id"
        case type
        case payload
    }

    func typed() -> RoutedBridgeEvent {
        guard BridgeCommandEnvelope.supportedProtocolVersions.contains(version) else {
            return RoutedBridgeEvent(
                workspaceID: workspaceID,
                requestID: requestID,
                event: .diagnostic(BridgeDiagnostic(
                    eventType: "protocol_version",
                    message: "The runtime used unsupported protocol version \(version).",
                    rawPayload: payload
                ))
            )
        }
        if let identityFailure = runIdentityFailure() {
            return RoutedBridgeEvent(
                workspaceID: workspaceID,
                requestID: requestID,
                event: .diagnostic(identityFailure)
            )
        }
        let event: BridgeEvent
        switch type {
        case "backend_status":
            event = .backendStatus(decodeBackendStatus())
        case "runs_loaded":
            event = .runsLoaded(decodeRunSummaries())
        case "runs_error":
            event = failure(operation: "refresh runs")
        case "submission_connecting", "submission_accepted", "submission_status",
             "submission_transient_retry", "run_watch_reconnected", "run_watch_status",
             "run_watch_transient_retry":
            event = .submission(decodeSubmissionStatus())
        case "submission_finished", "run_watch_finished", "run_details_loaded":
            event = .runDetails(decodeRunDetails())
        case "submission_error":
            event = failure(operation: "submission")
        case "stale_generation":
            event = .staleEditConflict(
                submissionID: payload["submission_id"]?.stringValue,
                runID: payload["parent_run_id"]?.stringValue ?? "",
                reloadEditTargets: payload["reload_edit_targets"]?.boolValue ?? true,
                message: errorMessage(fallback: "The source version changed. Reload editable values before creating another version.")
            )
        case "run_watch_error":
            event = failure(operation: "watch run")
        case "artifact_ready", "package_ready":
            event = .transferReady(decodeTransfer())
        case "artifact_error":
            event = failure(operation: "download artifact")
        case "package_error":
            event = failure(operation: "download package")
        case "edit_targets_loaded":
            event = .editTargets(
                runID: payload["run_id"]?.stringValue ?? "",
                generation: payload["generation"]?.stringValue ?? "",
                targets: decodeEditTargets()
            )
        case "edit_targets_error":
            event = failure(operation: "load editable values")
        case "history_result":
            let historyRunID = payload["result"]?["identity"]?["run_id"]?.stringValue
                ?? payload["run_id"]?.stringValue
                ?? ""
            switch BridgeHistoryDecoder.result(
                runID: historyRunID,
                resultType: payload["result_type"]?.stringValue ?? "",
                value: payload["result"] ?? .object([:])
            ) {
            case let .success(result):
                event = .historyResult(
                    runID: historyRunID,
                    result: result
                )
            case let .failure(error):
                event = .historyFailed(
                    runID: historyRunID.isEmpty ? nil : historyRunID,
                    error: error
                )
            }
        case "history_error":
            event = .historyFailed(
                runID: payload["run_id"]?.stringValue,
                error: BridgeHistoryDecoder.error(
                    runID: payload["run_id"]?.stringValue,
                    code: payload["code"]?.stringValue,
                    message: payload["message"]?.stringValue,
                    retryable: payload["retryable"]?.boolValue ?? false
                )
            )
        case "history_operation_observed":
            let operationID = payload["operation_id"]?.stringValue
            switch BridgeHistoryDecoder.operation(
                runID: payload["run_id"]?.stringValue ?? "",
                operationID: operationID,
                value: (payload["operation"] ?? .object([:])).objectValue.map {
                    var value = $0
                    value["run_id"] = payload["run_id"] ?? .null
                    value["terminal"] = payload["terminal"] ?? .null
                    return JSONValue.object(value)
                } ?? JSONValue.object([:])
            ) {
            case let .success(observed):
                event = .historyOperationObserved(
                    runID: payload["run_id"]?.stringValue ?? "",
                    operationID: operationID ?? observed.operation.id.rawValue,
                    terminal: observed.terminal,
                    operation: observed.operation
                )
            case let .failure(error):
                event = .historyObservationFailed(
                    runID: payload["run_id"]?.stringValue,
                    operationID: operationID,
                    error: error
                )
            }
        case "watching_stopped":
            event = .stoppedWatching(
                runID: payload["run_id"]?.stringValue,
                serverMayContinue: payload["server_may_continue"]?.boolValue ?? true
            )
        case "assistant_unavailable":
            event = .assistant(.failed(
                turnID: payload["turn_id"]?.stringValue ?? "",
                sequence: nil,
                message: assistantFailureMessage(),
                submissionID: payload["submission_id"]?.stringValue
            ))
        case "assistant_capabilities":
            let capabilities = payload["capabilities"] ?? payload
            let assistant = capabilities["assistant"] ?? .object([:])
            let generatedCad: GeneratedCadCapability?
            if let value = assistant["generated_cad"] {
                if case .null = value {
                    generatedCad = nil
                } else if let decoded = GeneratedCadCapability(value) {
                    generatedCad = decoded
                } else {
                    return RoutedBridgeEvent(
                        workspaceID: workspaceID,
                        requestID: requestID,
                        event: .diagnostic(BridgeDiagnostic(
                            eventType: "assistant_capabilities",
                            message: "The runtime returned a malformed generated CAD capability.",
                            rawPayload: payload
                        ))
                    )
                }
            } else {
                generatedCad = nil
            }
            var features = capabilities["features"]?.objectValue?.reduce(into: [String: Bool]()) { result, entry in
                if let value = entry.value.boolValue { result[entry.key] = value }
            } ?? [:]
            if let value = assistant["clarification_resume"]?.boolValue { features["clarifications"] = value }
            if let value = assistant["cancellation"]?.boolValue { features["cancel"] = value }
            if let value = assistant["replayable_events"]?.boolValue { features["reconnect"] = value }
            if let value = capabilities["research"]?["search"]?.boolValue {
                features["search"] = value
            }
            event = .assistant(.capabilities(
                protocolVersion: capabilities["protocol_version"]?.integerValue
                    ?? payload["assistant_protocol_version"]?.integerValue ?? 0,
                backendHealthy: payload["backend_healthy"]?.boolValue ?? false,
                available: assistant["available"]?.boolValue ?? payload["available"]?.boolValue ?? false,
                model: assistant["model_label"]?.stringValue ?? assistant["display_name"]?.stringValue,
                reasonCode: assistant["reason_code"]?.stringValue,
                generatedCad: generatedCad,
                features: features
            ))
        case "assistant_turn_admitted":
            event = .assistant(.turnAdmitted(
                submissionID: payload["submission_id"]?.stringValue
                    ?? payload["idempotency_key"]?.stringValue ?? "",
                conversationID: payload["conversation_id"]?.stringValue ?? "",
                turnID: payload["turn_id"]?.stringValue ?? "",
                runID: payload["run_id"]?.stringValue
            ))
        case "assistant_stream_state":
            event = .assistant(.streamState(
                turnID: payload["turn_id"]?.stringValue ?? "",
                state: payload["state"]?.stringValue ?? "connecting",
                afterSequence: payload["after_sequence"]?.integerValue,
                attempt: payload["attempt"]?.integerValue ?? 0,
                recoveryRequired: payload["recovery_required"]?.boolValue ?? false,
                error: payload["error"]?.stringValue ?? payload["error"]?["message"]?.stringValue
            ))
        case "assistant_turn_status":
            event = .assistant(.turnStatus(
                turnID: payload["turn_id"]?.stringValue ?? "",
                sequence: payload["sequence"]?.integerValue ?? 0,
                phase: payload["phase"]?.stringValue ?? "unknown",
                completedSteps: payload["completed_steps"]?.integerValue ?? 0,
                totalSteps: payload["total_steps"]?.integerValue ?? 0,
                costUSD: payload["cost_usd"]?.doubleValue,
                modelUsage: payload["model_usage"]
            ))
        case "assistant_cancel_uncertain":
            event = .assistant(.cancelUncertain(
                turnID: payload["turn_id"]?.stringValue ?? "",
                error: payload["error"]?.stringValue ?? payload["error"]?["message"]?.stringValue
            ))
        case "assistant_frame":
            event = decodeAssistantFrame()
        case "assistant_attachment_state":
            event = .assistant(.attachmentState(
                attachmentID: payload["attachment_id"]?.stringValue ?? "",
                displayName: payload["display_name"]?.stringValue ?? "Attachment",
                state: AttachmentTransferState(
                    rawValue: payload["state"]?.stringValue ?? "failed"
                ) ?? .failed,
                progress: Double(payload["progress"]?.stringValue ?? "0") ?? 0,
                message: payload["error"]?["message"]?.stringValue.map(Self.scrubbed)
            ))
        case "assistant_turn_started":
            event = .assistant(.turnStarted(
                turnID: payload["turn_id"]?.stringValue ?? "",
                sequence: payload["sequence"]?.integerValue ?? 0
            ))
        case "assistant_text_delta", "assistant_stream_delta":
            event = .assistant(.textDelta(
                turnID: payload["turn_id"]?.stringValue ?? "",
                sequence: payload["sequence"]?.integerValue ?? 0,
                text: payload["text"]?.stringValue ?? payload["delta"]?.stringValue ?? ""
            ))
        case "assistant_status", "assistant_activity":
            event = .assistant(.status(
                turnID: payload["turn_id"]?.stringValue ?? "",
                sequence: payload["sequence"]?.integerValue ?? 0,
                text: payload["message"]?.stringValue ?? payload["status"]?.stringValue ?? "Working…"
            ))
        case "assistant_clarification":
            let nested = payload["clarifications"]?.arrayValue?.first
            event = .assistant(.clarification(
                turnID: payload["turn_id"]?.stringValue ?? "",
                sequence: payload["sequence"]?.integerValue ?? 0,
                clarificationID: payload["clarification_id"]?.stringValue
                    ?? nested?["clarification_id"]?.stringValue
                    ?? nested?["id"]?.stringValue
                    ?? "",
                prompt: payload["prompt"]?.stringValue
                    ?? nested?["prompt"]?.stringValue
                    ?? nested?["question"]?.stringValue
                    ?? "Please clarify.",
                options: (payload["options"]?.arrayValue ?? nested?["options"]?.arrayValue ?? [])
                    .compactMap { $0.stringValue ?? $0["label"]?.stringValue ?? $0["title"]?.stringValue }
            ))
        case "clarification_submitted", "assistant_clarification_submitted":
            let clarification = payload["clarification"] ?? .object([:])
            event = .assistant(.clarificationSubmitted(
                turnID: payload["turn_id"]?.stringValue ?? "",
                sequence: payload["sequence"]?.integerValue ?? 0,
                clarificationID: payload["clarification_id"]?.stringValue
                    ?? clarification["clarification_id"]?.stringValue
                    ?? clarification["id"]?.stringValue
                    ?? "",
                answer: payload["answer"]?.stringValue
                    ?? payload["response"]?.stringValue
                    ?? clarification["answer"]?.stringValue
                    ?? ""
            ))
        case "assistant_citation":
            event = .assistant(.citation(
                turnID: payload["turn_id"]?.stringValue ?? "",
                sequence: payload["sequence"]?.integerValue ?? 0,
                title: payload["title"]?.stringValue ?? "Source",
                domain: payload["domain"]?.stringValue ?? "",
                date: payload["publication_date"]?.stringValue,
                claim: payload["claim"]?.stringValue,
                url: payload["url"]?.stringValue.flatMap(URL.init(string:)),
                verificationState: Self.citationVerificationState(
                    payload["verification_state"]?.stringValue
                        ?? payload["verification_status"]?.stringValue
                        ?? payload["trust"]?.stringValue
                ),
                hasConflict: payload["has_conflict"]?.boolValue
                    ?? payload["conflict"]?.boolValue
                    ?? false
            ))
        case "assistant_artifact":
            let sequence = payload["sequence"]?.integerValue ?? 0
            let kind = payload["kind"]?.stringValue?.lowercased() ?? "file"
            let artifactID = Self.assistantArtifactIdentifier(
                payload["artifact_id"]?.stringValue
            ) ?? "legacy-artifact-\(sequence)"
            event = .assistant(.artifact(
                turnID: payload["turn_id"]?.stringValue ?? "",
                sequence: sequence,
                artifactID: artifactID,
                name: ["step", "stl"].contains(kind)
                    ? "\(artifactID).\(kind)"
                    : "Generated artifact",
                kind: kind,
                status: payload["status"]?.stringValue ?? "generated",
                truth: payload["result_truth"]?.stringValue ?? "unverified",
                byteCount: payload["byte_count"]?.integerValue,
                sha256: payload["sha256"]?.stringValue,
                generation: payload["generation"]?.stringValue,
                transferID: payload["transfer_id"]?.integerValue
            ))
        case "assistant_finished":
            event = .assistant(.finished(
                turnID: payload["turn_id"]?.stringValue ?? "",
                sequence: payload["sequence"]?.integerValue ?? 0,
                finalText: payload["message"]?.stringValue
            ))
        case "assistant_canceled":
            event = .assistant(.canceled(
                turnID: payload["turn_id"]?.stringValue ?? "",
                sequence: payload["sequence"]?.integerValue ?? 0,
                serverMayContinue: payload["server_may_continue"]?.boolValue ?? true
            ))
        case "command_error", "protocol_error":
            event = failure(operation: type.replacingOccurrences(of: "_", with: " "))
        case "workspace_closed":
            event = .diagnostic(BridgeDiagnostic(
                eventType: type,
                message: payload["server_runs_may_continue"]?.boolValue == true
                    ? "The workspace closed; server work may continue."
                    : "The workspace closed.",
                rawPayload: payload
            ))
        case "shutdown_requested":
            event = .diagnostic(BridgeDiagnostic(
                eventType: type,
                message: Self.scrubbed(payload["message"]?.stringValue ?? "Runtime shutdown was requested."),
                rawPayload: payload
            ))
        default:
            event = .diagnostic(BridgeDiagnostic(
                eventType: type,
                message: "A newer bridge event was preserved for diagnostics.",
                rawPayload: payload
            ))
        }
        return RoutedBridgeEvent(workspaceID: workspaceID, requestID: requestID, event: event)
    }

    private func runIdentityFailure() -> BridgeDiagnostic? {
        let identityValues: [String]
        switch type {
        case "submission_status", "run_watch_status":
            identityValues = [
                payload["run_id"]?.stringValue,
                payload["status"]?["id"]?.stringValue,
            ].compactMap { $0 }
        case "submission_finished", "run_watch_finished", "run_details_loaded":
            let runValue = type == "run_details_loaded"
                ? readyValue(for: "run")
                : payload["run"]
            identityValues = [
                payload["run_id"]?.stringValue,
                payload["status"]?["id"]?.stringValue,
                runValue?["id"]?.stringValue,
            ].compactMap { $0 }
        default:
            return nil
        }
        guard Set(identityValues).count > 1 else { return nil }
        return BridgeDiagnostic(
            eventType: "run_identity_mismatch",
            message: "The runtime returned inconsistent run identities; the event was ignored.",
            rawPayload: nil
        )
    }

    private func decodeAssistantFrame() -> BridgeEvent {
        guard let frame = payload["frame"],
              frame["protocol_version"]?.integerValue == 1,
              let turnID = frame["turn_id"]?.stringValue,
              !turnID.isEmpty,
              let sequence = frame["sequence"]?.integerValue,
              sequence > 0,
              let frameType = frame["type"]?.stringValue
        else {
            return .diagnostic(BridgeDiagnostic(
                eventType: "assistant_frame",
                message: "The assistant returned a malformed protocol-v1 frame.",
                rawPayload: payload
            ))
        }
        let data = frame["data"] ?? .object([:])
        switch frameType {
        case "accepted":
            return .assistant(.turnStarted(turnID: turnID, sequence: sequence))
        case "clarification_required":
            let options = data["options"]?.arrayValue?.compactMap { value in
                value.stringValue ?? value["label"]?.stringValue ?? value["title"]?.stringValue
            } ?? []
            let clarifications = data["clarifications"]?.arrayValue ?? []
            let nested = clarifications.first
            let clarificationID = nested?["clarification_id"]?.stringValue
                ?? nested?["id"]?.stringValue
                ?? data["clarification_id"]?.stringValue
                ?? ""
            let nestedPrompt = nested?["prompt"]?.stringValue
                ?? nested?["question"]?.stringValue
            let nestedOptions = nested?["options"]?.arrayValue
                ?? data["options"]?.arrayValue
                ?? []
            return .assistant(.clarification(
                turnID: turnID,
                sequence: sequence,
                clarificationID: clarificationID,
                prompt: Self.scrubbed(
                    nestedPrompt
                        ?? data["question"]?.stringValue
                        ?? data["prompt"]?.stringValue
                        ?? "Please clarify one detail before I continue."
                ),
                options: (nestedOptions.isEmpty ? options.map { JSONValue.string($0) } : nestedOptions)
                    .compactMap { value in
                        value.stringValue ?? value["label"]?.stringValue ?? value["title"]?.stringValue
                    }
                    .map(Self.scrubbed)
            ))
        case "clarification_submitted":
            let clarification = data["clarification"] ?? .object([:])
            return .assistant(.clarificationSubmitted(
                turnID: turnID,
                sequence: sequence,
                clarificationID: data["clarification_id"]?.stringValue
                    ?? clarification["clarification_id"]?.stringValue
                    ?? clarification["id"]?.stringValue
                    ?? data["id"]?.stringValue
                    ?? "",
                answer: data["answer"]?.stringValue
                    ?? data["response"]?.stringValue
                    ?? clarification["answer"]?.stringValue
                    ?? ""
            ))
        case "planning":
            if let delta = Self.assistantDelta(data) {
                return .assistant(.textDelta(turnID: turnID, sequence: sequence, text: delta))
            }
            return .assistant(.status(
                turnID: turnID,
                sequence: sequence,
                text: Self.assistantStatus(data, fallback: "Planning the engineering approach")
            ))
        case "turn_status":
            return .assistant(.turnStatus(
                turnID: turnID,
                sequence: sequence,
                phase: data["phase"]?.stringValue ?? "unknown",
                completedSteps: data["completed_steps"]?.integerValue ?? 0,
                totalSteps: data["total_steps"]?.integerValue ?? 0,
                costUSD: data["cost_usd"]?.doubleValue,
                modelUsage: data["model_usage"]
            ))
        case "tool_started":
            return .assistant(.status(
                turnID: turnID,
                sequence: sequence,
                text: Self.assistantStatus(data, fallback: "Starting an engineering tool")
            ))
        case "tool_progress":
            if let delta = Self.assistantDelta(data) {
                return .assistant(.textDelta(turnID: turnID, sequence: sequence, text: delta))
            }
            return .assistant(.status(
                turnID: turnID,
                sequence: sequence,
                text: Self.assistantStatus(data, fallback: "Engineering work is in progress")
            ))
        case "tool_finished":
            return .assistant(.status(
                turnID: turnID,
                sequence: sequence,
                text: Self.assistantStatus(data, fallback: "Engineering step completed")
            ))
        case "search_started":
            return .assistant(.search(
                turnID: turnID,
                sequence: sequence,
                state: "searching",
                query: data["query"]?.stringValue.map(Self.scrubbed)
            ))
        case "search_progress":
            return .assistant(.status(
                turnID: turnID,
                sequence: sequence,
                text: Self.assistantStatus(data, fallback: "Governed web search is in progress")
            ))
        case "search_result":
            if let citation = Self.assistantCitation(data) {
                return .assistant(.citation(
                    turnID: turnID,
                    sequence: sequence,
                    title: citation.title,
                    domain: citation.domain,
                    date: citation.date,
                    claim: citation.claim,
                    url: citation.url,
                    verificationState: citation.verificationState,
                    hasConflict: citation.hasConflict
                ))
            }
            return .assistant(.search(
                turnID: turnID,
                sequence: sequence,
                state: "results_ready",
                query: nil
            ))
        case "search_error":
            return .assistant(.search(
                turnID: turnID,
                sequence: sequence,
                state: "error",
                query: Self.assistantStatus(
                    data,
                    fallback: "Web search did not complete; the assistant turn can continue"
                )
            ))
        case "citation":
            let citation = Self.assistantCitation(data)
            return .assistant(.citation(
                turnID: turnID,
                sequence: sequence,
                title: citation?.title ?? "Source",
                domain: citation?.domain ?? "",
                date: citation?.date,
                claim: citation?.claim,
                url: citation?.url,
                verificationState: citation?.verificationState ?? .retrievedUnverified,
                hasConflict: citation?.hasConflict ?? false
            ))
        case "generation_started":
            return .assistant(.status(
                turnID: turnID,
                sequence: sequence,
                text: Self.assistantStatus(data, fallback: "Building native geometry")
            ))
        case "artifact_ready":
            let artifact = data["artifact"] ?? data
            let kind = artifact["kind"]?.stringValue?.lowercased() ?? "file"
            let artifactID = Self.assistantArtifactIdentifier(
                artifact["artifact_id"]?.stringValue
            ) ?? "generated-artifact-\(sequence)"
            let generatedName = ["step", "stl"].contains(kind)
                ? "\(artifactID).\(kind)"
                : "Generated artifact"
            return .assistant(.artifact(
                turnID: turnID,
                sequence: sequence,
                artifactID: artifactID,
                name: generatedName,
                kind: kind,
                status: artifact["status"]?.stringValue ?? "generated",
                truth: artifact["result_truth"]?.stringValue ?? "generated",
                byteCount: artifact["size_bytes"]?.integerValue
                    ?? artifact["byte_count"]?.integerValue,
                sha256: artifact["sha256"]?.stringValue,
                generation: artifact["generation"]?.stringValue,
                transferID: artifact["transfer_id"]?.integerValue
            ))
        case "validation":
            let fallback = data["passed"]?.boolValue == false
                ? "Validation needs attention"
                : "Validation completed"
            let evidenceIDs: [String] = Self.assistantIdentifiers(data["evidence_ids"])
            let validationIDs: [String] = Self.assistantIdentifiers(
                data["validation_ids"]
            )
            let verificationReport: VerificationReportProjection? =
                data["verification_report"].flatMap { report in
                    VerificationReportProjection(
                        report,
                        evidenceIDs: evidenceIDs,
                        validationIDs: validationIDs
                    )
                }
            return .assistant(.validation(
                turnID: turnID,
                sequence: sequence,
                text: Self.assistantStatus(data, fallback: fallback),
                verificationReport: verificationReport
            ))
        case "completed":
            return .assistant(.finished(
                turnID: turnID,
                sequence: sequence,
                finalText: Self.assistantCompletionText(data)
            ))
        case "canceled":
            return .assistant(.canceled(
                turnID: turnID,
                sequence: sequence,
                serverMayContinue: data["server_may_continue"]?.boolValue ?? false
            ))
        case "failed":
            return .assistant(.failed(
                turnID: turnID,
                sequence: sequence,
                message: Self.assistantFailureMessage(data),
                submissionID: nil
            ))
        default:
            return .diagnostic(BridgeDiagnostic(
                eventType: "assistant_frame_\(frameType)",
                message: "A newer assistant frame was preserved for diagnostics.",
                rawPayload: payload
            ))
        }
    }

    private static func assistantDelta(_ data: JSONValue) -> String? {
        let value = data["delta"]?.stringValue ?? data["content"]?.stringValue
        guard let value, !value.isEmpty else { return nil }
        return scrubbed(value)
    }

    private static func assistantArtifactIdentifier(_ value: String?) -> String? {
        func isAlphaNumeric(_ byte: UInt8) -> Bool {
            (48...57).contains(byte) || (65...90).contains(byte) || (97...122).contains(byte)
        }
        guard let value,
              !value.isEmpty,
              value.utf8.count <= 128,
              value.utf8.first.map(isAlphaNumeric) == true,
              value.utf8.allSatisfy({ byte in
                  isAlphaNumeric(byte) || [95, 46, 58, 64, 43, 45].contains(byte)
              })
        else { return nil }
        return value
    }

    private static func assistantIdentifiers(_ value: JSONValue?) -> [String] {
        guard let values = value?.arrayValue, values.count <= 128 else { return [] }
        var result: [String] = []
        var seen: Set<String> = []
        for value in values {
            guard let identifier = assistantArtifactIdentifier(value.stringValue),
                  seen.insert(identifier).inserted
            else { return [] }
            result.append(identifier)
        }
        return result
    }

    private static func assistantFailureMessage(_ data: JSONValue) -> String {
        let error = data["error"]
        let candidates: [String?] = [
            data["message"]?.stringValue,
            error?["message"]?.stringValue,
            error?.stringValue,
            data["reason_code"]?.stringValue,
            data["code"]?.stringValue,
            error?["code"]?.stringValue,
            data["type"]?.stringValue,
            error?["type"]?.stringValue,
        ]
        var seen = Set<String>()
        let details = candidates.compactMap { value -> String? in
            guard let value else { return nil }
            let scrubbedValue = scrubbed(value)
                .trimmingCharacters(in: .whitespacesAndNewlines)
            guard !scrubbedValue.isEmpty,
                  seen.insert(scrubbedValue.lowercased()).inserted
            else { return nil }
            return scrubbedValue
        }
        guard !details.isEmpty else {
            return "The server reported failure without an error detail."
        }
        return details.joined(separator: " · ")
    }

    private static func assistantStatus(_ data: JSONValue, fallback: String) -> String {
        if data["phase"]?.stringValue == "repair_requested",
           let attempt = data["attempt"]?.integerValue,
           let maximum = data["max_attempts"]?.integerValue,
           attempt >= 1,
           maximum >= attempt
        {
            let reason = data["reason"]?.stringValue.map(scrubbed)
                ?? "the previous attempt did not satisfy verification"
            return "Attempt \(attempt) of \(maximum): repairing after \(reason)"
        }
        return scrubbed(
            data["message"]?.stringValue
                ?? data["status"]?.stringValue
                ?? data["phase"]?.stringValue
                ?? fallback
        )
    }

    private static func assistantCompletionText(_ data: JSONValue) -> String? {
        let value = data["message"]?.stringValue
            ?? data["text"]?.stringValue
            ?? data["content"]?.stringValue
        guard let value, !value.isEmpty else { return nil }
        return scrubbed(value)
    }

    private static func assistantCitation(
        _ data: JSONValue
    ) -> (
        title: String,
        domain: String,
        date: String?,
        claim: String?,
        url: URL?,
        verificationState: ChatCitation.VerificationState,
        hasConflict: Bool
    )? {
        let value = data["citation"] ?? data["result"] ?? data
        let rawURL = value["canonical_url"]?.stringValue ?? value["url"]?.stringValue
        let url = rawURL.flatMap(URL.init(string:))
        let title = value["title"]?.stringValue ?? value["source"]?.stringValue ?? "Source"
        let domain = value["domain"]?.stringValue ?? url?.host ?? ""
        guard rawURL != nil || value["title"] != nil || value["citation_id"] != nil else {
            return nil
        }
        // Each lookup is annotated and resolved separately, and the fallbacks are
        // folded over an array rather than chained with `??`. Swift 6.2.4 on CI
        // could not type-check even the extracted six-term `??` chain here; an
        // explicit `[String?]` removes the inference search entirely instead of
        // just shortening it. Order is preserved, so the first non-nil still wins.
        let publicationDateCandidates: [String?] = [
            value["publication_date"]?.stringValue,
            value["published_at"]?.stringValue,
        ]
        let publicationDate: String? = publicationDateCandidates.first(where: { $0 != nil }) ?? nil
        let claim: String? = value["claim"]?.stringValue.map(scrubbed)
        let verificationCandidates: [String?] = [
            value["verification_state"]?.stringValue,
            value["verification_status"]?.stringValue,
            value["trust"]?.stringValue,
            data["verification_state"]?.stringValue,
            data["verification_status"]?.stringValue,
            data["trust"]?.stringValue,
        ]
        let rawVerificationState: String? = verificationCandidates.first(where: { $0 != nil }) ?? nil
        let verificationState = citationVerificationState(rawVerificationState)
        let conflictCandidates: [Bool?] = [
            value["has_conflict"]?.boolValue,
            value["conflict"]?.boolValue,
            data["has_conflict"]?.boolValue,
            data["conflict"]?.boolValue,
        ]
        let hasConflict: Bool = (conflictCandidates.first(where: { $0 != nil }) ?? nil) ?? false
        return (
            scrubbed(title),
            scrubbed(domain),
            publicationDate,
            claim,
            url,
            verificationState,
            hasConflict
        )
    }

    private static func citationVerificationState(
        _ rawValue: String?
    ) -> ChatCitation.VerificationState {
        switch rawValue?.lowercased() {
        case "verified", "trusted", "source_verified", "independently_verified":
            .independentlyVerified
        default:
            .retrievedUnverified
        }
    }

    private func decodeBackendStatus() -> BackendStatusEvent {
        let ownership = payload["ownership"]?.stringValue
        return BackendStatusEvent(
            isReady: payload["healthy"]?.boolValue ?? false,
            appOwnsBackend: ownership == "owned" || (payload["started_by_app"]?.boolValue ?? false),
            message: payload["message"]?.stringValue.map(Self.scrubbed)
        )
    }

    private func decodeRunSummaries() -> [RunSummaryEvent] {
        let items = payload["runs"]?["runs"]?.arrayValue ?? []
        return items.compactMap { item in
            guard let id = item["id"]?.stringValue else { return nil }
            return RunSummaryEvent(
                id: id,
                name: item["example"]?.stringValue ?? "Version",
                status: item["status"]?.stringValue ?? "unknown",
                parentID: item["parent"]?.stringValue,
                generation: item["generation"]?.stringValue
            )
        }
    }

    private func decodeSubmissionStatus() -> SubmissionStatusEvent {
        switch type {
        case "submission_connecting":
            return status(
                from: .object([:]),
                submissionID: payload["submission_id"]?.stringValue,
                runID: nil,
                fallbackStatus: "connecting",
                fallbackMessage: "Connecting to the configured runtime."
            )
        case "submission_accepted":
            return status(
                from: .object([:]),
                submissionID: payload["submission_id"]?.stringValue,
                runID: payload["run_id"]?.stringValue,
                fallbackStatus: "accepted",
                fallbackMessage: nil
            )
        case "submission_transient_retry":
            return status(
                from: .object([:]),
                submissionID: payload["submission_id"]?.stringValue,
                runID: payload["run_id"]?.stringValue,
                fallbackStatus: "recovering",
                fallbackMessage: errorMessage(fallback: "Monitoring is reconnecting.")
            )
        case "run_watch_reconnected":
            return status(
                from: .object([:]),
                submissionID: nil,
                runID: payload["run_id"]?.stringValue,
                fallbackStatus: "generating",
                fallbackMessage: "Monitoring reconnected."
            )
        case "run_watch_transient_retry":
            return status(
                from: .object([:]),
                submissionID: nil,
                runID: payload["run_id"]?.stringValue,
                fallbackStatus: "recovering",
                fallbackMessage: errorMessage(fallback: "Monitoring is reconnecting.")
            )
        default:
            return status(
                from: payload["status"] ?? .object([:]),
                submissionID: payload["submission_id"]?.stringValue,
                runID: payload["run_id"]?.stringValue,
                fallbackStatus: "unknown",
                fallbackMessage: nil
            )
        }
    }

    private func status(
        from value: JSONValue,
        submissionID: String?,
        runID: String?,
        fallbackStatus: String,
        fallbackMessage: String?
    ) -> SubmissionStatusEvent {
        let assumptions = value["assumptions"]?.arrayValue?.map(\.conciseDescription) ?? []
        let history = value["history_status"]?.stringValue.map { historyStatus in
            HistoryProjectionEvent(
                status: historyStatus,
                branch: value["history_branch"]?.stringValue,
                commitOID: value["history_commit"]?.stringValue,
                objectFormat: value["history_object_format"]?.stringValue,
                errorCode: value["history_error_code"]?.stringValue
            )
        }
        return SubmissionStatusEvent(
            submissionID: submissionID,
            runID: runID ?? value["id"]?.stringValue,
            status: value["status"]?.stringValue ?? fallbackStatus,
            passed: value["passed"]?.boolValue,
            partial: value["partial"]?.boolValue ?? false,
            refusal: value["refusal"]?.nonNullDescription,
            assumptions: assumptions,
            tier: value["tier"]?.stringValue,
            parentID: value["parent"]?.stringValue,
            generation: value["generation"]?.stringValue,
            history: history,
            message: fallbackMessage
                ?? value["recovery_reason"]?.stringValue.map(Self.scrubbed)
                ?? value["error"]?.nonNullDescription.map(Self.scrubbed)
        )
    }

    private func decodeRunDetails() -> RunDetailsEvent {
        let runValue = type == "run_details_loaded" ? readyValue(for: "run") : payload["run"]
        // Terminal events contain both the last polled status and a later full
        // run fetch. The run record is the authoritative terminal projection;
        // preferring the older status can otherwise drop newly recorded
        // history identity.
        let statusValue = runValue ?? payload["status"] ?? .object([:])
        let runID = payload["run_id"]?.stringValue ?? runValue?["id"]?.stringValue ?? ""
        let status = status(
            from: statusValue,
            submissionID: payload["submission_id"]?.stringValue,
            runID: runID,
            fallbackStatus: runValue?["status"]?.stringValue ?? "unknown",
            fallbackMessage: nil
        )

        let partsValue = readyValue(for: "parts")
        let parts = (partsValue?["parts"]?.arrayValue ?? [])
            .compactMap(Self.decodePart)
        let checksValue = readyValue(for: "checks")
        let evidenceValues = checksValue?["results"]?.arrayValue ?? []
        var evidence = evidenceValues.compactMap(Self.decodeEvidence)
        let evidenceIDs = Set(evidence.map(\.id))
        evidence.append(contentsOf: (checksValue?["requirements"]?.arrayValue ?? []).compactMap {
            Self.decodeRequirement($0, excluding: evidenceIDs)
        })
        let artifactsValue = readyValue(for: "artifacts")
        let artifactGeneration = artifactsValue?["generation"]?.stringValue
        let artifacts = (artifactsValue?["artifacts"]?.arrayValue ?? []).compactMap {
            Self.decodeArtifact($0, generation: artifactGeneration)
        }
        var projectionErrors = [
            "run", "artifacts", "parts", "checks", "report", "universal", "release_authority", "competency_authority",
        ].compactMap(projectionError)
        let releaseAuthority: VerifiedReleaseAuthorityProjection?
        if let authorityValue = readyValue(for: "release_authority") {
            do {
                releaseAuthority = try VerifiedReleaseAuthorityProjection(authorityValue)
            } catch {
                releaseAuthority = nil
                projectionErrors.append(ResourceProjectionEvent(
                    resource: "release_authority",
                    errorMessage: "The server release-authority projection was malformed and was ignored."
                ))
            }
        } else {
            releaseAuthority = nil
        }
        let competencyAuthority: VerifiedCompetencyAuthorityProjection?
        if let value = readyValue(for: "competency_authority") {
            do { competencyAuthority = try VerifiedCompetencyAuthorityProjection(value) }
            catch { competencyAuthority = nil; projectionErrors.append(ResourceProjectionEvent(resource: "competency_authority", errorMessage: "The server competency-authority projection was malformed and was ignored.")) }
        } else { competencyAuthority = nil }
        return RunDetailsEvent(
            runID: runID,
            status: status,
            parts: parts,
            evidence: evidence,
            artifacts: artifacts,
            report: readyValue(for: "report")?.stringValue,
            projectionErrors: projectionErrors,
            missingSTL: payload["missing_stl"]?.boolValue,
            retryAvailable: payload["retry_available"]?.boolValue,
            universalProject: readyValue(for: "universal").flatMap {
                try? UniversalProjectDocument(
                    root: $0,
                    releaseAuthority: releaseAuthority,
                    competencyAuthority: competencyAuthority
                )
            },
            source: type == "run_details_loaded" ? .requestedProjection : .terminalEvent
        )
    }

    private func readyValue(for key: String) -> JSONValue? {
        guard let resource = payload[key] else { return nil }
        if resource["state"]?.stringValue == "ready" {
            return resource["value"]
        }
        // `run` and `status` are direct values on terminal events.
        if resource["state"] == nil { return resource }
        return nil
    }

    private func projectionError(for key: String) -> ResourceProjectionEvent? {
        guard let resource = payload[key], resource["state"]?.stringValue == "error" else { return nil }
        return ResourceProjectionEvent(
            resource: key,
            errorMessage: Self.scrubbed(
                resource["error"]?["message"]?.stringValue ?? "This resource is unavailable."
            )
        )
    }

    private static func decodePart(_ value: JSONValue) -> PartEvent? {
        guard let id = value["id"]?.stringValue else { return nil }
        let known = Set(["id", "name", "kind", "disposition", "qty", "material", "vendor", "mpn", "spec", "cad"])
        let metadata = value.objectValue?.filter { !known.contains($0.key) } ?? [:]
        return PartEvent(
            id: id,
            name: value["name"]?.stringValue ?? id,
            kind: value["kind"]?.stringValue ?? "Object",
            disposition: value["disposition"]?.stringValue ?? "",
            quantity: value["qty"]?.integerValue ?? 1,
            material: value["material"]?.stringValue,
            vendor: value["vendor"]?.stringValue,
            manufacturerPartNumber: value["mpn"]?.stringValue,
            specification: value["spec"]?.stringValue,
            CADFiles: value["cad"]?.arrayValue?.compactMap(\.stringValue) ?? [],
            metadata: metadata
        )
    }

    private static func decodeEvidence(_ value: JSONValue) -> EvidenceEvent? {
        guard let id = value["id"]?.stringValue else { return nil }
        return EvidenceEvent(
            id: id,
            requirement: value["check"]?.stringValue ?? value["text"]?.stringValue ?? "Requirement",
            severity: value["severity"]?.stringValue ?? "info",
            status: value["status"]?.stringValue ?? "unknown",
            measured: value["measured"]?.nonNullDescription,
            expected: value["expected"]?.nonNullDescription,
            tolerance: value["tolerance"]?.nonNullDescription,
            source: value["producer"]?.stringValue,
            message: value["message"]?.stringValue.map(Self.scrubbed),
            suggestedFix: value["suggested_fix"]?.stringValue.map(Self.scrubbed)
        )
    }

    private static func decodeRequirement(
        _ value: JSONValue,
        excluding existingIDs: Set<String>
    ) -> EvidenceEvent? {
        guard let rawID = value["id"]?.stringValue else { return nil }
        let id = "requirement:\(rawID)"
        guard !existingIDs.contains(rawID), !existingIDs.contains(id) else { return nil }
        return EvidenceEvent(
            id: id,
            requirement: value["text"]?.stringValue ?? "Requirement",
            severity: value["kind"]?.stringValue ?? "requirement",
            status: value["status"]?.stringValue ?? "unknown",
            measured: nil,
            expected: nil,
            tolerance: nil,
            source: value["verified_by"]?.arrayValue?.map(\.conciseDescription).joined(separator: ", "),
            message: value["unverifiable"]?.nonNullDescription.map(Self.scrubbed),
            suggestedFix: nil
        )
    }

    private static func decodeArtifact(_ value: JSONValue, generation: String?) -> ArtifactEvent? {
        guard let name = value["name"]?.stringValue ?? value.stringValue else { return nil }
        return ArtifactEvent(
            id: value["id"]?.stringValue ?? [generation, name].compactMap { $0 }.joined(separator: ":"),
            name: name,
            kind: value["kind"]?.stringValue ?? URL(fileURLWithPath: name).pathExtension.lowercased(),
            generation: value["generation"]?.stringValue ?? generation,
            state: value["state"]?.stringValue ?? "remote",
            byteCount: value["byte_count"]?.integerValue ?? value["size"]?.integerValue
        )
    }

    private func decodeTransfer() -> TransferReadyEvent {
        // The wire protocol deliberately labels package downloads as `save`.
        // Internally they must remain distinct from artifact Save As transfers,
        // whose selection and destination invariants are different.
        let purpose: TransferReadyEvent.Purpose
        if type == "package_ready" {
            purpose = .package
        } else {
            let rawPurpose = payload["purpose"]?.stringValue ?? "unknown"
            purpose = TransferReadyEvent.Purpose(rawValue: rawPurpose) ?? .unknown
        }
        return TransferReadyEvent(
            transferID: payload["transfer_id"]?.integerValue ?? 0,
            runID: payload["run_id"]?.stringValue,
            filename: payload["filename"]?.stringValue ?? payload["name"]?.stringValue ?? "download",
            purpose: purpose,
            byteCount: payload["byte_count"]?.integerValue ?? payload["length"]?.integerValue ?? 0
        )
    }

    private func decodeEditTargets() -> [EditTargetEvent] {
        let runID = payload["run_id"]?.stringValue ?? ""
        let generation = payload["generation"]?.stringValue ?? ""
        return (payload["targets"]?.arrayValue ?? []).compactMap { target in
            guard
                let entity = target["entity"]?.stringValue,
                let field = target["field"]?.stringValue
            else { return nil }
            let localID = target["id"]?.stringValue ?? "\(entity):\(field)"
            let id = "\(runID):\(generation):\(localID)"
            return EditTargetEvent(
                id: id,
                runID: target["run_id"]?.stringValue ?? runID,
                generation: target["generation"]?.stringValue ?? generation,
                entity: entity,
                component: target["component"]?.stringValue ?? entity,
                label: target["label"]?.stringValue ?? field,
                field: field,
                value: Self.decodeEditableScalar(target)
            )
        }
    }

    private static func decodeEditableScalar(_ target: JSONValue) -> EditableScalar {
        let value = target["value"] ?? .null
        let unit = target["units"]?.stringValue
        let minimum = target["bounds"]?["minimum"]?.numberValue
        let maximum = target["bounds"]?["maximum"]?.numberValue
        let allowedValues = target["allowed_values"]?.arrayValue ?? []
        switch value["kind"]?.stringValue {
        case "boolean":
            guard let flag = value["value"]?.boolValue else {
                return .unsupported(reason: "The bridge returned an invalid Boolean value.")
            }
            return .boolean(flag)
        case "number":
            guard let number = value["value"]?.numberValue else {
                return .unsupported(reason: "The bridge returned an invalid number value.")
            }
            let allowed = allowedValues.compactMap { scalar -> Double? in
                guard scalar["kind"]?.stringValue == "number" else { return nil }
                return scalar["value"]?.numberValue
            }
            return .number(value: number, minimum: minimum, maximum: maximum, unit: unit, allowed: allowed)
        case "string":
            guard let string = value["value"]?.stringValue else {
                return .unsupported(reason: "The bridge returned an invalid string value.")
            }
            let allowed = allowedValues.compactMap { scalar -> String? in
                guard scalar["kind"]?.stringValue == "string" else { return nil }
                return scalar["value"]?.stringValue
            }
            return .string(value: string, allowed: allowed)
        case "unsupported":
            return .unsupported(reason: value["reason"]?.stringValue ?? "This value is not an editable scalar.")
        default:
            return .unsupported(reason: "This value is not an editable scalar.")
        }
    }

    private func failure(operation: String) -> BridgeEvent {
        .operationFailed(
            operation: operation,
            submissionID: payload["submission_id"]?.stringValue,
            runID: payload["run_id"]?.stringValue,
            retryAvailable: payload["retry_available"]?.boolValue,
            message: errorMessage(fallback: "The operation failed.")
        )
    }

    private func errorMessage(fallback: String) -> String {
        Self.scrubbed(
            payload["error"]?["message"]?.stringValue
                ?? payload["message"]?.stringValue
                ?? fallback
        )
    }

    private func assistantFailureMessage() -> String {
        let fallback = "Assistant is unavailable. Your draft and attachments are still available."
        let detail = errorMessage(fallback: fallback)
        let category = payload["error"]?["category"]?.stringValue?.lowercased() ?? ""
        let normalized = detail.lowercased()
        if normalized.contains("provider"),
           normalized.contains("configur")
            || normalized.contains("not available")
            || normalized.contains("unavailable")
        {
            return "Web research is unavailable because no provider is configured. Continue without Search or configure a provider, then retry."
        }
        if normalized.contains("http 429") || normalized.contains("rate limit") {
            return "Assistant is rate-limited. Your draft is safe; wait briefly, then retry."
        }
        if category == "timeout" || normalized.contains("timed out") {
            return "Assistant timed out. Your draft is safe; retry when the service is ready."
        }
        if category == "transport" {
            return "Assistant is offline. Local project work remains available; reconnect and retry."
        }
        if normalized.contains("invalid citation url") || normalized.contains("unsafe url") {
            return "A source link was rejected as unsafe. No link was opened; retry without that source."
        }
        return detail
    }

    static func scrubbed(_ raw: String) -> String {
        let secretMarkers = ["ZAI_API_KEY", "API_KEY", "AUTHORIZATION", "BEARER ", "TOKEN="]
        var value = raw.replacingOccurrences(of: "\n", with: " ")
        for marker in secretMarkers where value.uppercased().contains(marker) {
            value = "Sensitive diagnostic details were removed."
        }
        return String(value.prefix(2_000))
    }
}

private extension JSONValue {
    var nonNullDescription: String? {
        if case .null = self { return nil }
        return conciseDescription
    }

    var numberValue: Double? {
        switch self {
        case let .integer(value): Double(value)
        case let .unsignedInteger(value): Double(value)
        case let .number(value): value
        case let .string(value): Double(value)
        default: nil
        }
    }
}

import Foundation

/// Shared client-side ceilings. These mirror the product boundary rather than
/// relying on a view or decoder to truncate an untrusted response later.
enum HistoryLimits {
    static let maximumBranches = 1_024
    static let maximumCommits = 200
    static let maximumParents = 2
    static let maximumEntities = 1_024
    static let maximumEntityChanges = 1_024
    static let maximumFieldChanges = 4_096
    static let maximumPointers = 1_024
    static let maximumConflicts = 1_024
    static let maximumRemotes = 16
    static let maximumRemoteBranchStatuses = 2_048
    static let maximumOperations = 256
    static let maximumRefChanges = 2_048
    static let maximumActiveRequests = 32
    static let maximumJSONBytes = 1 * 1_024 * 1_024
    static let maximumCommitMessageBytes = 4_096
    static let maximumPublicMessageBytes = 240
}

private enum HistoryModelValidation {
    static func isASCIIPathToken(
        _ value: String,
        maximumBytes: Int,
        allowDot: Bool = true
    ) -> Bool {
        let bytes = Array(value.utf8)
        guard
            (1 ... maximumBytes).contains(bytes.count),
            let first = bytes.first,
            isASCIIAlphaNumeric(first)
        else { return false }
        return bytes.allSatisfy { byte in
            isASCIIAlphaNumeric(byte)
                || byte == 45
                || byte == 95
                || (allowDot && byte == 46)
        }
    }

    static func isBranch(_ value: String) -> Bool {
        let components = value.split(separator: "/", omittingEmptySubsequences: false)
        guard (1 ... 4).contains(components.count) else { return false }
        return components.allSatisfy { component in
            let bytes = Array(component.utf8)
            guard
                (1 ... 63).contains(bytes.count),
                let first = bytes.first,
                isASCIILowerOrDigit(first)
            else { return false }
            return bytes.allSatisfy { isASCIILowerOrDigit($0) || $0 == 45 }
        }
    }

    static func isRemote(_ value: String) -> Bool {
        let bytes = Array(value.utf8)
        guard
            (1 ... 32).contains(bytes.count),
            let first = bytes.first,
            isASCIILower(first)
        else { return false }
        return bytes.allSatisfy { isASCIILowerOrDigit($0) || $0 == 45 }
    }

    static func isLowerToken(_ value: String, maximumBytes: Int = 32) -> Bool {
        let bytes = Array(value.utf8)
        guard
            (1 ... maximumBytes).contains(bytes.count),
            let first = bytes.first,
            isASCIILower(first)
        else { return false }
        return bytes.allSatisfy {
            isASCIILowerOrDigit($0) || $0 == 45 || $0 == 95
        }
    }

    static func isBoundedText(
        _ value: String,
        maximumBytes: Int,
        allowEmpty: Bool = false
    ) -> Bool {
        let count = value.utf8.count
        guard count <= maximumBytes, allowEmpty || count > 0 else { return false }
        return !value.unicodeScalars.contains(where: { scalar in
            scalar.value <= 31 || (127 ... 159).contains(scalar.value)
        })
    }

    static func JSONFits(_ value: JSONValue?) -> Bool {
        guard let value else { return true }
        guard let data = try? JSONEncoder().encode(value) else { return false }
        return data.count <= HistoryLimits.maximumJSONBytes
    }

    static func hasUniqueValues<Value: Hashable>(_ values: [Value]) -> Bool {
        Set(values).count == values.count
    }

    private static func isASCIIAlphaNumeric(_ byte: UInt8) -> Bool {
        (48 ... 57).contains(byte)
            || (65 ... 90).contains(byte)
            || (97 ... 122).contains(byte)
    }

    private static func isASCIILower(_ byte: UInt8) -> Bool {
        (97 ... 122).contains(byte)
    }

    private static func isASCIILowerOrDigit(_ byte: UInt8) -> Bool {
        isASCIILower(byte) || (48 ... 57).contains(byte)
    }
}

private func invalidHistoryIdentity(
    _ decoder: Decoder,
    _ description: String
) -> DecodingError {
    .dataCorrupted(.init(codingPath: decoder.codingPath, debugDescription: description))
}

struct HistoryWorkspaceID: Codable, Hashable, Sendable {
    let rawValue: String

    init?(_ rawValue: String) {
        guard HistoryModelValidation.isASCIIPathToken(rawValue, maximumBytes: 128) else {
            return nil
        }
        self.rawValue = rawValue
    }

    init(from decoder: Decoder) throws {
        let rawValue = try decoder.singleValueContainer().decode(String.self)
        guard let value = Self(rawValue) else {
            throw invalidHistoryIdentity(decoder, "Invalid history workspace identity")
        }
        self = value
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(rawValue)
    }
}

struct HistoryRunID: Codable, Hashable, Sendable {
    let rawValue: String

    init?(_ rawValue: String) {
        guard HistoryModelValidation.isASCIIPathToken(rawValue, maximumBytes: 128) else {
            return nil
        }
        self.rawValue = rawValue
    }

    init(from decoder: Decoder) throws {
        let rawValue = try decoder.singleValueContainer().decode(String.self)
        guard let value = Self(rawValue) else {
            throw invalidHistoryIdentity(decoder, "Invalid history run identity")
        }
        self = value
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(rawValue)
    }
}

struct HistoryRequestID: Codable, Hashable, Sendable {
    let rawValue: String

    init?(_ rawValue: String) {
        guard HistoryModelValidation.isASCIIPathToken(rawValue, maximumBytes: 128) else {
            return nil
        }
        self.rawValue = rawValue
    }

    init(from decoder: Decoder) throws {
        let rawValue = try decoder.singleValueContainer().decode(String.self)
        guard let value = Self(rawValue) else {
            throw invalidHistoryIdentity(decoder, "Invalid history request identity")
        }
        self = value
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(rawValue)
    }
}

struct HistoryProjectID: Codable, Hashable, Sendable {
    let rawValue: String

    init?(_ rawValue: String) {
        guard
            rawValue.hasPrefix("prj-"),
            HistoryModelValidation.isASCIIPathToken(rawValue, maximumBytes: 132)
        else { return nil }
        self.rawValue = rawValue
    }

    init(from decoder: Decoder) throws {
        let rawValue = try decoder.singleValueContainer().decode(String.self)
        guard let value = Self(rawValue) else {
            throw invalidHistoryIdentity(decoder, "Invalid history project identity")
        }
        self = value
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(rawValue)
    }
}

struct HistoryBranchName: Codable, Hashable, Sendable {
    let rawValue: String

    init?(_ rawValue: String) {
        guard HistoryModelValidation.isBranch(rawValue) else { return nil }
        self.rawValue = rawValue
    }

    init(from decoder: Decoder) throws {
        let rawValue = try decoder.singleValueContainer().decode(String.self)
        guard let value = Self(rawValue) else {
            throw invalidHistoryIdentity(decoder, "Invalid history branch identity")
        }
        self = value
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(rawValue)
    }
}

struct HistoryRemoteName: Codable, Hashable, Sendable {
    let rawValue: String

    init?(_ rawValue: String) {
        guard HistoryModelValidation.isRemote(rawValue) else { return nil }
        self.rawValue = rawValue
    }

    init(from decoder: Decoder) throws {
        let rawValue = try decoder.singleValueContainer().decode(String.self)
        guard let value = Self(rawValue) else {
            throw invalidHistoryIdentity(decoder, "Invalid history remote identity")
        }
        self = value
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(rawValue)
    }
}

enum HistoryObjectFormat: String, Codable, CaseIterable, Sendable {
    case sha1
    case sha256

    var OIDLength: Int {
        switch self {
        case .sha1: 40
        case .sha256: 64
        }
    }
}

struct HistoryOID: Codable, Hashable, Sendable {
    let rawValue: String

    init?(_ rawValue: String, objectFormat: HistoryObjectFormat? = nil) {
        let expectedLengths = objectFormat.map { Set([$0.OIDLength]) } ?? Set([40, 64])
        guard
            expectedLengths.contains(rawValue.utf8.count),
            rawValue.utf8.allSatisfy({
                (48 ... 57).contains($0) || (97 ... 102).contains($0)
            })
        else { return nil }
        self.rawValue = rawValue
    }

    var objectFormat: HistoryObjectFormat {
        rawValue.utf8.count == HistoryObjectFormat.sha1.OIDLength ? .sha1 : .sha256
    }

    init(from decoder: Decoder) throws {
        let rawValue = try decoder.singleValueContainer().decode(String.self)
        guard let value = Self(rawValue) else {
            throw invalidHistoryIdentity(decoder, "Invalid history object identity")
        }
        self = value
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(rawValue)
    }
}

struct HistorySHA256: Codable, Hashable, Sendable {
    let rawValue: String

    init?(_ rawValue: String) {
        guard
            rawValue.utf8.count == 64,
            rawValue.utf8.allSatisfy({
                (48 ... 57).contains($0) || (97 ... 102).contains($0)
            })
        else { return nil }
        self.rawValue = rawValue
    }

    init(from decoder: Decoder) throws {
        let rawValue = try decoder.singleValueContainer().decode(String.self)
        guard let value = Self(rawValue) else {
            throw invalidHistoryIdentity(decoder, "Invalid SHA-256 identity")
        }
        self = value
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(rawValue)
    }
}

/// Canonical state-store digest. Unlike authored-state digests, the API keeps
/// the algorithm prefix as part of this identity.
struct HistoryStateHash: Codable, Hashable, Sendable {
    let rawValue: String

    init?(_ rawValue: String) {
        let prefix = "sha256:"
        guard rawValue.hasPrefix(prefix) else { return nil }
        let digest = rawValue.dropFirst(prefix.count)
        guard
            digest.utf8.count == 64,
            digest.utf8.allSatisfy({
                (48 ... 57).contains($0) || (97 ... 102).contains($0)
            })
        else { return nil }
        self.rawValue = rawValue
    }

    init(from decoder: Decoder) throws {
        let rawValue = try decoder.singleValueContainer().decode(String.self)
        guard let value = Self(rawValue) else {
            throw invalidHistoryIdentity(decoder, "Invalid canonical history state hash")
        }
        self = value
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(rawValue)
    }
}

struct HistoryOperationID: Codable, Hashable, Sendable {
    let rawValue: String

    init?(_ rawValue: String) {
        guard
            let UUID = UUID(uuidString: rawValue),
            UUID.uuidString.lowercased() == rawValue
        else { return nil }
        self.rawValue = rawValue
    }

    init(from decoder: Decoder) throws {
        let rawValue = try decoder.singleValueContainer().decode(String.self)
        guard let value = Self(rawValue) else {
            throw invalidHistoryIdentity(decoder, "Invalid history operation identity")
        }
        self = value
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(rawValue)
    }
}

struct HistoryEntityID: Codable, Hashable, Sendable {
    let rawValue: String

    init?(_ rawValue: String) {
        guard HistoryModelValidation.isASCIIPathToken(rawValue, maximumBytes: 200) else {
            return nil
        }
        self.rawValue = rawValue
    }

    init(from decoder: Decoder) throws {
        let rawValue = try decoder.singleValueContainer().decode(String.self)
        guard let value = Self(rawValue) else {
            throw invalidHistoryIdentity(decoder, "Invalid history entity identity")
        }
        self = value
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(rawValue)
    }
}

struct HistoryRepositoryIdentity: Equatable, Sendable {
    let runID: HistoryRunID
    let projectID: HistoryProjectID
    let objectFormat: HistoryObjectFormat
}

struct HistoryBranch: Equatable, Sendable {
    let name: HistoryBranchName
    let tip: HistoryOID

    init?(name: HistoryBranchName, tip: HistoryOID, objectFormat: HistoryObjectFormat) {
        guard tip.objectFormat == objectFormat else { return nil }
        self.name = name
        self.tip = tip
    }
}

struct HistoryBranchList: Equatable, Sendable {
    let identity: HistoryRepositoryIdentity
    let branches: [HistoryBranch]

    init?(identity: HistoryRepositoryIdentity, branches: [HistoryBranch]) {
        guard
            branches.count <= HistoryLimits.maximumBranches,
            branches.allSatisfy({ $0.tip.objectFormat == identity.objectFormat }),
            HistoryModelValidation.hasUniqueValues(branches.map(\.name))
        else { return nil }
        self.identity = identity
        self.branches = branches
    }
}

struct HistoryOverview: Equatable, Sendable {
    let identity: HistoryRepositoryIdentity
    let generation: String
    let activeBranch: HistoryBranchName
    let activeCommit: HistoryOID
    let authoredStateSHA256: HistorySHA256
    let SHA256Enabled: Bool
    let branches: [HistoryBranch]

    init?(
        identity: HistoryRepositoryIdentity,
        generation: String,
        activeBranch: HistoryBranchName,
        activeCommit: HistoryOID,
        authoredStateSHA256: HistorySHA256,
        SHA256Enabled: Bool,
        branches: [HistoryBranch]
    ) {
        guard
            HistoryModelValidation.isASCIIPathToken(generation, maximumBytes: 132),
            branches.count <= HistoryLimits.maximumBranches,
            HistoryModelValidation.hasUniqueValues(branches.map(\.name)),
            branches.allSatisfy({ $0.tip.objectFormat == identity.objectFormat }),
            activeCommit.objectFormat == identity.objectFormat,
            branches.contains(where: {
                $0.name == activeBranch && $0.tip == activeCommit
            })
        else { return nil }
        self.identity = identity
        self.generation = generation
        self.activeBranch = activeBranch
        self.activeCommit = activeCommit
        self.authoredStateSHA256 = authoredStateSHA256
        self.SHA256Enabled = SHA256Enabled
        self.branches = branches
    }
}

struct HistoryActor: Equatable, Sendable {
    let kind: String
    let name: String

    init?(kind: String, name: String) {
        guard
            HistoryModelValidation.isLowerToken(kind),
            HistoryModelValidation.isBoundedText(name, maximumBytes: 128)
        else { return nil }
        self.kind = kind
        self.name = name
    }
}

struct HistoryCommitSummary: Equatable, Sendable {
    let OID: HistoryOID
    let parents: [HistoryOID]
    let branch: HistoryBranchName?
    let message: String
    let committedAt: Date
    let sourceRunID: HistoryRunID?
    let sourceGeneration: String?
    let sourceStateHash: HistoryStateHash?
    let authoredStateSHA256: HistorySHA256
    let operation: String
    let actor: HistoryActor

    init?(
        OID: HistoryOID,
        parents: [HistoryOID],
        branch: HistoryBranchName?,
        message: String,
        committedAt: Date,
        sourceRunID: HistoryRunID?,
        sourceGeneration: String?,
        sourceStateHash: HistoryStateHash?,
        authoredStateSHA256: HistorySHA256,
        operation: String,
        actor: HistoryActor
    ) {
        guard
            parents.count <= HistoryLimits.maximumParents,
            parents.allSatisfy({ $0.objectFormat == OID.objectFormat }),
            HistoryModelValidation.hasUniqueValues(parents),
            HistoryModelValidation.isBoundedText(
                message,
                maximumBytes: HistoryLimits.maximumCommitMessageBytes
            ),
            sourceGeneration.map({
                HistoryModelValidation.isASCIIPathToken($0, maximumBytes: 132)
            }) ?? true,
            HistoryModelValidation.isLowerToken(operation)
        else { return nil }
        self.OID = OID
        self.parents = parents
        self.branch = branch
        self.message = message
        self.committedAt = committedAt
        self.sourceRunID = sourceRunID
        self.sourceGeneration = sourceGeneration
        self.sourceStateHash = sourceStateHash
        self.authoredStateSHA256 = authoredStateSHA256
        self.operation = operation
        self.actor = actor
    }
}

struct HistoryCommitLog: Equatable, Sendable {
    let identity: HistoryRepositoryIdentity
    let branch: HistoryBranchName
    let commits: [HistoryCommitSummary]

    init?(
        identity: HistoryRepositoryIdentity,
        branch: HistoryBranchName,
        commits: [HistoryCommitSummary]
    ) {
        guard
            commits.count <= HistoryLimits.maximumCommits,
            commits.allSatisfy({ $0.OID.objectFormat == identity.objectFormat }),
            HistoryModelValidation.hasUniqueValues(commits.map(\.OID))
        else { return nil }
        self.identity = identity
        self.branch = branch
        self.commits = commits
    }
}

struct HistoryEntitySnapshot: Equatable, Sendable {
    let id: HistoryEntityID
    let kind: String
    let value: JSONValue

    init?(id: HistoryEntityID, kind: String, value: JSONValue) {
        guard
            HistoryModelValidation.isLowerToken(kind, maximumBytes: 64),
            HistoryModelValidation.JSONFits(value)
        else { return nil }
        self.id = id
        self.kind = kind
        self.value = value
    }
}

enum HistoryLocalBackingState: String, Codable, CaseIterable, Sendable {
    case retainedUnverified = "retained_unverified"
    case unavailable
}

struct HistoryByteAvailability: Equatable, Sendable {
    let bytesInHistory: Bool
    let localBackingState: HistoryLocalBackingState
}

struct HistoryArtifactPointer: Equatable, Sendable {
    let id: HistoryEntityID
    let kind: String
    let SHA256: HistorySHA256
    let byteCount: UInt64?
    let availability: HistoryByteAvailability

    init?(
        id: HistoryEntityID,
        kind: String,
        SHA256: HistorySHA256,
        byteCount: UInt64?,
        availability: HistoryByteAvailability
    ) {
        guard HistoryModelValidation.isLowerToken(kind, maximumBytes: 64) else {
            return nil
        }
        self.id = id
        self.kind = kind
        self.SHA256 = SHA256
        self.byteCount = byteCount
        self.availability = availability
    }
}

struct HistoryCommitDetails: Equatable, Sendable {
    let identity: HistoryRepositoryIdentity
    let commit: HistoryOID
    let parents: [HistoryOID]
    let operation: String
    let createdAt: Date
    let actor: HistoryActor
    let sourceRunID: HistoryRunID?
    let sourceGeneration: String?
    let sourceStateHash: HistoryStateHash?
    let authoredStateSHA256: HistorySHA256
    let authoredEntities: [HistoryEntitySnapshot]
    let derivedEntities: [HistoryEntitySnapshot]
    let artifactPointers: [HistoryArtifactPointer]
    let inputPointers: [HistoryArtifactPointer]
    let unsealedArtifactIDs: [HistoryEntityID]
    let invalidatedEntities: [String]
    let byteAvailability: HistoryByteAvailability

    init?(
        identity: HistoryRepositoryIdentity,
        commit: HistoryOID,
        parents: [HistoryOID],
        operation: String,
        createdAt: Date,
        actor: HistoryActor,
        sourceRunID: HistoryRunID?,
        sourceGeneration: String?,
        sourceStateHash: HistoryStateHash?,
        authoredStateSHA256: HistorySHA256,
        authoredEntities: [HistoryEntitySnapshot],
        derivedEntities: [HistoryEntitySnapshot],
        artifactPointers: [HistoryArtifactPointer],
        inputPointers: [HistoryArtifactPointer],
        unsealedArtifactIDs: [HistoryEntityID],
        invalidatedEntities: [String],
        byteAvailability: HistoryByteAvailability
    ) {
        let entityIDs = (authoredEntities + derivedEntities).map(\.id)
        guard
            commit.objectFormat == identity.objectFormat,
            parents.count <= HistoryLimits.maximumParents,
            parents.allSatisfy({ $0.objectFormat == identity.objectFormat }),
            authoredEntities.count + derivedEntities.count <= HistoryLimits.maximumEntities,
            HistoryModelValidation.hasUniqueValues(entityIDs),
            artifactPointers.count <= HistoryLimits.maximumPointers,
            inputPointers.count <= HistoryLimits.maximumPointers,
            unsealedArtifactIDs.count <= HistoryLimits.maximumPointers,
            invalidatedEntities.count <= HistoryLimits.maximumFieldChanges,
            invalidatedEntities.allSatisfy({
                HistoryModelValidation.isBoundedText($0, maximumBytes: 256)
            }),
            sourceGeneration.map({
                HistoryModelValidation.isASCIIPathToken($0, maximumBytes: 132)
            }) ?? true,
            HistoryModelValidation.isLowerToken(operation)
        else { return nil }
        self.identity = identity
        self.commit = commit
        self.parents = parents
        self.operation = operation
        self.createdAt = createdAt
        self.actor = actor
        self.sourceRunID = sourceRunID
        self.sourceGeneration = sourceGeneration
        self.sourceStateHash = sourceStateHash
        self.authoredStateSHA256 = authoredStateSHA256
        self.authoredEntities = authoredEntities
        self.derivedEntities = derivedEntities
        self.artifactPointers = artifactPointers
        self.inputPointers = inputPointers
        self.unsealedArtifactIDs = unsealedArtifactIDs
        self.invalidatedEntities = invalidatedEntities
        self.byteAvailability = byteAvailability
    }
}

enum HistorySelector: Codable, Hashable, Sendable {
    case branch(HistoryBranchName)
    case commit(HistoryOID)

    private enum CodingKeys: String, CodingKey, CaseIterable {
        case kind
        case value
    }

    private enum Kind: String, Codable {
        case branch
        case commit
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        guard Set(container.allKeys) == Set(CodingKeys.allCases) else {
            throw invalidHistoryIdentity(decoder, "History selector has an invalid shape")
        }
        switch try container.decode(Kind.self, forKey: .kind) {
        case .branch:
            self = .branch(try container.decode(HistoryBranchName.self, forKey: .value))
        case .commit:
            self = .commit(try container.decode(HistoryOID.self, forKey: .value))
        }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        switch self {
        case let .branch(branch):
            try container.encode(Kind.branch, forKey: .kind)
            try container.encode(branch, forKey: .value)
        case let .commit(commit):
            try container.encode(Kind.commit, forKey: .kind)
            try container.encode(commit, forKey: .value)
        }
    }
}

struct HistoryFieldDelta: Equatable, Sendable {
    let path: String
    let oldValue: JSONValue?
    let newValue: JSONValue?

    init?(path: String, oldValue: JSONValue?, newValue: JSONValue?) {
        guard
            HistoryModelValidation.isBoundedText(path, maximumBytes: 1_024),
            HistoryModelValidation.JSONFits(oldValue),
            HistoryModelValidation.JSONFits(newValue)
        else { return nil }
        self.path = path
        self.oldValue = oldValue
        self.newValue = newValue
    }
}

struct HistoryChangedEntity: Equatable, Sendable {
    let id: HistoryEntityID
    let fields: [HistoryFieldDelta]

    init?(id: HistoryEntityID, fields: [HistoryFieldDelta]) {
        guard (1 ... HistoryLimits.maximumFieldChanges).contains(fields.count) else {
            return nil
        }
        self.id = id
        self.fields = fields
    }
}

struct HistoryEntityDiff: Equatable, Sendable {
    let added: [HistoryEntityID]
    let removed: [HistoryEntityID]
    let changed: [HistoryChangedEntity]

    init?(
        added: [HistoryEntityID],
        removed: [HistoryEntityID],
        changed: [HistoryChangedEntity]
    ) {
        guard
            added.count <= HistoryLimits.maximumEntityChanges,
            removed.count <= HistoryLimits.maximumEntityChanges,
            changed.count <= HistoryLimits.maximumEntityChanges,
            HistoryModelValidation.hasUniqueValues(added),
            HistoryModelValidation.hasUniqueValues(removed),
            HistoryModelValidation.hasUniqueValues(changed.map(\.id))
        else { return nil }
        self.added = added
        self.removed = removed
        self.changed = changed
    }

    static let empty = HistoryEntityDiff(added: [], removed: [], changed: [])!
}

struct HistoryValueDelta: Equatable, Sendable {
    let id: HistoryEntityID
    let before: JSONValue?
    let after: JSONValue?

    init?(id: HistoryEntityID, before: JSONValue?, after: JSONValue?) {
        guard
            HistoryModelValidation.JSONFits(before),
            HistoryModelValidation.JSONFits(after),
            before != nil || after != nil
        else { return nil }
        self.id = id
        self.before = before
        self.after = after
    }
}

struct HistoryComparison: Equatable, Sendable {
    let identity: HistoryRepositoryIdentity
    let baseSelector: HistorySelector
    let headSelector: HistorySelector
    let baseOID: HistoryOID
    let headOID: HistoryOID
    let mergeBases: [HistoryOID]
    let authoredStateChanged: Bool
    let authored: HistoryEntityDiff
    let derived: HistoryEntityDiff
    let artifactChanges: [HistoryValueDelta]
    let measurementChanges: [HistoryValueDelta]

    init?(
        identity: HistoryRepositoryIdentity,
        baseSelector: HistorySelector,
        headSelector: HistorySelector,
        baseOID: HistoryOID,
        headOID: HistoryOID,
        mergeBases: [HistoryOID],
        authoredStateChanged: Bool,
        authored: HistoryEntityDiff,
        derived: HistoryEntityDiff,
        artifactChanges: [HistoryValueDelta],
        measurementChanges: [HistoryValueDelta]
    ) {
        guard
            baseOID.objectFormat == identity.objectFormat,
            headOID.objectFormat == identity.objectFormat,
            mergeBases.count <= HistoryLimits.maximumCommits,
            mergeBases.allSatisfy({ $0.objectFormat == identity.objectFormat }),
            artifactChanges.count <= HistoryLimits.maximumEntityChanges,
            measurementChanges.count <= HistoryLimits.maximumEntityChanges
        else { return nil }
        self.identity = identity
        self.baseSelector = baseSelector
        self.headSelector = headSelector
        self.baseOID = baseOID
        self.headOID = headOID
        self.mergeBases = mergeBases
        self.authoredStateChanged = authoredStateChanged
        self.authored = authored
        self.derived = derived
        self.artifactChanges = artifactChanges
        self.measurementChanges = measurementChanges
    }
}

struct HistoryMergeConflict: Equatable, Sendable {
    let entityID: HistoryEntityID
    let path: String
    let reason: String
    let base: JSONValue?
    let ours: JSONValue?
    let theirs: JSONValue?

    init?(
        entityID: HistoryEntityID,
        path: String,
        reason: String,
        base: JSONValue?,
        ours: JSONValue?,
        theirs: JSONValue?
    ) {
        guard
            HistoryModelValidation.isBoundedText(path, maximumBytes: 1_024),
            HistoryModelValidation.isBoundedText(
                reason,
                maximumBytes: HistoryLimits.maximumPublicMessageBytes
            ),
            HistoryModelValidation.JSONFits(base),
            HistoryModelValidation.JSONFits(ours),
            HistoryModelValidation.JSONFits(theirs)
        else { return nil }
        self.entityID = entityID
        self.path = path
        self.reason = reason
        self.base = base
        self.ours = ours
        self.theirs = theirs
    }
}

struct HistoryMergePreview: Equatable, Sendable {
    let identity: HistoryRepositoryIdentity
    let oursSelector: HistorySelector
    let theirsSelector: HistorySelector
    let baseCommit: HistoryOID
    let oursCommit: HistoryOID
    let theirsCommit: HistoryOID
    let clean: Bool
    let conflicts: [HistoryMergeConflict]
    let mergedEntityIDs: [HistoryEntityID]
    let authoredStateSHA256: HistorySHA256?
    let invalidatedEntities: [String]
    let requiresRegeneration: Bool

    init?(
        identity: HistoryRepositoryIdentity,
        oursSelector: HistorySelector,
        theirsSelector: HistorySelector,
        baseCommit: HistoryOID,
        oursCommit: HistoryOID,
        theirsCommit: HistoryOID,
        clean: Bool,
        conflicts: [HistoryMergeConflict],
        mergedEntityIDs: [HistoryEntityID],
        authoredStateSHA256: HistorySHA256?,
        invalidatedEntities: [String],
        requiresRegeneration: Bool
    ) {
        guard
            [baseCommit, oursCommit, theirsCommit].allSatisfy({
                $0.objectFormat == identity.objectFormat
            }),
            conflicts.count <= HistoryLimits.maximumConflicts,
            clean == conflicts.isEmpty,
            mergedEntityIDs.count <= HistoryLimits.maximumEntities,
            HistoryModelValidation.hasUniqueValues(mergedEntityIDs),
            invalidatedEntities.count <= HistoryLimits.maximumFieldChanges,
            invalidatedEntities.allSatisfy({
                HistoryModelValidation.isBoundedText($0, maximumBytes: 256)
            })
        else { return nil }
        self.identity = identity
        self.oursSelector = oursSelector
        self.theirsSelector = theirsSelector
        self.baseCommit = baseCommit
        self.oursCommit = oursCommit
        self.theirsCommit = theirsCommit
        self.clean = clean
        self.conflicts = conflicts
        self.mergedEntityIDs = mergedEntityIDs
        self.authoredStateSHA256 = authoredStateSHA256
        self.invalidatedEntities = invalidatedEntities
        self.requiresRegeneration = requiresRegeneration
    }
}

enum HistoryErrorCode: String, Codable, CaseIterable, Sendable {
    case invalidIdentity = "invalid_identity"
    case malformedResponse = "malformed_response"
    case requestUnavailable = "request_unavailable"
    case notFound = "not_found"
    case branchExists = "branch_exists"
    case historyBranchMoved = "history_branch_moved"
    case parentHistoryUnavailable = "parent_history_unavailable"
    case restoreSourceMismatch = "restore_source_mismatch"
    case restoreInputMismatch = "restore_input_mismatch"
    case restoreSubmissionUnavailable = "restore_submission_unavailable"
    case idempotencyConflict = "idempotency_conflict"
    case requestTooLarge = "request_too_large"
    case gitUnavailable = "git_unavailable"
    case historyUnavailable = "history_unavailable"
    case historyStorageUnavailable = "history_storage_unavailable"
    case historyIntegrityError = "history_integrity_error"
    case restoreBackingRunUnavailable = "restore_backing_run_unavailable"
    case invalidConfiguration = "invalid_configuration"
    case capabilityUnavailable = "capability_unavailable"
    case authenticationRequired = "authentication_required"
    case remoteUnreachable = "remote_unreachable"
    case remoteRefMissing = "remote_ref_missing"
    case timeout
    case cancelled
    case objectFormatMismatch = "object_format_mismatch"
    case projectMismatch = "project_mismatch"
    case hostileOrCorruptRemote = "hostile_or_corrupt_remote"
    case oversizedTransfer = "oversized_transfer"
    case remoteMoved = "remote_moved"
    case staleLease = "stale_lease"
    case nonFastForward = "non_fast_forward"
    case diverged
    case verificationFailed = "verification_failed"
    case localStorageFailure = "local_storage_failure"
    case operationConflict = "operation_conflict"
    case interrupted
    case workspaceClosed = "workspace_closed"
}

struct HistoryErrorState: Equatable, Sendable {
    let code: HistoryErrorCode
    let message: String
    let isRetryable: Bool

    init?(code: HistoryErrorCode, message: String, isRetryable: Bool) {
        guard HistoryModelValidation.isBoundedText(
            message,
            maximumBytes: HistoryLimits.maximumPublicMessageBytes
        ) else { return nil }
        self.code = code
        self.message = message
        self.isRetryable = isRetryable
    }

    static let workspaceClosed = HistoryErrorState(
        code: .workspaceClosed,
        message: "The history workspace is closed.",
        isRetryable: false
    )!
}

enum HistoryRemoteAction: String, Codable, CaseIterable, Hashable, Sendable {
    case fetch
    case publish
    case push
    case pull
}

enum HistoryRemoteAttemptResult: Equatable, Sendable {
    case succeeded
    case failed(HistoryErrorCode)
}

struct HistoryRemoteSyncStamp: Equatable, Sendable {
    let operationID: HistoryOperationID
    let action: HistoryRemoteAction
    let at: Date
    let result: HistoryRemoteAttemptResult
    let branchCount: Int

    init?(
        operationID: HistoryOperationID,
        action: HistoryRemoteAction,
        at: Date,
        result: HistoryRemoteAttemptResult,
        branchCount: Int
    ) {
        guard (0 ... HistoryLimits.maximumRemoteBranchStatuses).contains(branchCount) else {
            return nil
        }
        self.operationID = operationID
        self.action = action
        self.at = at
        self.result = result
        self.branchCount = branchCount
    }
}

struct HistoryRemoteConfiguration: Equatable, Sendable {
    let name: HistoryRemoteName
    let transport: String
    let displayLocation: String
    let authentication: String
    let capability: String
    let revision: UInt64
    let lastAttempt: HistoryRemoteSyncStamp?
    let lastSuccess: HistoryRemoteSyncStamp?

    init?(
        name: HistoryRemoteName,
        transport: String,
        displayLocation: String,
        authentication: String,
        capability: String,
        revision: UInt64,
        lastAttempt: HistoryRemoteSyncStamp?,
        lastSuccess: HistoryRemoteSyncStamp?
    ) {
        guard
            HistoryModelValidation.isLowerToken(transport),
            HistoryModelValidation.isBoundedText(displayLocation, maximumBytes: 512),
            HistoryModelValidation.isLowerToken(authentication, maximumBytes: 64),
            HistoryModelValidation.isLowerToken(capability, maximumBytes: 64),
            revision > 0,
            lastSuccess?.result == .succeeded || lastSuccess == nil
        else { return nil }
        self.name = name
        self.transport = transport
        self.displayLocation = displayLocation
        self.authentication = authentication
        self.capability = capability
        self.revision = revision
        self.lastAttempt = lastAttempt
        self.lastSuccess = lastSuccess
    }
}

struct HistoryRemoteList: Equatable, Sendable {
    let identity: HistoryRepositoryIdentity
    let remotes: [HistoryRemoteConfiguration]

    init?(identity: HistoryRepositoryIdentity, remotes: [HistoryRemoteConfiguration]) {
        guard
            remotes.count <= HistoryLimits.maximumRemotes,
            HistoryModelValidation.hasUniqueValues(remotes.map(\.name))
        else { return nil }
        self.identity = identity
        self.remotes = remotes
    }
}

enum HistoryRemoteBranchState: String, Codable, CaseIterable, Sendable {
    case absent
    case remoteOnly = "remote_only"
    case unpublished
    case upToDate = "up_to_date"
    case ahead
    case behind
    case diverged
}

struct HistoryRemoteBranchStatus: Equatable, Sendable {
    let remote: HistoryRemoteName
    let branch: HistoryBranchName
    let localTip: HistoryOID?
    let remoteTip: HistoryOID?
    let state: HistoryRemoteBranchState
    let ahead: Int
    let behind: Int

    init?(
        remote: HistoryRemoteName,
        branch: HistoryBranchName,
        localTip: HistoryOID?,
        remoteTip: HistoryOID?,
        state: HistoryRemoteBranchState,
        ahead: Int,
        behind: Int,
        objectFormat: HistoryObjectFormat
    ) {
        guard
            localTip.map({ $0.objectFormat == objectFormat }) ?? true,
            remoteTip.map({ $0.objectFormat == objectFormat }) ?? true,
            (0 ... HistoryLimits.maximumCommits).contains(ahead),
            (0 ... HistoryLimits.maximumCommits).contains(behind)
        else { return nil }
        self.remote = remote
        self.branch = branch
        self.localTip = localTip
        self.remoteTip = remoteTip
        self.state = state
        self.ahead = ahead
        self.behind = behind
    }
}

struct HistoryRemoteBranchList: Equatable, Sendable {
    let identity: HistoryRepositoryIdentity
    let remote: HistoryRemoteName
    let branches: [HistoryRemoteBranchStatus]

    init?(
        identity: HistoryRepositoryIdentity,
        remote: HistoryRemoteName,
        branches: [HistoryRemoteBranchStatus]
    ) {
        guard
            branches.count <= HistoryLimits.maximumRemoteBranchStatuses,
            branches.allSatisfy({ $0.remote == remote }),
            HistoryModelValidation.hasUniqueValues(branches.map(\.branch))
        else { return nil }
        self.identity = identity
        self.remote = remote
        self.branches = branches
    }
}

struct HistoryOperationRequest: Equatable, Hashable, Sendable {
    let branch: HistoryBranchName?
    let prune: Bool
    let expectedRemoteRevision: UInt64
    let expectedRemoteTip: HistoryOID?
    let expectedLocalTip: HistoryOID?

    init?(
        action: HistoryRemoteAction,
        branch: HistoryBranchName?,
        prune: Bool,
        expectedRemoteRevision: UInt64,
        expectedRemoteTip: HistoryOID?,
        expectedLocalTip: HistoryOID?
    ) {
        guard expectedRemoteRevision > 0 else { return nil }
        switch action {
        case .fetch:
            guard expectedRemoteTip == nil, expectedLocalTip == nil else { return nil }
        case .publish, .pull:
            guard
                branch != nil,
                expectedLocalTip != nil,
                expectedRemoteTip == nil,
                !prune
            else { return nil }
        case .push:
            guard
                branch != nil,
                expectedLocalTip != nil,
                expectedRemoteTip != nil,
                !prune
            else { return nil }
        }
        self.branch = branch
        self.prune = prune
        self.expectedRemoteRevision = expectedRemoteRevision
        self.expectedRemoteTip = expectedRemoteTip
        self.expectedLocalTip = expectedLocalTip
    }
}

struct HistoryOperationResult: Equatable, Sendable {
    let operationID: HistoryOperationID
    let action: HistoryRemoteAction
    let remote: HistoryRemoteName
    let branches: [HistoryRemoteBranchStatus]
    let updatedTrackingBranches: [HistoryBranchName]
    let prunedTrackingBranches: [HistoryBranchName]
    let localBranchUpdated: Bool
    let remoteBranchUpdated: Bool
    let atomicTransport: Bool?
    let reconciledAfterInterrupt: Bool

    init?(
        operationID: HistoryOperationID,
        action: HistoryRemoteAction,
        remote: HistoryRemoteName,
        branches: [HistoryRemoteBranchStatus],
        updatedTrackingBranches: [HistoryBranchName],
        prunedTrackingBranches: [HistoryBranchName],
        localBranchUpdated: Bool,
        remoteBranchUpdated: Bool,
        atomicTransport: Bool?,
        reconciledAfterInterrupt: Bool
    ) {
        guard
            branches.count <= HistoryLimits.maximumRemoteBranchStatuses,
            branches.allSatisfy({ $0.remote == remote }),
            updatedTrackingBranches.count <= HistoryLimits.maximumRefChanges,
            prunedTrackingBranches.count <= HistoryLimits.maximumRefChanges,
            HistoryModelValidation.hasUniqueValues(updatedTrackingBranches),
            HistoryModelValidation.hasUniqueValues(prunedTrackingBranches)
        else { return nil }
        self.operationID = operationID
        self.action = action
        self.remote = remote
        self.branches = branches
        self.updatedTrackingBranches = updatedTrackingBranches
        self.prunedTrackingBranches = prunedTrackingBranches
        self.localBranchUpdated = localBranchUpdated
        self.remoteBranchUpdated = remoteBranchUpdated
        self.atomicTransport = atomicTransport
        self.reconciledAfterInterrupt = reconciledAfterInterrupt
    }
}

enum HistoryOperationState: String, Codable, CaseIterable, Sendable {
    case queued
    case running
    case succeeded
    case failed
    case cancelled

    var isTerminal: Bool {
        switch self {
        case .queued, .running: false
        case .succeeded, .failed, .cancelled: true
        }
    }
}

struct HistoryDurableOperation: Equatable, Sendable {
    let id: HistoryOperationID
    let identity: HistoryRepositoryIdentity
    let action: HistoryRemoteAction
    let remote: HistoryRemoteName
    let request: HistoryOperationRequest
    let state: HistoryOperationState
    let cancelRequested: Bool
    let createdAt: Date
    let updatedAt: Date
    let result: HistoryOperationResult?
    let error: HistoryErrorState?

    init?(
        id: HistoryOperationID,
        identity: HistoryRepositoryIdentity,
        action: HistoryRemoteAction,
        remote: HistoryRemoteName,
        request: HistoryOperationRequest,
        state: HistoryOperationState,
        cancelRequested: Bool,
        createdAt: Date,
        updatedAt: Date,
        result: HistoryOperationResult?,
        error: HistoryErrorState?
    ) {
        let terminalShapeIsValid: Bool
        switch state {
        case .queued, .running:
            terminalShapeIsValid = result == nil && error == nil
        case .succeeded:
            terminalShapeIsValid = result != nil && error == nil
        case .failed, .cancelled:
            terminalShapeIsValid = result == nil && error != nil
        }
        guard
            terminalShapeIsValid,
            updatedAt >= createdAt,
            result.map({
                $0.operationID == id && $0.action == action && $0.remote == remote
            }) ?? true
        else { return nil }
        self.id = id
        self.identity = identity
        self.action = action
        self.remote = remote
        self.request = request
        self.state = state
        self.cancelRequested = cancelRequested
        self.createdAt = createdAt
        self.updatedAt = updatedAt
        self.result = result
        self.error = error
    }
}

struct HistoryOperationList: Equatable, Sendable {
    let identity: HistoryRepositoryIdentity
    let operations: [HistoryDurableOperation]

    init?(identity: HistoryRepositoryIdentity, operations: [HistoryDurableOperation]) {
        guard
            operations.count <= HistoryLimits.maximumOperations,
            operations.allSatisfy({ $0.identity == identity }),
            HistoryModelValidation.hasUniqueValues(operations.map(\.id))
        else { return nil }
        self.identity = identity
        self.operations = operations
    }

    func replacing(_ operation: HistoryDurableOperation) -> HistoryOperationList? {
        guard operation.identity == identity else { return nil }
        var updated = operations.filter { $0.id != operation.id }
        updated.append(operation)
        updated.sort {
            ($0.createdAt, $0.id.rawValue) > ($1.createdAt, $1.id.rawValue)
        }
        if updated.count > HistoryLimits.maximumOperations {
            updated.removeLast(updated.count - HistoryLimits.maximumOperations)
        }
        return HistoryOperationList(identity: identity, operations: updated)
    }
}

struct HistoryBranchReceipt: Equatable, Sendable {
    let identity: HistoryRepositoryIdentity
    let branch: HistoryBranch
    let remote: HistoryRemoteName?
    let remoteBranch: HistoryBranchName?

    init?(
        identity: HistoryRepositoryIdentity,
        branch: HistoryBranch,
        remote: HistoryRemoteName? = nil,
        remoteBranch: HistoryBranchName? = nil
    ) {
        guard
            branch.tip.objectFormat == identity.objectFormat,
            (remote == nil) == (remoteBranch == nil)
        else { return nil }
        self.identity = identity
        self.branch = branch
        self.remote = remote
        self.remoteBranch = remoteBranch
    }
}

struct HistoryRemoteConfigurationReceipt: Equatable, Sendable {
    let identity: HistoryRepositoryIdentity
    let configuration: HistoryRemoteConfiguration
}

struct HistoryRemoteRemovalReceipt: Equatable, Sendable {
    let identity: HistoryRepositoryIdentity
    let remote: HistoryRemoteName
}

struct HistoryRestoreAcceptance: Equatable, Sendable {
    let sourceIdentity: HistoryRepositoryIdentity
    let commitSourceRunID: HistoryRunID
    let restoredRunID: HistoryRunID
    let sourceCommit: HistoryOID
    let branch: HistoryBranchName
    let requiresRegeneration: Bool

    init?(
        sourceIdentity: HistoryRepositoryIdentity,
        commitSourceRunID: HistoryRunID? = nil,
        restoredRunID: HistoryRunID,
        sourceCommit: HistoryOID,
        branch: HistoryBranchName,
        requiresRegeneration: Bool
    ) {
        let resolvedCommitSourceRunID = commitSourceRunID ?? sourceIdentity.runID
        guard
            sourceCommit.objectFormat == sourceIdentity.objectFormat,
            restoredRunID != sourceIdentity.runID,
            restoredRunID != resolvedCommitSourceRunID,
            requiresRegeneration
        else { return nil }
        self.sourceIdentity = sourceIdentity
        self.commitSourceRunID = resolvedCommitSourceRunID
        self.restoredRunID = restoredRunID
        self.sourceCommit = sourceCommit
        self.branch = branch
        self.requiresRegeneration = requiresRegeneration
    }
}

enum HistoryMutationReceipt: Equatable, Sendable {
    case branchCreated(HistoryBranchReceipt)
    case remoteConfigured(HistoryRemoteConfigurationReceipt)
    case remoteRemoved(HistoryRemoteRemovalReceipt)
    case restoreAccepted(HistoryRestoreAcceptance)
    case operationAccepted(HistoryDurableOperation)

    var identity: HistoryRepositoryIdentity {
        switch self {
        case let .branchCreated(value): value.identity
        case let .remoteConfigured(value): value.identity
        case let .remoteRemoved(value): value.identity
        case let .restoreAccepted(value): value.sourceIdentity
        case let .operationAccepted(value): value.identity
        }
    }
}

/// The only history value intended for document persistence. Its closed shape
/// cannot encode a URL, credential, display location, or arbitrary provider data.
enum HistoryPersistedSelection: Codable, Equatable, Sendable {
    case overview
    case localBranch(HistoryBranchName)
    case remoteBranch(remote: HistoryRemoteName, branch: HistoryBranchName)
    case commit(HistoryOID)
    case comparison(base: HistorySelector, head: HistorySelector)
    case operations

    private enum Kind: String, Codable {
        case overview
        case localBranch = "local_branch"
        case remoteBranch = "remote_branch"
        case commit
        case comparison
        case operations
    }

    private struct AnyCodingKey: CodingKey, Hashable {
        let stringValue: String
        let intValue: Int? = nil

        init?(stringValue: String) {
            self.stringValue = stringValue
        }

        init?(intValue: Int) {
            return nil
        }
    }

    private enum CodingKeys: String, CodingKey {
        case kind
        case remote
        case branch
        case commit
        case base
        case head
    }

    init(from decoder: Decoder) throws {
        let shape = try decoder.container(keyedBy: AnyCodingKey.self)
        let keys = Set(shape.allKeys.map(\.stringValue))
        let container = try decoder.container(keyedBy: CodingKeys.self)
        let kind = try container.decode(Kind.self, forKey: .kind)
        switch kind {
        case .overview:
            guard keys == [CodingKeys.kind.rawValue] else {
                throw invalidHistoryIdentity(decoder, "Overview selection has an invalid shape")
            }
            self = .overview
        case .localBranch:
            guard keys == [CodingKeys.kind.rawValue, CodingKeys.branch.rawValue] else {
                throw invalidHistoryIdentity(decoder, "Local branch selection has an invalid shape")
            }
            self = .localBranch(try container.decode(HistoryBranchName.self, forKey: .branch))
        case .remoteBranch:
            guard keys == [
                CodingKeys.kind.rawValue,
                CodingKeys.remote.rawValue,
                CodingKeys.branch.rawValue,
            ] else {
                throw invalidHistoryIdentity(decoder, "Remote branch selection has an invalid shape")
            }
            self = .remoteBranch(
                remote: try container.decode(HistoryRemoteName.self, forKey: .remote),
                branch: try container.decode(HistoryBranchName.self, forKey: .branch)
            )
        case .commit:
            guard keys == [CodingKeys.kind.rawValue, CodingKeys.commit.rawValue] else {
                throw invalidHistoryIdentity(decoder, "Commit selection has an invalid shape")
            }
            self = .commit(try container.decode(HistoryOID.self, forKey: .commit))
        case .comparison:
            guard keys == [
                CodingKeys.kind.rawValue,
                CodingKeys.base.rawValue,
                CodingKeys.head.rawValue,
            ] else {
                throw invalidHistoryIdentity(decoder, "Comparison selection has an invalid shape")
            }
            self = .comparison(
                base: try container.decode(HistorySelector.self, forKey: .base),
                head: try container.decode(HistorySelector.self, forKey: .head)
            )
        case .operations:
            guard keys == [CodingKeys.kind.rawValue] else {
                throw invalidHistoryIdentity(decoder, "Operation selection has an invalid shape")
            }
            self = .operations
        }
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        switch self {
        case .overview:
            try container.encode(Kind.overview, forKey: .kind)
        case let .localBranch(branch):
            try container.encode(Kind.localBranch, forKey: .kind)
            try container.encode(branch, forKey: .branch)
        case let .remoteBranch(remote, branch):
            try container.encode(Kind.remoteBranch, forKey: .kind)
            try container.encode(remote, forKey: .remote)
            try container.encode(branch, forKey: .branch)
        case let .commit(commit):
            try container.encode(Kind.commit, forKey: .kind)
            try container.encode(commit, forKey: .commit)
        case let .comparison(base, head):
            try container.encode(Kind.comparison, forKey: .kind)
            try container.encode(base, forKey: .base)
            try container.encode(head, forKey: .head)
        case .operations:
            try container.encode(Kind.operations, forKey: .kind)
        }
    }
}

/// Closed, nonsecret document restoration state. Runtime resources, remote
/// locations, operation payloads, and credentials have no representation here.
struct HistoryRestorationState: Codable, Equatable, Sendable {
    var selection: HistoryPersistedSelection = .overview

    private enum CodingKeys: String, CodingKey, CaseIterable {
        case selection
    }

    private struct AnyCodingKey: CodingKey {
        let stringValue: String
        let intValue: Int? = nil

        init?(stringValue: String) {
            self.stringValue = stringValue
        }

        init?(intValue: Int) {
            return nil
        }
    }

    init(selection: HistoryPersistedSelection = .overview) {
        self.selection = selection
    }

    init(from decoder: Decoder) throws {
        let shape = try decoder.container(keyedBy: AnyCodingKey.self)
        guard Set(shape.allKeys.map(\.stringValue)) == [CodingKeys.selection.rawValue] else {
            throw invalidHistoryIdentity(
                decoder,
                "History restoration state has an invalid shape"
            )
        }
        let container = try decoder.container(keyedBy: CodingKeys.self)
        selection = try container.decode(
            HistoryPersistedSelection.self,
            forKey: .selection
        )
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(selection, forKey: .selection)
    }
}

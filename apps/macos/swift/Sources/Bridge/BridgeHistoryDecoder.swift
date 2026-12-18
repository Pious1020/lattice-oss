import Foundation

/// Decoder for the provider-neutral history wire contract.  The bridge keeps
/// this conversion deliberately closed: only fields represented by the
/// validated HistoryModels are admitted to the app state.
enum BridgeHistoryDecoder {
    struct Failure: Error, Sendable {}
    enum Outcome<Value> {
        case success(Value)
        case failure(HistoryErrorState)
    }

    static func result(
        runID envelopeRunID: String,
        resultType: String,
        value: JSONValue
    ) -> Outcome<HistoryRequestPayload> {
        do {
            guard let identity = identity(value, fallbackRunID: envelopeRunID),
                  identity.runID.rawValue == envelopeRunID,
                  resultRunIDIsValid(value, resultType: resultType, envelopeRunID: envelopeRunID)
            else { throw Failure() }
            let result: HistoryRequestPayload
            switch resultType {
            case "overview": result = .overview(try overview(value, identity: identity))
            case "branches": result = .branches(try branches(value, identity: identity))
            case "log": result = .log(try log(value, identity: identity))
            case "commit": result = .commit(try commitDetails(value, identity: identity))
            case "comparison": result = .comparison(try comparison(value, identity: identity))
            case "merge_preview": result = .mergePreview(try mergePreview(value, identity: identity))
            case "remotes": result = .remotes(try remotes(value, identity: identity))
            case "remote_branches": result = .remoteBranches(try remoteBranches(value, identity: identity))
            case "operations": result = .operations(try operations(value, identity: identity))
            case "operation": result = .operation(try operation(value, identity: identity))
            case "branch_created": result = .mutation(.branchCreated(try branchReceipt(value, identity: identity)))
            case "remote_configured": result = .mutation(.remoteConfigured(try remoteConfigured(value, identity: identity)))
            case "remote_removed": result = .mutation(.remoteRemoved(try remoteRemoved(value, identity: identity)))
            case "restore_accepted": result = .mutation(.restoreAccepted(try restoreAccepted(value, identity: identity)))
            case "operation_accepted": result = .mutation(.operationAccepted(try operation(value, identity: identity)))
            default: throw Failure()
            }
            return .success(result)
        } catch {
            return .failure(errorState(.malformedResponse, "The history response was malformed.", retryable: true))
        }
    }

    static func operation(
        runID envelopeRunID: String,
        operationID outerOperationID: String?,
        value: JSONValue
    ) -> Outcome<(operation: HistoryDurableOperation, terminal: Bool)> {
        do {
            guard string(value["run_id"]) == envelopeRunID,
                  let identity = identity(value, fallbackRunID: envelopeRunID),
                  let operation = try? operation(value, identity: identity)
            else { throw Failure() }
            guard let outerOperationID,
                  let outerID = HistoryOperationID(outerOperationID),
                  outerID == operation.id
            else { throw Failure() }
            guard let terminal = value["terminal"]?.boolValue else { throw Failure() }
            guard operation.state.isTerminal == terminal else { throw Failure() }
            return .success((operation, terminal))
        } catch {
            return .failure(errorState(.malformedResponse, "The history operation update was malformed.", retryable: true))
        }
    }

    static func error(
        runID: String?,
        code rawCode: String?,
        message: String?,
        retryable: Bool
    ) -> HistoryErrorState {
        let code: HistoryErrorCode
        switch rawCode {
        case "ref_conflict": code = .historyBranchMoved
        case let rawCode where rawCode.flatMap(HistoryErrorCode.init(rawValue:)) != nil:
            code = HistoryErrorCode(rawValue: rawCode!)!
        case "", nil: code = .malformedResponse
        default: code = .requestUnavailable
        }
        let text = bounded(message ?? "The history request failed.")
        return HistoryErrorState(code: code, message: text, isRetryable: retryable)!
    }

    private static func identity(_ value: JSONValue, fallbackRunID: String) -> HistoryRepositoryIdentity? {
        let embedded = value["identity"]?.objectValue.map(JSONValue.object)
        let run = string(embedded?["run_id"]) ?? string(value["run_id"]) ?? Optional(fallbackRunID)
        let project = string(embedded?["project"]) ?? string(embedded?["project_id"])
            ?? string(value["project"]) ?? string(value["project_id"])
        let format = string(embedded?["object_format"]) ?? string(value["object_format"])
        guard let run, let project,
              let runID = HistoryRunID(run),
              let projectID = HistoryProjectID(project),
              let format = HistoryObjectFormat(rawValue: format ?? "")
        else { return nil }
        return HistoryRepositoryIdentity(runID: runID, projectID: projectID, objectFormat: format)
    }

    private static func resultRunIDIsValid(
        _ value: JSONValue,
        resultType: String,
        envelopeRunID: String
    ) -> Bool {
        guard let runID = string(value["run_id"]) else { return true }
        return resultType == "restore_accepted" || runID == envelopeRunID
    }

    private static func overview(_ value: JSONValue, identity: HistoryRepositoryIdentity) throws -> HistoryOverview {
        let branchValues = try array(value["branches"]).map { try branch($0, format: identity.objectFormat) }
        guard let generation = string(value["generation"]),
              let activeBranch = string(value["active_branch"]).flatMap(HistoryBranchName.init),
              let activeCommit = oid(value["active_commit"], format: identity.objectFormat),
              let authored = string(value["authored_state_sha256"]).flatMap(HistorySHA256.init),
              let enabled = value["sha256_enabled"]?.boolValue,
              let result = HistoryOverview(identity: identity, generation: generation,
                                           activeBranch: activeBranch, activeCommit: activeCommit,
                                           authoredStateSHA256: authored, SHA256Enabled: enabled,
                                           branches: branchValues)
        else { throw Failure() }
        return result
    }

    private static func branches(_ value: JSONValue, identity: HistoryRepositoryIdentity) throws -> HistoryBranchList {
        let values = try array(value["branches"]).map { try branch($0, format: identity.objectFormat) }
        guard let result = HistoryBranchList(identity: identity, branches: values) else { throw Failure() }
        return result
    }

    private static func branch(_ value: JSONValue, format: HistoryObjectFormat) throws -> HistoryBranch {
        guard let name = string(value["name"]).flatMap(HistoryBranchName.init),
              let tip = oid(value["tip"], format: format),
              let result = HistoryBranch(name: name, tip: tip, objectFormat: format)
        else { throw Failure() }
        return result
    }

    private static func log(_ value: JSONValue, identity: HistoryRepositoryIdentity) throws -> HistoryCommitLog {
        guard let branch = string(value["branch"]).flatMap(HistoryBranchName.init) else { throw Failure() }
        let commits = try array(value["commits"]).map { try commitSummary($0, identity: identity) }
        guard let result = HistoryCommitLog(identity: identity, branch: branch, commits: commits) else { throw Failure() }
        return result
    }

    private static func commitSummary(_ value: JSONValue, identity: HistoryRepositoryIdentity) throws -> HistoryCommitSummary {
        guard let commit = oid(value["oid"], format: identity.objectFormat),
              let message = string(value["message"]),
              let at = date(value["committed_at"] ?? value["created_at"]),
              let authored = string(value["authored_state_sha256"]).flatMap(HistorySHA256.init),
              let operation = string(value["operation"]),
              let actor = actor(value["actor"] ?? .object([:]))
        else { throw Failure() }
        let parents = try array(value["parents"]).map { try requireOID($0, format: identity.objectFormat) }
        let result = HistoryCommitSummary(
            OID: commit,
            parents: parents,
            branch: string(value["branch"]).flatMap(HistoryBranchName.init),
            message: message,
            committedAt: at,
            sourceRunID: string(value["source_run_id"]).flatMap(HistoryRunID.init),
            sourceGeneration: string(value["source_generation"]),
            sourceStateHash: string(value["source_state_hash"]).flatMap(HistoryStateHash.init),
            authoredStateSHA256: authored,
            operation: operation,
            actor: actor
        )
        guard let result else { throw Failure() }
        return result
    }

    private static func commitDetails(_ value: JSONValue, identity: HistoryRepositoryIdentity) throws -> HistoryCommitDetails {
        guard let commit = oid(value["commit"], format: identity.objectFormat),
              let operation = string(value["operation"]),
              let created = date(value["created_at"] ?? value["committed_at"]),
              let actor = actor(value["actor"] ?? .object([:])),
              let authored = string(value["authored_state_sha256"]).flatMap(HistorySHA256.init),
              let availability = byteAvailability(value["byte_availability"] ?? .object([:]))
        else { throw Failure() }
        let parents = try array(value["parents"]).map { try requireOID($0, format: identity.objectFormat) }
        let authoredEntities = try array(value["authored_entities"]).map { try entity($0) }
        let derivedEntities = try array(value["derived_entities"]).map { try entity($0) }
        let artifacts = try array(value["artifact_pointers"]).map { try artifact($0) }
        let inputs = try array(value["input_artifact_pointers"]).map { try artifact($0) }
        let unsealed = try array(value["unsealed_artifact_ids"]).map { try entityID($0) }
        let invalidated = try array(value["invalidated_entities"]).map { try requireString($0) }
        guard let result = HistoryCommitDetails(
            identity: identity, commit: commit, parents: parents, operation: operation,
            createdAt: created, actor: actor,
            sourceRunID: string(value["source_run_id"]).flatMap(HistoryRunID.init),
            sourceGeneration: string(value["source_generation"]),
            sourceStateHash: string(value["source_state_hash"]).flatMap(HistoryStateHash.init),
            authoredStateSHA256: authored, authoredEntities: authoredEntities,
            derivedEntities: derivedEntities, artifactPointers: artifacts,
            inputPointers: inputs, unsealedArtifactIDs: unsealed,
            invalidatedEntities: invalidated, byteAvailability: availability
        ) else { throw Failure() }
        return result
    }

    private static func comparison(_ value: JSONValue, identity: HistoryRepositoryIdentity) throws -> HistoryComparison {
        guard let base = selector(value["base_selector"]), let head = selector(value["head_selector"]),
              let baseOID = oid(value["base_oid"], format: identity.objectFormat),
              let headOID = oid(value["head_oid"], format: identity.objectFormat),
              let authored = value["authored_state_changed"]?.boolValue else { throw Failure() }
        let mergeBases = try array(value["merge_bases"]).map { try requireOID($0, format: identity.objectFormat) }
        let authoredDiff = try diff(value["authored"])
        let derivedDiff = try diff(value["derived"])
        let artifactChanges = try array(value["artifact_changes"]).map { try valueDelta($0) }
        let measurementChanges = try array(value["measurement_changes"]).map { try valueDelta($0) }
        guard let result = HistoryComparison(identity: identity, baseSelector: base, headSelector: head,
                                             baseOID: baseOID, headOID: headOID, mergeBases: mergeBases,
                                             authoredStateChanged: authored, authored: authoredDiff,
                                             derived: derivedDiff, artifactChanges: artifactChanges,
                                             measurementChanges: measurementChanges) else { throw Failure() }
        return result
    }

    private static func mergePreview(_ value: JSONValue, identity: HistoryRepositoryIdentity) throws -> HistoryMergePreview {
        guard let ours = selector(value["ours_selector"]), let theirs = selector(value["theirs_selector"]),
              let base = oid(value["base_commit"], format: identity.objectFormat),
              let oursCommit = oid(value["ours_commit"], format: identity.objectFormat),
              let theirsCommit = oid(value["theirs_commit"], format: identity.objectFormat),
              let clean = value["clean"]?.boolValue,
              let regenerate = value["requires_regeneration"]?.boolValue else { throw Failure() }
        let conflicts = try array(value["conflicts"]).map { try mergeConflict($0) }
        let merged = try array(value["merged_entity_ids"]).map { try entityID($0) }
        let invalidated = try array(value["invalidated_entities"]).map { try requireString($0) }
        guard let result = HistoryMergePreview(identity: identity, oursSelector: ours, theirsSelector: theirs,
                                               baseCommit: base, oursCommit: oursCommit, theirsCommit: theirsCommit,
                                               clean: clean, conflicts: conflicts, mergedEntityIDs: merged,
                                               authoredStateSHA256: string(value["authored_state_sha256"]).flatMap(HistorySHA256.init),
                                               invalidatedEntities: invalidated, requiresRegeneration: regenerate) else { throw Failure() }
        return result
    }

    private static func remotes(_ value: JSONValue, identity: HistoryRepositoryIdentity) throws -> HistoryRemoteList {
        let values = try array(value["remotes"]).map { try remote($0) }
        guard let result = HistoryRemoteList(identity: identity, remotes: values) else { throw Failure() }
        return result
    }

    private static func remoteBranches(_ value: JSONValue, identity: HistoryRepositoryIdentity) throws -> HistoryRemoteBranchList {
        guard let remote = string(value["remote"]).flatMap(HistoryRemoteName.init) else { throw Failure() }
        let values = try array(value["branches"]).map { try remoteBranch($0, remote: remote, format: identity.objectFormat) }
        guard let result = HistoryRemoteBranchList(identity: identity, remote: remote, branches: values) else { throw Failure() }
        return result
    }

    private static func operations(_ value: JSONValue, identity: HistoryRepositoryIdentity) throws -> HistoryOperationList {
        let values = try array(value["operations"]).map { try operation($0, identity: identity) }
        guard let result = HistoryOperationList(identity: identity, operations: values) else { throw Failure() }
        return result
    }

    private static func operation(_ value: JSONValue, identity: HistoryRepositoryIdentity) throws -> HistoryDurableOperation {
        guard let id = string(value["id"]).flatMap(HistoryOperationID.init),
              let action = string(value["action"]).flatMap(HistoryRemoteAction.init),
              let remote = string(value["remote"]).flatMap(HistoryRemoteName.init),
              let state = string(value["state"]).flatMap(HistoryOperationState.init(rawValue:)),
              let cancel = value["cancel_requested"]?.boolValue,
              let created = date(value["created_at"]), let updated = date(value["updated_at"])
        else { throw Failure() }
        let request = try operationRequest(value["request"], action: action, format: identity.objectFormat)
        let result = try nonNull(value["result"]).map {
            try operationResult($0, identity: identity, action: action, remote: remote, operationID: id)
        }
        let failure = try nonNull(value["error"]).map { try operationError($0) }
        guard let operation = HistoryDurableOperation(id: id, identity: identity, action: action, remote: remote,
                                                      request: request, state: state, cancelRequested: cancel,
                                                      createdAt: created, updatedAt: updated, result: result, error: failure)
        else { throw Failure() }
        return operation
    }

    private static func operationRequest(_ value: JSONValue?, action: HistoryRemoteAction, format: HistoryObjectFormat) throws -> HistoryOperationRequest {
        let value = value ?? .object([:])
        let branch = string(value["branch"]).flatMap(HistoryBranchName.init)
        let prune = value["prune"]?.boolValue ?? false
        guard let revision = value["expected_remote_revision"]?.integerValue else { throw Failure() }
        let remoteTip = try nonNull(value["expected_remote_tip"]).map { try requireOID($0, format: format) }
        let localTip = try nonNull(value["expected_local_tip"]).map { try requireOID($0, format: format) }
        guard let request = HistoryOperationRequest(action: action, branch: branch, prune: prune,
                                                    expectedRemoteRevision: revision,
                                                    expectedRemoteTip: remoteTip, expectedLocalTip: localTip) else { throw Failure() }
        return request
    }

    private static func operationResult(_ value: JSONValue, identity: HistoryRepositoryIdentity, action: HistoryRemoteAction, remote: HistoryRemoteName, operationID: HistoryOperationID) throws -> HistoryOperationResult {
        guard string(value["operation_id"]).flatMap(HistoryOperationID.init) == Optional(operationID),
              string(value["action"]).flatMap(HistoryRemoteAction.init) == Optional(action),
              string(value["remote"]).flatMap(HistoryRemoteName.init) == Optional(remote)
        else { throw Failure() }
        let branches = try array(value["branches"]).map { try remoteBranch($0, remote: remote, format: identity.objectFormat) }
        let updated = try array(value["updated_tracking_refs"]).map { try branchName($0) }
        let pruned = try array(value["pruned_tracking_refs"]).map { try branchName($0) }
        guard let result = HistoryOperationResult(operationID: operationID, action: action, remote: remote,
                                                  branches: branches, updatedTrackingBranches: updated,
                                                  prunedTrackingBranches: pruned,
                                                  localBranchUpdated: value["local_branch_updated"]?.boolValue ?? false,
                                                  remoteBranchUpdated: value["remote_branch_updated"]?.boolValue ?? false,
                                                  atomicTransport: value["atomic_transport"]?.boolValue,
                                                  reconciledAfterInterrupt: value["reconciled_after_interrupt"]?.boolValue ?? false) else { throw Failure() }
        return result
    }

    private static func operationError(_ value: JSONValue) throws -> HistoryErrorState {
        guard let code = string(value["code"]), let message = string(value["message"]) else { throw Failure() }
        return error(runID: nil, code: code, message: message, retryable: false)
    }

    private static func branchReceipt(_ value: JSONValue, identity: HistoryRepositoryIdentity) throws -> HistoryBranchReceipt {
        let branch = try branch(value["branch"] ?? value, format: identity.objectFormat)
        let remote = string(value["remote"]).flatMap(HistoryRemoteName.init)
        let remoteBranch = string(value["remote_branch"]).flatMap(HistoryBranchName.init)
        guard let result = HistoryBranchReceipt(identity: identity, branch: branch, remote: remote, remoteBranch: remoteBranch) else { throw Failure() }
        return result
    }

    private static func remoteConfigured(_ value: JSONValue, identity: HistoryRepositoryIdentity) throws -> HistoryRemoteConfigurationReceipt {
        guard let config = try nonNull(value["configuration"]).map({ try remote($0) }) ?? Optional(try remote(value)),
              let result = HistoryRemoteConfigurationReceipt(identity: identity, configuration: config) as HistoryRemoteConfigurationReceipt? else { throw Failure() }
        return result
    }

    private static func remoteRemoved(_ value: JSONValue, identity: HistoryRepositoryIdentity) throws -> HistoryRemoteRemovalReceipt {
        guard let remote = string(value["remote"]).flatMap(HistoryRemoteName.init) else { throw Failure() }
        return HistoryRemoteRemovalReceipt(identity: identity, remote: remote)
    }

    private static func restoreAccepted(_ value: JSONValue, identity: HistoryRepositoryIdentity) throws -> HistoryRestoreAcceptance {
        guard let contextRun = string(value["context_run"]).flatMap(HistoryRunID.init),
              contextRun == identity.runID,
              let commitSourceRun = string(value["source_run"]).flatMap(HistoryRunID.init),
              let restored = string(value["run_id"]).flatMap(HistoryRunID.init), restored != identity.runID,
              let source = string(value["source_commit"]).flatMap({ HistoryOID($0, objectFormat: identity.objectFormat) }),
              let branch = string(value["branch"]).flatMap(HistoryBranchName.init),
              let regen = value["requires_regeneration"]?.boolValue,
              let result = HistoryRestoreAcceptance(sourceIdentity: identity,
                                                    commitSourceRunID: commitSourceRun,
                                                    restoredRunID: restored,
                                                    sourceCommit: source, branch: branch, requiresRegeneration: regen) else { throw Failure() }
        return result
    }

    private static func actor(_ value: JSONValue) -> HistoryActor? {
        guard let kind = string(value["kind"]) ?? string(value["type"]) ?? Optional("system"),
              let name = string(value["name"]) ?? string(value["display_name"]) ?? Optional("Lattice") else { return nil }
        return HistoryActor(kind: kind, name: name)
    }

    private static func entity(_ value: JSONValue) throws -> HistoryEntitySnapshot {
        guard let id = string(value["id"]).flatMap(HistoryEntityID.init), let kind = string(value["kind"]),
              let result = HistoryEntitySnapshot(id: id, kind: kind, value: value["value"] ?? .null) else { throw Failure() }
        return result
    }

    private static func artifact(_ value: JSONValue) throws -> HistoryArtifactPointer {
        guard let id = string(value["id"]).flatMap(HistoryEntityID.init), let kind = string(value["kind"]),
              let sha = string(value["sha256"]).flatMap(HistorySHA256.init),
              let availability = byteAvailability(value["availability"] ?? .object([:])),
              let result = HistoryArtifactPointer(id: id, kind: kind, SHA256: sha,
                                                  byteCount: value["size_bytes"]?.integerValue ?? value["byte_count"]?.integerValue,
                                                  availability: availability) else { throw Failure() }
        return result
    }

    private static func byteAvailability(_ value: JSONValue) -> HistoryByteAvailability? {
        guard let bytes = value["bytes_in_history"]?.boolValue,
              let state = string(value["local_backing_state"]).flatMap(HistoryLocalBackingState.init(rawValue:)) else { return nil }
        return HistoryByteAvailability(bytesInHistory: bytes, localBackingState: state)
    }

    private static func diff(_ value: JSONValue?) throws -> HistoryEntityDiff {
        let value = value ?? .object([:])
        let added = try array(value["added"]).map { try entityID($0) }
        let removed = try array(value["removed"]).map { try entityID($0) }
        let changed = try array(value["changed"]).map { try changedEntity($0) }
        guard let result = HistoryEntityDiff(added: added, removed: removed, changed: changed) else { throw Failure() }
        return result
    }

    private static func changedEntity(_ value: JSONValue) throws -> HistoryChangedEntity {
        guard let id = string(value["id"]).flatMap(HistoryEntityID.init) else { throw Failure() }
        let fields = try array(value["fields"]).map { try fieldDelta($0) }
        guard let result = HistoryChangedEntity(id: id, fields: fields) else { throw Failure() }
        return result
    }

    private static func fieldDelta(_ value: JSONValue) throws -> HistoryFieldDelta {
        guard let path = string(value["path"]), let result = HistoryFieldDelta(path: path, oldValue: value["old"], newValue: value["new"]) else { throw Failure() }
        return result
    }

    private static func valueDelta(_ value: JSONValue) throws -> HistoryValueDelta {
        guard let id = string(value["id"]).flatMap(HistoryEntityID.init),
              let result = HistoryValueDelta(id: id, before: value["before"], after: value["after"]) else { throw Failure() }
        return result
    }

    private static func mergeConflict(_ value: JSONValue) throws -> HistoryMergeConflict {
        guard let id = string(value["entity_id"]).flatMap(HistoryEntityID.init), let path = string(value["path"]),
              let reason = string(value["reason"]), let result = HistoryMergeConflict(entityID: id, path: path, reason: reason,
                                                                                         base: value["base"], ours: value["ours"], theirs: value["theirs"]) else { throw Failure() }
        return result
    }

    private static func remote(_ value: JSONValue) throws -> HistoryRemoteConfiguration {
        guard let name = string(value["name"]).flatMap(HistoryRemoteName.init), let transport = string(value["transport"]),
              let location = string(value["display_url"]) ?? string(value["display_location"]),
              let auth = string(value["authentication"]), let capability = string(value["capability"]),
              let revision = value["revision"]?.integerValue,
              let result = HistoryRemoteConfiguration(name: name, transport: transport, displayLocation: location,
                                                      authentication: auth, capability: capability, revision: revision,
                                                      lastAttempt: try syncStamp(value["last_attempt"]),
                                                      lastSuccess: try syncStamp(value["last_success"])) else { throw Failure() }
        return result
    }

    private static func syncStamp(_ value: JSONValue?) throws -> HistoryRemoteSyncStamp? {
        guard let value = nonNull(value) else { return nil }
        guard let operationID = string(value["operation_id"]).flatMap(HistoryOperationID.init),
              let action = string(value["action"]).flatMap(HistoryRemoteAction.init),
              let at = date(value["at"] ?? value["updated_at"] ?? value["created_at"]),
              let count = value["branch_count"]?.integerValue,
              let result = syncResult(value) else { throw Failure() }
        guard let stamp = HistoryRemoteSyncStamp(operationID: operationID, action: action, at: at,
                                                  result: result, branchCount: Int(count)) else { throw Failure() }
        return stamp
    }

    private static func syncResult(_ value: JSONValue) -> HistoryRemoteAttemptResult? {
        let raw = string(value["result"]) ?? string(value["status"])
        if raw == "succeeded" || raw == "success" || value["succeeded"]?.boolValue == true {
            return .succeeded
        }
        guard let raw else { return nil }
        return .failed(error(runID: nil, code: raw, message: "", retryable: false).code)
    }

    private static func remoteBranch(_ value: JSONValue, remote: HistoryRemoteName, format: HistoryObjectFormat) throws -> HistoryRemoteBranchStatus {
        guard let branch = string(value["branch"]).flatMap(HistoryBranchName.init),
              let state = string(value["state"]).flatMap(HistoryRemoteBranchState.init(rawValue:)),
              let ahead = value["ahead"]?.integerValue, let behind = value["behind"]?.integerValue,
              let result = HistoryRemoteBranchStatus(remote: remote, branch: branch,
                                                     localTip: try nonNull(value["local_tip"]).map { try requireOID($0, format: format) },
                                                     remoteTip: try nonNull(value["remote_tip"]).map { try requireOID($0, format: format) },
                                                     state: state, ahead: Int(ahead), behind: Int(behind), objectFormat: format) else { throw Failure() }
        return result
    }

    private static func selector(_ value: JSONValue?) -> HistorySelector? {
        guard let kind = string(value?["kind"]), let raw = string(value?["value"]) else { return nil }
        switch kind {
        case "branch": return HistoryBranchName(raw).map(HistorySelector.branch)
        case "commit": return HistoryOID(raw).map(HistorySelector.commit)
        default: return nil
        }
    }

    private static func oid(_ value: JSONValue?, format: HistoryObjectFormat) -> HistoryOID? {
        string(value).flatMap { HistoryOID($0, objectFormat: format) }
    }

    private static func requireOID(_ value: JSONValue, format: HistoryObjectFormat) throws -> HistoryOID {
        guard let result = oid(value, format: format) else { throw Failure() }
        return result
    }

    private static func entityID(_ value: JSONValue) throws -> HistoryEntityID {
        guard let result = string(value).flatMap(HistoryEntityID.init) else { throw Failure() }
        return result
    }

    private static func branchName(_ value: JSONValue) throws -> HistoryBranchName {
        let raw = try requireString(value)
        guard let result = HistoryBranchName(raw) else { throw Failure() }
        return result
    }

    private static func array(_ value: JSONValue?) throws -> [JSONValue] {
        guard let values = value?.arrayValue else { throw Failure() }
        return values
    }

    private static func requireString(_ value: JSONValue) throws -> String {
        guard let result = value.stringValue, case .string = value else { throw Failure() }
        return result
    }

    private static func string(_ value: JSONValue?) -> String? {
        guard let value, case let .string(result) = value else { return nil }
        return result
    }

    private static func nonNull(_ value: JSONValue?) -> JSONValue? {
        guard let value, value != .null else { return nil }
        return value
    }

    private static func date(_ value: JSONValue?) -> Date? {
        guard let raw = string(value) else { return nil }
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return formatter.date(from: raw) ?? {
            formatter.formatOptions = [.withInternetDateTime]
            return formatter.date(from: raw)
        }()
    }

    private static func bounded(_ value: String) -> String {
        let scrubbed = value.filter { scalar in
            scalar.unicodeScalars.allSatisfy { $0.value >= 32 && $0.value < 127 }
        }
        let result = String(scrubbed.prefix(HistoryLimits.maximumPublicMessageBytes))
        return result.isEmpty ? "The history request failed." : result
    }

    private static func errorState(_ code: HistoryErrorCode, _ message: String, retryable: Bool) -> HistoryErrorState {
        HistoryErrorState(code: code, message: bounded(message), isRetryable: retryable)!
    }
}

private extension Optional where Wrapped == HistoryBranchName {
    func unwrap() throws -> HistoryBranchName {
        guard let value = self else { throw BridgeHistoryDecoder.Failure() }
        return value
    }
}

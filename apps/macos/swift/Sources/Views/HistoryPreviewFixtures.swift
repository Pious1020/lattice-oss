import Foundation

/// Provider-free, deterministic state used only by the native UI capture and
/// accessibility harnesses. Every value passes through the same typed models
/// and reducer as live history responses; no runtime command is emitted.
enum HistoryPreviewFixtures {
    enum Variant: String, CaseIterable {
        case empty
        case localOnly
        case divergedRemote
        case operationCancellation
        case authenticationUnavailable
        case objectFormatMismatch
        case cleanComparison
        case mergeConflict
        case restoreAccepted
        case offlineError
    }

    static let runID = HistoryRunID("fixture-run-history")!
    static let restoredRunID = HistoryRunID("fixture-run-restored")!
    static var manifestBranch: String { main.rawValue }
    static var manifestCommitOID: String { localOID.rawValue }

    private static let projectID = HistoryProjectID("prj-fixture-history")!
    private static let main = HistoryBranchName("main")!
    private static let feature = HistoryBranchName("mounting/right")!
    private static let remote = HistoryRemoteName("origin")!
    private static let baseOID = HistoryOID(String(repeating: "a", count: 64))!
    private static let localOID = HistoryOID(String(repeating: "b", count: 64))!
    private static let remoteOID = HistoryOID(String(repeating: "c", count: 64))!
    private static let authoredDigest = HistorySHA256(String(repeating: "d", count: 64))!
    private static let pointerDigest = HistorySHA256(String(repeating: "e", count: 64))!
    private static let operationID = HistoryOperationID(
        "11111111-2222-4333-8444-555555555555"
    )!
    private static let lastAttemptOperationID = HistoryOperationID(
        "66666666-7777-4888-8999-aaaaaaaaaaaa"
    )!
    private static let fixedDate = Date(timeIntervalSince1970: 1_735_689_600)

    static func applies(to rawName: String) -> Bool {
        let name = rawName.lowercased()
        return name == "history" || name == "history-sheet" || name.hasPrefix("history-")
    }

    static func variant(named rawName: String) -> Variant {
        let name = rawName.lowercased()
        if name.contains("empty") { return .empty }
        if name.contains("diverg") { return .divergedRemote }
        if name.contains("operation") || name.contains("cancel") {
            return .operationCancellation
        }
        if name.contains("auth") { return .authenticationUnavailable }
        if name.contains("object-format") || name.contains("object_format") {
            return .objectFormatMismatch
        }
        if name.contains("clean") || name.contains("compare") {
            return .cleanComparison
        }
        if name.contains("conflict") { return .mergeConflict }
        if name.contains("restore") || name.contains("regeneration") {
            return .restoreAccepted
        }
        if name.contains("offline") { return .offlineError }
        return .localOnly
    }

    static func state(
        workspaceID: HistoryWorkspaceID,
        named rawName: String
    ) -> HistoryState {
        var state = HistoryState(workspaceID: workspaceID)
        let variant = variant(named: rawName)
        guard variant != .empty else { return state }

        HistoryReducer.reduce(
            &state,
            .activateRun(workspaceID: workspaceID, runID: runID)
        )
        HistoryReducer.reduce(
            &state,
            .select(workspaceID: workspaceID, selection: .localBranch(main))
        )

        let identity = HistoryRepositoryIdentity(
            runID: runID,
            projectID: projectID,
            objectFormat: .sha256
        )
        let branches = [
            HistoryBranch(name: main, tip: localOID, objectFormat: .sha256)!,
            HistoryBranch(name: feature, tip: remoteOID, objectFormat: .sha256)!,
        ]
        succeed(
            &state,
            target: .overview,
            payload: .overview(HistoryOverview(
                identity: identity,
                generation: "fixture-generation-7",
                activeBranch: main,
                activeCommit: localOID,
                authoredStateSHA256: authoredDigest,
                SHA256Enabled: true,
                branches: branches
            )!),
            request: "fixture-overview"
        )
        succeed(
            &state,
            target: .branches,
            payload: .branches(HistoryBranchList(
                identity: identity,
                branches: branches
            )!),
            request: "fixture-branches"
        )
        succeed(
            &state,
            target: .log(main),
            payload: .log(commitLog(identity: identity)),
            request: "fixture-log"
        )
        succeed(
            &state,
            target: .commit(localOID),
            payload: .commit(commitDetails(identity: identity)),
            request: "fixture-commit"
        )
        succeed(
            &state,
            target: .remotes,
            payload: .remotes(HistoryRemoteList(identity: identity, remotes: [])!),
            request: "fixture-remotes"
        )
        succeed(
            &state,
            target: .operations,
            payload: .operations(HistoryOperationList(identity: identity, operations: [])!),
            request: "fixture-operations"
        )

        switch variant {
        case .empty, .localOnly:
            break
        case .divergedRemote:
            seedRemote(
                &state,
                identity: identity,
                capability: "available",
                authentication: "none",
                branchState: .diverged
            )
            HistoryReducer.reduce(
                &state,
                .select(
                    workspaceID: workspaceID,
                    selection: .remoteBranch(remote: remote, branch: main)
                )
            )
            succeed(
                &state,
                target: .remoteBranches(remote),
                payload: .remoteBranches(remoteBranches(
                    identity: identity,
                    state: .diverged
                )),
                request: "fixture-diverged-branches"
            )
        case .operationCancellation:
            HistoryReducer.reduce(
                &state,
                .select(workspaceID: workspaceID, selection: .operations)
            )
            seedRemote(
                &state,
                identity: identity,
                capability: "available",
                authentication: "none",
                branchState: .upToDate
            )
            let operation = runningOperation(identity: identity)
            succeed(
                &state,
                target: .operations,
                payload: .operations(HistoryOperationList(
                    identity: identity,
                    operations: [operation]
                )!),
                request: "fixture-running-operation"
            )
        case .authenticationUnavailable:
            seedRemote(
                &state,
                identity: identity,
                capability: "authentication_required",
                authentication: "required",
                branchState: nil
            )
            HistoryReducer.reduce(
                &state,
                .select(
                    workspaceID: workspaceID,
                    selection: .remoteBranch(remote: remote, branch: main)
                )
            )
            fail(
                &state,
                target: .remoteBranches(remote),
                error: HistoryErrorState(
                    code: .authenticationRequired,
                    message: "Authentication capability is unavailable for this remote.",
                    isRetryable: true
                )!,
                request: "fixture-auth-unavailable"
            )
        case .objectFormatMismatch:
            seedRemote(
                &state,
                identity: identity,
                capability: "object_format_mismatch",
                authentication: "none",
                branchState: nil
            )
            HistoryReducer.reduce(
                &state,
                .select(
                    workspaceID: workspaceID,
                    selection: .remoteBranch(remote: remote, branch: main)
                )
            )
            fail(
                &state,
                target: .remoteBranches(remote),
                error: HistoryErrorState(
                    code: .objectFormatMismatch,
                    message: "The verified remote object format does not match this history.",
                    isRetryable: false
                )!,
                request: "fixture-format-mismatch"
            )
        case .cleanComparison:
            let base = HistorySelector.commit(baseOID)
            let head = HistorySelector.commit(localOID)
            HistoryReducer.reduce(
                &state,
                .select(
                    workspaceID: workspaceID,
                    selection: .comparison(base: base, head: head)
                )
            )
            succeed(
                &state,
                target: .comparison(base: base, head: head),
                payload: .comparison(cleanComparison(identity: identity)),
                request: "fixture-clean-comparison"
            )
            succeed(
                &state,
                target: .mergePreview(ours: base, theirs: head),
                payload: .mergePreview(cleanMergePreview(identity: identity)),
                request: "fixture-clean-preview"
            )
        case .mergeConflict:
            let ours = HistorySelector.commit(localOID)
            let theirs = HistorySelector.commit(remoteOID)
            HistoryReducer.reduce(
                &state,
                .select(
                    workspaceID: workspaceID,
                    selection: .comparison(base: ours, head: theirs)
                )
            )
            succeed(
                &state,
                target: .mergePreview(ours: ours, theirs: theirs),
                payload: .mergePreview(conflictedMergePreview(identity: identity)),
                request: "fixture-conflict-preview"
            )
        case .restoreAccepted:
            HistoryReducer.reduce(
                &state,
                .select(workspaceID: workspaceID, selection: .commit(localOID))
            )
            // A real workspace refreshes the selection-bound list after the
            // commit selection changes. Keep the restore fixture faithful to
            // that completed read so its recent commit remains inspectable.
            succeed(
                &state,
                target: .log(main),
                payload: .log(commitLog(identity: identity)),
                request: "fixture-restored-log"
            )
            let branch = HistoryBranchName("restore/fixture")!
            succeed(
                &state,
                target: .restore(commit: localOID, branch: branch),
                payload: .mutation(.restoreAccepted(HistoryRestoreAcceptance(
                    sourceIdentity: identity,
                    restoredRunID: restoredRunID,
                    sourceCommit: localOID,
                    branch: branch,
                    requiresRegeneration: true
                )!)),
                request: "fixture-restore-accepted"
            )
            succeed(
                &state,
                target: .commit(localOID),
                payload: .commit(commitDetails(identity: identity)),
                request: "fixture-restored-commit"
            )
        case .offlineError:
            fail(
                &state,
                target: .overview,
                error: HistoryErrorState(
                    code: .remoteUnreachable,
                    message: "History is offline. Local recorded state remains unchanged.",
                    isRetryable: true
                )!,
                request: "fixture-offline-error"
            )
        }
        return state
    }

    @MainActor
    static func seed(_ store: WorkspaceStore, named rawName: String) {
        guard applies(to: rawName) else { return }
        store.history = state(workspaceID: store.history.workspaceID, named: rawName)
        // Setting the presentation bit cannot emit a history refresh. Calling
        // openHistoryWorkspace() here would deliberately be the wrong fixture.
        store.isHistoryWorkspacePresented = true
    }

    private static func commitLog(
        identity: HistoryRepositoryIdentity
    ) -> HistoryCommitLog {
        let actor = HistoryActor(kind: "user", name: "Fixture designer")!
        let base = HistoryCommitSummary(
            OID: baseOID,
            parents: [],
            branch: main,
            message: "Create compressor wheel",
            committedAt: fixedDate,
            sourceRunID: runID,
            sourceGeneration: "fixture-generation-6",
            sourceStateHash: HistoryStateHash(
                "sha256:" + String(repeating: "1", count: 64)
            ),
            authoredStateSHA256: HistorySHA256(String(repeating: "2", count: 64))!,
            operation: "create",
            actor: actor
        )!
        let head = HistoryCommitSummary(
            OID: localOID,
            parents: [baseOID],
            branch: main,
            message: "Refine mounting clearances",
            committedAt: fixedDate.addingTimeInterval(60),
            sourceRunID: runID,
            sourceGeneration: "fixture-generation-7",
            sourceStateHash: HistoryStateHash(
                "sha256:" + String(repeating: "3", count: 64)
            ),
            authoredStateSHA256: authoredDigest,
            operation: "iterate",
            actor: actor
        )!
        return HistoryCommitLog(identity: identity, branch: main, commits: [head, base])!
    }

    private static func commitDetails(
        identity: HistoryRepositoryIdentity
    ) -> HistoryCommitDetails {
        let authoredID = HistoryEntityID("impeller-body")!
        let derivedID = HistoryEntityID("derived-mesh")!
        let pointerID = HistoryEntityID("artifact-step")!
        return HistoryCommitDetails(
            identity: identity,
            commit: localOID,
            parents: [baseOID],
            operation: "iterate",
            createdAt: fixedDate.addingTimeInterval(60),
            actor: HistoryActor(kind: "user", name: "Fixture designer")!,
            sourceRunID: runID,
            sourceGeneration: "fixture-generation-7",
            sourceStateHash: HistoryStateHash(
                "sha256:" + String(repeating: "3", count: 64)
            ),
            authoredStateSHA256: authoredDigest,
            authoredEntities: [HistoryEntitySnapshot(
                id: authoredID,
                kind: "part",
                value: .object([
                    "height_mm": .number(24),
                    "width_mm": .number(48),
                ])
            )!],
            derivedEntities: [HistoryEntitySnapshot(
                id: derivedID,
                kind: "mesh",
                value: .object(["status": .string("requires_regeneration")])
            )!],
            artifactPointers: [HistoryArtifactPointer(
                id: pointerID,
                kind: "step",
                SHA256: pointerDigest,
                byteCount: 4_096,
                availability: HistoryByteAvailability(
                    bytesInHistory: false,
                    localBackingState: .unavailable
                )
            )!],
            inputPointers: [],
            unsealedArtifactIDs: [pointerID],
            invalidatedEntities: ["derived-mesh", "fit-measurements"],
            byteAvailability: HistoryByteAvailability(
                bytesInHistory: false,
                localBackingState: .unavailable
            )
        )!
    }

    private static func seedRemote(
        _ state: inout HistoryState,
        identity: HistoryRepositoryIdentity,
        capability: String,
        authentication: String,
        branchState: HistoryRemoteBranchState?
    ) {
        let stampResult: HistoryRemoteAttemptResult = capability == "available"
            ? .succeeded
            : .failed(capability == "authentication_required"
                ? .authenticationRequired
                : .objectFormatMismatch)
        let stamp = HistoryRemoteSyncStamp(
            operationID: lastAttemptOperationID,
            action: .fetch,
            at: fixedDate.addingTimeInterval(120),
            result: stampResult,
            branchCount: branchState == nil ? 0 : 1
        )!
        let configuration = HistoryRemoteConfiguration(
            name: remote,
            transport: "https",
            displayLocation: "Fixture remote location redacted",
            authentication: authentication,
            capability: capability,
            revision: 3,
            lastAttempt: stamp,
            lastSuccess: capability == "available" ? stamp : nil
        )!
        succeed(
            &state,
            target: .remotes,
            payload: .remotes(HistoryRemoteList(
                identity: identity,
                remotes: [configuration]
            )!),
            request: "fixture-remote-\(capability)"
        )
        if let branchState {
            succeed(
                &state,
                target: .remoteBranches(remote),
                payload: .remoteBranches(remoteBranches(
                    identity: identity,
                    state: branchState
                )),
                request: "fixture-remote-branches-\(branchState.rawValue)"
            )
        }
    }

    private static func remoteBranches(
        identity: HistoryRepositoryIdentity,
        state: HistoryRemoteBranchState
    ) -> HistoryRemoteBranchList {
        let counts = state == .diverged ? (ahead: 2, behind: 1) : (ahead: 0, behind: 0)
        return HistoryRemoteBranchList(
            identity: identity,
            remote: remote,
            branches: [HistoryRemoteBranchStatus(
                remote: remote,
                branch: main,
                localTip: localOID,
                remoteTip: state == .upToDate ? localOID : remoteOID,
                state: state,
                ahead: counts.ahead,
                behind: counts.behind,
                objectFormat: .sha256
            )!]
        )!
    }

    private static func runningOperation(
        identity: HistoryRepositoryIdentity
    ) -> HistoryDurableOperation {
        let request = HistoryOperationRequest(
            action: .fetch,
            branch: main,
            prune: true,
            expectedRemoteRevision: 3,
            expectedRemoteTip: nil,
            expectedLocalTip: nil
        )!
        return HistoryDurableOperation(
            id: operationID,
            identity: identity,
            action: .fetch,
            remote: remote,
            request: request,
            state: .running,
            cancelRequested: true,
            createdAt: fixedDate.addingTimeInterval(120),
            updatedAt: fixedDate.addingTimeInterval(150),
            result: nil,
            error: nil
        )!
    }

    private static func cleanComparison(
        identity: HistoryRepositoryIdentity
    ) -> HistoryComparison {
        let changed = HistoryChangedEntity(
            id: HistoryEntityID("impeller-body")!,
            fields: [HistoryFieldDelta(
                path: "dimensions.width_mm",
                oldValue: .number(46),
                newValue: .number(48)
            )!]
        )!
        return HistoryComparison(
            identity: identity,
            baseSelector: .commit(baseOID),
            headSelector: .commit(localOID),
            baseOID: baseOID,
            headOID: localOID,
            mergeBases: [baseOID],
            authoredStateChanged: true,
            authored: HistoryEntityDiff(added: [], removed: [], changed: [changed])!,
            derived: .empty,
            artifactChanges: [],
            measurementChanges: []
        )!
    }

    private static func cleanMergePreview(
        identity: HistoryRepositoryIdentity
    ) -> HistoryMergePreview {
        HistoryMergePreview(
            identity: identity,
            oursSelector: .commit(baseOID),
            theirsSelector: .commit(localOID),
            baseCommit: baseOID,
            oursCommit: baseOID,
            theirsCommit: localOID,
            clean: true,
            conflicts: [],
            mergedEntityIDs: [HistoryEntityID("impeller-body")!],
            authoredStateSHA256: authoredDigest,
            invalidatedEntities: ["derived-mesh"],
            requiresRegeneration: true
        )!
    }

    private static func conflictedMergePreview(
        identity: HistoryRepositoryIdentity
    ) -> HistoryMergePreview {
        let conflict = HistoryMergeConflict(
            entityID: HistoryEntityID("impeller-body")!,
            path: "dimensions.width_mm",
            reason: "Both branches changed the authored width.",
            base: .number(46),
            ours: .number(48),
            theirs: .number(52)
        )!
        return HistoryMergePreview(
            identity: identity,
            oursSelector: .commit(localOID),
            theirsSelector: .commit(remoteOID),
            baseCommit: baseOID,
            oursCommit: localOID,
            theirsCommit: remoteOID,
            clean: false,
            conflicts: [conflict],
            mergedEntityIDs: [],
            authoredStateSHA256: nil,
            invalidatedEntities: ["derived-mesh", "fit-measurements"],
            requiresRegeneration: true
        )!
    }

    private static func succeed(
        _ state: inout HistoryState,
        target: HistoryRequestTarget,
        payload: HistoryRequestPayload,
        request: String
    ) {
        let context = context(state: state, target: target, request: request)
        HistoryReducer.reduce(&state, .requestStarted(context))
        HistoryReducer.reduce(&state, .requestSucceeded(context, payload))
    }

    private static func fail(
        _ state: inout HistoryState,
        target: HistoryRequestTarget,
        error: HistoryErrorState,
        request: String
    ) {
        let context = context(state: state, target: target, request: request)
        HistoryReducer.reduce(&state, .requestStarted(context))
        HistoryReducer.reduce(&state, .requestFailed(context, error))
    }

    private static func context(
        state: HistoryState,
        target: HistoryRequestTarget,
        request: String
    ) -> HistoryRequestContext {
        HistoryRequestContext(
            workspaceID: state.workspaceID,
            runID: state.runID!,
            requestID: HistoryRequestID(request)!,
            target: target,
            selectionGeneration: state.selectionGeneration
        )
    }
}

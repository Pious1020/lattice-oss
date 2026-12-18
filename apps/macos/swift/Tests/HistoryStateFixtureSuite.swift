import Foundation

/// Deterministic, state-only proof for local and remote design-history truth.
/// It performs no I/O and needs no provider configuration or credentials.
enum HistoryStateFixtureSuite {
    static func run() {
        let fixture = Fixture()
        verifyEmptyAndLocalHistory(fixture)
        verifyDivergedRemoteHistory(fixture)
        verifyOperationProgressAndCancellation(fixture)
        verifyStaleCompletionAndCloseTruth(fixture)
        verifySelectionScopedCompletions(fixture)
        verifyRuntimeCompletionScopes(fixture)
        verifyMutationReceiptsAndObservedOperations(fixture)
        verifyRepositoryIdentityBinding(fixture)
        verifyMalformedIdentitiesAndBounds(fixture)
        verifyPersistedSelection(fixture)
        verifyBridgeHistoryDecoding(fixture)
        verifyRemoteSyncStampFormatting(fixture)
    }

    private struct Fixture {
        let workspaceID = HistoryWorkspaceID("history-workspace")!
        let otherWorkspaceID = HistoryWorkspaceID("other-workspace")!
        let runID = HistoryRunID("run-history-1")!
        let projectID = HistoryProjectID("prj-history-fixture")!
        let main = HistoryBranchName("main")!
        let alternate = HistoryBranchName("concept/right")!
        let remote = HistoryRemoteName("origin")!
        let baseOID = HistoryOID(String(repeating: "a", count: 64))!
        let localOID = HistoryOID(String(repeating: "b", count: 64))!
        let remoteOID = HistoryOID(String(repeating: "c", count: 64))!
        let digest = HistorySHA256(String(repeating: "d", count: 64))!
        let stateHash = HistoryStateHash("sha256:" + String(repeating: "e", count: 64))!
        let actor = HistoryActor(kind: "person", name: "Fixture author")!
        let entityID = HistoryEntityID("spec-shell")!
        let createdAt = Date(timeIntervalSince1970: 1_735_689_600)

        var identity: HistoryRepositoryIdentity {
            HistoryRepositoryIdentity(
                runID: runID,
                projectID: projectID,
                objectFormat: .sha256
            )
        }

        func request(
            _ rawValue: String,
            target: HistoryRequestTarget,
            workspaceID: HistoryWorkspaceID? = nil,
            selectionGeneration: UInt64 = 0,
            remoteConfigurationGeneration: UInt64 = 0
        ) -> HistoryRequestContext {
            HistoryRequestContext(
                workspaceID: workspaceID ?? self.workspaceID,
                runID: runID,
                requestID: HistoryRequestID(rawValue)!,
                target: target,
                selectionGeneration: selectionGeneration,
                remoteConfigurationGeneration: remoteConfigurationGeneration
            )
        }

        func summary(OID: HistoryOID, parent: HistoryOID?) -> HistoryCommitSummary {
            HistoryCommitSummary(
                OID: OID,
                parents: parent.map { [$0] } ?? [],
                branch: main,
                message: "Deterministic fixture commit",
                committedAt: createdAt,
                sourceRunID: runID,
                sourceGeneration: "ver-history-1",
                sourceStateHash: stateHash,
                authoredStateSHA256: digest,
                operation: "commit",
                actor: actor
            )!
        }

        func log(branch: HistoryBranchName = HistoryBranchName("main")!) -> HistoryCommitLog {
            HistoryCommitLog(
                identity: identity,
                branch: branch,
                commits: [
                    summary(OID: localOID, parent: baseOID),
                    summary(OID: baseOID, parent: nil),
                ]
            )!
        }

        func runningOperation(
            id: HistoryOperationID,
            cancelRequested: Bool = false
        ) -> HistoryDurableOperation {
            let request = HistoryOperationRequest(
                action: .fetch,
                branch: main,
                prune: false,
                expectedRemoteRevision: 1,
                expectedRemoteTip: nil,
                expectedLocalTip: nil
            )!
            return HistoryDurableOperation(
                id: id,
                identity: identity,
                action: .fetch,
                remote: remote,
                request: request,
                state: .running,
                cancelRequested: cancelRequested,
                createdAt: createdAt,
                updatedAt: createdAt,
                result: nil,
                error: nil
            )!
        }
    }

    private static func verifyEmptyAndLocalHistory(_ fixture: Fixture) {
        var state = HistoryState(workspaceID: fixture.workspaceID)
        precondition(state.runID == nil)
        precondition(state.lifecycle == .open)
        precondition(state.selection == .overview)
        precondition(state.overview == .idle)
        precondition(state.operationDetails.isEmpty)

        HistoryReducer.reduce(&state, .activateRun(
            workspaceID: fixture.workspaceID,
            runID: fixture.runID
        ))
        precondition(state.runID == fixture.runID)

        let branches = [
            HistoryBranch(
                name: fixture.main,
                tip: fixture.localOID,
                objectFormat: .sha256
            )!,
            HistoryBranch(
                name: fixture.alternate,
                tip: fixture.remoteOID,
                objectFormat: .sha256
            )!,
        ]
        let overview = HistoryOverview(
            identity: fixture.identity,
            generation: "ver-history-1",
            activeBranch: fixture.main,
            activeCommit: fixture.localOID,
            authoredStateSHA256: fixture.digest,
            SHA256Enabled: true,
            branches: branches
        )!
        let overviewRequest = fixture.request("overview-1", target: .overview)
        HistoryReducer.reduce(&state, .requestStarted(overviewRequest))
        precondition(state.overview == .loading(overviewRequest.requestID))
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(overviewRequest, .overview(overview))
        )
        precondition(state.overview == .loaded(overview))

        let branchList = HistoryBranchList(identity: fixture.identity, branches: branches)!
        let branchesRequest = fixture.request("branches-1", target: .branches)
        HistoryReducer.reduce(&state, .requestStarted(branchesRequest))
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(branchesRequest, .branches(branchList))
        )
        precondition(state.branches == .loaded(branchList))

        let log = fixture.log()
        let logRequest = fixture.request("log-local-1", target: .log(fixture.main))
        HistoryReducer.reduce(&state, .requestStarted(logRequest))
        HistoryReducer.reduce(&state, .requestSucceeded(logRequest, .log(log)))
        precondition(state.log == .loaded(log))
        precondition(log.commits.count == 2)
    }

    private static func verifyDivergedRemoteHistory(_ fixture: Fixture) {
        var state = HistoryState(workspaceID: fixture.workspaceID)
        HistoryReducer.reduce(&state, .activateRun(
            workspaceID: fixture.workspaceID,
            runID: fixture.runID
        ))

        let remoteConfiguration = HistoryRemoteConfiguration(
            name: fixture.remote,
            transport: "file",
            displayLocation: "local Lattice history",
            authentication: "none",
            capability: "available",
            revision: 1,
            lastAttempt: nil,
            lastSuccess: nil
        )!
        let remoteList = HistoryRemoteList(
            identity: fixture.identity,
            remotes: [remoteConfiguration]
        )!
        let remotesRequest = fixture.request("remotes-1", target: .remotes)
        HistoryReducer.reduce(&state, .requestStarted(remotesRequest))
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(remotesRequest, .remotes(remoteList))
        )
        precondition(state.remotes == .loaded(remoteList))

        let diverged = HistoryRemoteBranchStatus(
            remote: fixture.remote,
            branch: fixture.main,
            localTip: fixture.localOID,
            remoteTip: fixture.remoteOID,
            state: .diverged,
            ahead: 1,
            behind: 1,
            objectFormat: .sha256
        )!
        let remoteBranches = HistoryRemoteBranchList(
            identity: fixture.identity,
            remote: fixture.remote,
            branches: [diverged]
        )!
        let remoteRequest = fixture.request(
            "remote-branches-1",
            target: .remoteBranches(fixture.remote)
        )
        HistoryReducer.reduce(&state, .requestStarted(remoteRequest))
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(remoteRequest, .remoteBranches(remoteBranches))
        )
        precondition(state.remoteBranches == .loaded(remoteBranches))
        precondition(diverged.state == .diverged && diverged.ahead == 1 && diverged.behind == 1)

        let baseSelector = HistorySelector.branch(fixture.main)
        let headSelector = HistorySelector.commit(fixture.remoteOID)
        let comparison = HistoryComparison(
            identity: fixture.identity,
            baseSelector: baseSelector,
            headSelector: headSelector,
            baseOID: fixture.localOID,
            headOID: fixture.remoteOID,
            mergeBases: [fixture.baseOID],
            authoredStateChanged: true,
            authored: .empty,
            derived: .empty,
            artifactChanges: [],
            measurementChanges: []
        )!
        let comparisonRequest = fixture.request(
            "comparison-1",
            target: .comparison(base: baseSelector, head: headSelector)
        )
        HistoryReducer.reduce(&state, .requestStarted(comparisonRequest))
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(comparisonRequest, .comparison(comparison))
        )
        precondition(state.comparison == .loaded(comparison))

        let preview = HistoryMergePreview(
            identity: fixture.identity,
            oursSelector: baseSelector,
            theirsSelector: headSelector,
            baseCommit: fixture.baseOID,
            oursCommit: fixture.localOID,
            theirsCommit: fixture.remoteOID,
            clean: true,
            conflicts: [],
            mergedEntityIDs: [fixture.entityID],
            authoredStateSHA256: fixture.digest,
            invalidatedEntities: ["spec-shell:derived-geometry"],
            requiresRegeneration: true
        )!
        let previewRequest = fixture.request(
            "merge-preview-1",
            target: .mergePreview(ours: baseSelector, theirs: headSelector)
        )
        HistoryReducer.reduce(&state, .requestStarted(previewRequest))
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(previewRequest, .mergePreview(preview))
        )
        precondition(state.mergePreview == .loaded(preview))
        precondition(preview.clean && preview.requiresRegeneration)
    }

    private static func verifyOperationProgressAndCancellation(_ fixture: Fixture) {
        var state = HistoryState(workspaceID: fixture.workspaceID)
        HistoryReducer.reduce(&state, .activateRun(
            workspaceID: fixture.workspaceID,
            runID: fixture.runID
        ))
        let operationID = HistoryOperationID("11111111-2222-4333-8444-555555555555")!
        let running = fixture.runningOperation(id: operationID)
        let list = HistoryOperationList(
            identity: fixture.identity,
            operations: [running]
        )!
        let listRequest = fixture.request("operations-1", target: .operations)
        HistoryReducer.reduce(&state, .requestStarted(listRequest))
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(listRequest, .operations(list))
        )
        precondition(state.operations == .loaded(list))
        precondition(state.operationDetails[operationID] == .loaded(running))
        precondition(state.cancellationTruth[operationID] == .idle)

        let cancelRequest = fixture.request(
            "cancel-operation-1",
            target: .cancelOperation(operationID)
        )
        HistoryReducer.reduce(&state, .requestStarted(cancelRequest))
        precondition(
            state.cancellationTruth[operationID] == .requesting(cancelRequest.requestID)
        )
        precondition(running.state == .running, "A local request must not claim cancellation")

        let cancelledError = HistoryErrorState(
            code: .cancelled,
            message: "Remote history operation was cancelled.",
            isRetryable: true
        )!
        let cancelled = HistoryDurableOperation(
            id: operationID,
            identity: fixture.identity,
            action: .fetch,
            remote: fixture.remote,
            request: running.request,
            state: .cancelled,
            cancelRequested: true,
            createdAt: fixture.createdAt,
            updatedAt: fixture.createdAt.addingTimeInterval(1),
            result: nil,
            error: cancelledError
        )!
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(cancelRequest, .operation(cancelled))
        )
        precondition(state.operationDetails[operationID] == .loaded(cancelled))
        precondition(state.cancellationTruth[operationID] == .confirmed)
    }

    private static func verifyStaleCompletionAndCloseTruth(_ fixture: Fixture) {
        var state = HistoryState(workspaceID: fixture.workspaceID)
        HistoryReducer.reduce(&state, .activateRun(
            workspaceID: fixture.workspaceID,
            runID: fixture.runID
        ))
        let oldRequest = fixture.request("log-stale-1", target: .log(fixture.main))
        let latestRequest = fixture.request("log-current-2", target: .log(fixture.main))
        HistoryReducer.reduce(&state, .requestStarted(oldRequest))
        HistoryReducer.reduce(&state, .requestStarted(latestRequest))
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(oldRequest, .log(fixture.log()))
        )
        precondition(state.log == .loading(latestRequest.requestID))

        let wrongWorkspace = fixture.request(
            "log-wrong-workspace",
            target: .log(fixture.main),
            workspaceID: fixture.otherWorkspaceID
        )
        HistoryReducer.reduce(&state, .requestStarted(wrongWorkspace))
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(wrongWorkspace, .log(fixture.log()))
        )
        precondition(state.log == .loading(latestRequest.requestID))

        HistoryReducer.reduce(
            &state,
            .closeRequested(workspaceID: fixture.workspaceID)
        )
        precondition(state.lifecycle == .closeRequested)
        precondition(state.log == .loading(latestRequest.requestID))
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(latestRequest, .log(fixture.log()))
        )
        precondition(state.log == .loading(latestRequest.requestID))
        HistoryReducer.reduce(
            &state,
            .closeConfirmed(workspaceID: fixture.workspaceID)
        )
        precondition(state.lifecycle == .closed)
        precondition(state.log == .closed)
    }

    private static func verifySelectionScopedCompletions(_ fixture: Fixture) {
        var state = HistoryState(workspaceID: fixture.workspaceID)
        HistoryReducer.reduce(&state, .activateRun(
            workspaceID: fixture.workspaceID,
            runID: fixture.runID
        ))
        let request = fixture.request(
            "selection-log-1",
            target: .log(fixture.main),
            selectionGeneration: state.selectionGeneration
        )
        HistoryReducer.reduce(&state, .requestStarted(request))
        precondition(state.log == .loading(request.requestID))

        HistoryReducer.reduce(&state, .select(
            workspaceID: fixture.workspaceID,
            selection: .localBranch(fixture.alternate)
        ))
        precondition(state.selectionGeneration == 1)
        precondition(state.log == .idle)
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(request, .log(fixture.log()))
        )
        precondition(state.log == .idle, "A completion for an older selection became visible")

        let mismatchedRequest = fixture.request(
            "selection-log-mismatch",
            target: .log(fixture.alternate),
            selectionGeneration: state.selectionGeneration
        )
        HistoryReducer.reduce(&state, .requestStarted(mismatchedRequest))
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(mismatchedRequest, .log(fixture.log()))
        )
        guard case let .failed(mismatchError) = state.log else {
            preconditionFailure("A mismatched exact response remained loading")
        }
        precondition(mismatchError.code == .malformedResponse)
        precondition(state.latestRequests[mismatchedRequest.target] == nil)
    }

    private static func verifyRuntimeCompletionScopes(_ fixture: Fixture) {
        var history = HistoryState(workspaceID: fixture.workspaceID)
        HistoryReducer.reduce(&history, .activateRun(
            workspaceID: fixture.workspaceID,
            runID: fixture.runID
        ))
        HistoryReducer.reduce(&history, .select(
            workspaceID: fixture.workspaceID,
            selection: .remoteBranch(
                remote: fixture.remote,
                branch: fixture.main
            )
        ))

        let remoteStatus = HistoryRemoteBranchStatus(
            remote: fixture.remote,
            branch: fixture.main,
            localTip: fixture.localOID,
            remoteTip: fixture.remoteOID,
            state: .diverged,
            ahead: 1,
            behind: 1,
            objectFormat: .sha256
        )!
        let remoteList = HistoryRemoteBranchList(
            identity: fixture.identity,
            remote: fixture.remote,
            branches: [remoteStatus]
        )!
        let remoteRequest = fixture.request(
            "scope-remote-branches",
            target: .remoteBranches(fixture.remote),
            selectionGeneration: history.selectionGeneration
        )
        HistoryReducer.reduce(&history, .requestStarted(remoteRequest))
        HistoryReducer.reduce(
            &history,
            .requestSucceeded(remoteRequest, .remoteBranches(remoteList))
        )

        let workspaceSelection = WorkspaceSelection.design
        let workspaceGeneration: UInt64 = 41
        let restoreScope = HistoryRestoreProjectionScope(
            history: history,
            workspaceSelection: workspaceSelection,
            workspaceSelectionGeneration: workspaceGeneration
        )!
        precondition(
            restoreScope.historySelectionGeneration
                != restoreScope.workspaceSelectionGeneration,
            "The fixture must keep workspace and history generations independent"
        )
        precondition(restoreScope.matches(
            history: history,
            workspaceSelection: workspaceSelection,
            workspaceSelectionGeneration: workspaceGeneration
        ))
        precondition(
            restoreScope.historySelectionGeneration == history.selectionGeneration
        )

        let terminalScope = HistoryTerminalRemoteRefreshScope(
            history: history,
            remote: fixture.remote
        )!
        precondition(terminalScope.repositoryIsCurrent(history))
        precondition(terminalScope.remoteBranchContextIsCurrent(history))
        precondition(terminalScope.remoteListContextIsCurrent(history))

        var newerSelection = history
        HistoryReducer.reduce(&newerSelection, .select(
            workspaceID: fixture.workspaceID,
            selection: .commit(fixture.localOID)
        ))
        precondition(terminalScope.repositoryIsCurrent(newerSelection))
        precondition(
            !terminalScope.remoteBranchContextIsCurrent(newerSelection),
            "A terminal operation must not refresh an older branch selection"
        )
        precondition(!restoreScope.matches(
            history: newerSelection,
            workspaceSelection: workspaceSelection,
            workspaceSelectionGeneration: workspaceGeneration
        ))
        precondition(!restoreScope.matches(
            history: history,
            workspaceSelection: workspaceSelection,
            workspaceSelectionGeneration: workspaceGeneration &+ 1
        ))
        precondition(!restoreScope.matches(
            history: history,
            workspaceSelection: .version("newer-workspace-version"),
            workspaceSelectionGeneration: workspaceGeneration
        ))

        var newerBranchRequest = history
        let mirror = HistoryRemoteName("mirror")!
        let mirrorRequest = fixture.request(
            "scope-newer-remote-branches",
            target: .remoteBranches(mirror),
            selectionGeneration: newerBranchRequest.selectionGeneration
        )
        HistoryReducer.reduce(&newerBranchRequest, .requestStarted(mirrorRequest))
        precondition(
            !terminalScope.remoteBranchContextIsCurrent(newerBranchRequest),
            "A terminal refresh must not replace a newer branch-status request"
        )
        let scopeWhileBranchRequestIsLoading = HistoryTerminalRemoteRefreshScope(
            history: newerBranchRequest,
            remote: fixture.remote
        )!
        precondition(
            !scopeWhileBranchRequestIsLoading.remoteBranchContextIsCurrent(
                newerBranchRequest
            ),
            "A terminal refresh must preserve an in-flight inspection of another remote"
        )

        var sameRemoteBranchRace = history
        let staleSameRemoteRequest = fixture.request(
            "scope-stale-same-remote",
            target: .remoteBranches(fixture.remote),
            selectionGeneration: sameRemoteBranchRace.selectionGeneration
        )
        HistoryReducer.reduce(
            &sameRemoteBranchRace,
            .requestStarted(staleSameRemoteRequest)
        )
        let scopeWhileSameRemoteIsLoading = HistoryTerminalRemoteRefreshScope(
            history: sameRemoteBranchRace,
            remote: fixture.remote
        )!
        precondition(
            scopeWhileSameRemoteIsLoading.remoteBranchContextIsCurrent(
                sameRemoteBranchRace
            ),
            "A post-terminal read must supersede a stale-capable read of the same remote"
        )
        let postTerminalBranchRequest = fixture.request(
            "scope-post-terminal-same-remote",
            target: .remoteBranches(fixture.remote),
            selectionGeneration: sameRemoteBranchRace.selectionGeneration
        )
        HistoryReducer.reduce(
            &sameRemoteBranchRace,
            .requestStarted(postTerminalBranchRequest)
        )
        HistoryReducer.reduce(
            &sameRemoteBranchRace,
            .requestSucceeded(staleSameRemoteRequest, .remoteBranches(remoteList))
        )
        precondition(
            sameRemoteBranchRace.remoteBranches
                == .loading(postTerminalBranchRequest.requestID),
            "A pre-terminal same-remote response must not replace its sequenced refresh"
        )

        var remoteConfigurationRace = history
        let staleRemotesRequest = fixture.request(
            "scope-stale-remotes",
            target: .remotes,
            remoteConfigurationGeneration:
                remoteConfigurationRace.remoteConfigurationGeneration
        )
        HistoryReducer.reduce(
            &remoteConfigurationRace,
            .requestStarted(staleRemotesRequest)
        )
        let scopeWhileRemoteListIsLoading = HistoryTerminalRemoteRefreshScope(
            history: remoteConfigurationRace,
            remote: fixture.remote
        )!
        precondition(
            scopeWhileRemoteListIsLoading.remoteListContextIsCurrent(
                remoteConfigurationRace
            ),
            "A post-terminal list must supersede a stale-capable list already in flight"
        )
        let postTerminalRemotesRequest = fixture.request(
            "scope-post-terminal-remotes",
            target: .remotes,
            remoteConfigurationGeneration:
                remoteConfigurationRace.remoteConfigurationGeneration
        )
        HistoryReducer.reduce(
            &remoteConfigurationRace,
            .requestStarted(postTerminalRemotesRequest)
        )
        let staleRemoteList = HistoryRemoteList(
            identity: fixture.identity,
            remotes: []
        )!
        HistoryReducer.reduce(
            &remoteConfigurationRace,
            .requestSucceeded(staleRemotesRequest, .remotes(staleRemoteList))
        )
        precondition(
            remoteConfigurationRace.remotes
                == .loading(postTerminalRemotesRequest.requestID),
            "A pre-terminal remote list must not replace its sequenced refresh"
        )
        let configureRequest = fixture.request(
            "scope-configure-remote",
            target: .configureRemote(fixture.remote),
            remoteConfigurationGeneration:
                remoteConfigurationRace.remoteConfigurationGeneration
        )
        HistoryReducer.reduce(
            &remoteConfigurationRace,
            .requestStarted(configureRequest)
        )
        precondition(remoteConfigurationRace.remoteConfigurationGeneration == 1)
        precondition(
            remoteConfigurationRace.latestRequests[.remotes] == nil,
            "A configuration mutation must retire an older remote-list response"
        )
        precondition(
            remoteConfigurationRace.remotes != .loaded(staleRemoteList),
            "A pre-configuration list response must not overwrite newer truth"
        )
        precondition(
            !terminalScope.remoteListContextIsCurrent(remoteConfigurationRace),
            "A terminal scope must not cross a configuration generation"
        )

        var remoteRemovalRace = history
        let staleRemovedRemoteRequest = fixture.request(
            "scope-stale-removed-remote",
            target: .remoteBranches(fixture.remote),
            selectionGeneration: remoteRemovalRace.selectionGeneration,
            remoteConfigurationGeneration:
                remoteRemovalRace.remoteConfigurationGeneration
        )
        HistoryReducer.reduce(
            &remoteRemovalRace,
            .requestStarted(staleRemovedRemoteRequest)
        )
        let removeRequest = fixture.request(
            "scope-remove-remote",
            target: .removeRemote(fixture.remote),
            remoteConfigurationGeneration:
                remoteRemovalRace.remoteConfigurationGeneration
        )
        HistoryReducer.reduce(&remoteRemovalRace, .requestStarted(removeRequest))
        precondition(remoteRemovalRace.remoteBranches == .idle)
        precondition(
            remoteRemovalRace.latestRequests[staleRemovedRemoteRequest.target] == nil
        )
        HistoryReducer.reduce(
            &remoteRemovalRace,
            .requestSucceeded(
                staleRemovedRemoteRequest,
                .remoteBranches(remoteList)
            )
        )
        precondition(
            remoteRemovalRace.remoteBranches == .idle,
            "A branch response admitted before remote removal must stay retired"
        )
        let removalReceipt = HistoryRemoteRemovalReceipt(
            identity: fixture.identity,
            remote: fixture.remote
        )
        HistoryReducer.reduce(
            &remoteRemovalRace,
            .requestSucceeded(
                removeRequest,
                .mutation(.remoteRemoved(removalReceipt))
            )
        )
        precondition(remoteRemovalRace.selection == .overview)

        var remoteReconfiguration = history
        let reconfigureRequest = fixture.request(
            "scope-reconfigure-remote",
            target: .configureRemote(fixture.remote),
            remoteConfigurationGeneration:
                remoteReconfiguration.remoteConfigurationGeneration
        )
        HistoryReducer.reduce(
            &remoteReconfiguration,
            .requestStarted(reconfigureRequest)
        )
        precondition(
            remoteReconfiguration.remoteBranches == .idle,
            "Reconfiguration must clear tracking truth from the previous location"
        )

        var newerRun = history
        HistoryReducer.reduce(&newerRun, .activateRun(
            workspaceID: fixture.workspaceID,
            runID: HistoryRunID("run-history-2")!
        ))
        precondition(!terminalScope.repositoryIsCurrent(newerRun))
    }

    private static func verifyMutationReceiptsAndObservedOperations(_ fixture: Fixture) {
        var state = HistoryState(workspaceID: fixture.workspaceID)
        HistoryReducer.reduce(&state, .activateRun(
            workspaceID: fixture.workspaceID,
            runID: fixture.runID
        ))
        let initialBranches = HistoryBranchList(
            identity: fixture.identity,
            branches: [HistoryBranch(
                name: fixture.main,
                tip: fixture.localOID,
                objectFormat: .sha256
            )!]
        )!
        let branchesRequest = fixture.request("mutation-branches", target: .branches)
        HistoryReducer.reduce(&state, .requestStarted(branchesRequest))
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(branchesRequest, .branches(initialBranches))
        )

        let createRequest = fixture.request(
            "create-branch-1",
            target: .createBranch(name: fixture.alternate, fromCommit: fixture.localOID),
            selectionGeneration: state.selectionGeneration
        )
        let createdBranch = HistoryBranch(
            name: fixture.alternate,
            tip: fixture.localOID,
            objectFormat: .sha256
        )!
        let branchReceipt = HistoryBranchReceipt(
            identity: fixture.identity,
            branch: createdBranch
        )!
        HistoryReducer.reduce(&state, .requestStarted(createRequest))
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(
                createRequest,
                .mutation(.branchCreated(branchReceipt))
            )
        )
        precondition(state.mutation == .loaded(.branchCreated(branchReceipt)))
        guard case let .loaded(branches) = state.branches else {
            preconditionFailure("Branch mutation did not preserve the loaded branch list")
        }
        precondition(branches.branches.map(\.name).contains(fixture.alternate))

        let operationID = HistoryOperationID("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee")!
        let operation = fixture.runningOperation(id: operationID)
        let operationRequest = fixture.request(
            "start-fetch-1",
            target: .startRemoteOperation(
                action: .fetch,
                remote: fixture.remote,
                request: operation.request
            ),
            selectionGeneration: state.selectionGeneration
        )
        HistoryReducer.reduce(&state, .requestStarted(operationRequest))
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(
                operationRequest,
                .mutation(.operationAccepted(operation))
            )
        )
        precondition(state.operationDetails[operationID] == .loaded(operation))

        let cancelRequested = fixture.runningOperation(
            id: operationID,
            cancelRequested: true
        )
        HistoryReducer.reduce(&state, .operationObserved(
            workspaceID: fixture.workspaceID,
            runID: fixture.runID,
            operation: cancelRequested
        ))
        precondition(state.operationDetails[operationID] == .loaded(cancelRequested))
        precondition(state.cancellationTruth[operationID] == .requested)

        let terminalError = HistoryErrorState(
            code: .cancelled,
            message: "Remote history operation was cancelled.",
            isRetryable: true
        )!
        let terminal = HistoryDurableOperation(
            id: operationID,
            identity: fixture.identity,
            action: .fetch,
            remote: fixture.remote,
            request: operation.request,
            state: .cancelled,
            cancelRequested: true,
            createdAt: fixture.createdAt,
            updatedAt: fixture.createdAt.addingTimeInterval(2),
            result: nil,
            error: terminalError
        )!
        HistoryReducer.reduce(&state, .operationObserved(
            workspaceID: fixture.workspaceID,
            runID: fixture.runID,
            operation: terminal
        ))
        HistoryReducer.reduce(&state, .operationObserved(
            workspaceID: fixture.workspaceID,
            runID: fixture.runID,
            operation: operation
        ))
        precondition(
            state.operationDetails[operationID] == .loaded(terminal),
            "A stale operation snapshot regressed a terminal operation"
        )

        let staleList = HistoryOperationList(
            identity: fixture.identity,
            operations: [operation]
        )!
        let listRequest = fixture.request(
            "stale-operation-list",
            target: .operations
        )
        HistoryReducer.reduce(&state, .requestStarted(listRequest))
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(listRequest, .operations(staleList))
        )
        precondition(state.operationDetails[operationID] == .loaded(terminal))
    }

    private static func verifyRepositoryIdentityBinding(_ fixture: Fixture) {
        var state = HistoryState(workspaceID: fixture.workspaceID)
        HistoryReducer.reduce(&state, .activateRun(
            workspaceID: fixture.workspaceID,
            runID: fixture.runID
        ))
        let overview = HistoryOverview(
            identity: fixture.identity,
            generation: "ver-history-1",
            activeBranch: fixture.main,
            activeCommit: fixture.localOID,
            authoredStateSHA256: fixture.digest,
            SHA256Enabled: true,
            branches: [HistoryBranch(
                name: fixture.main,
                tip: fixture.localOID,
                objectFormat: .sha256
            )!]
        )!
        let overviewRequest = fixture.request("identity-overview", target: .overview)
        HistoryReducer.reduce(&state, .requestStarted(overviewRequest))
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(overviewRequest, .overview(overview))
        )
        precondition(state.repositoryIdentity == fixture.identity)

        let otherIdentity = HistoryRepositoryIdentity(
            runID: fixture.runID,
            projectID: HistoryProjectID("prj-other-history")!,
            objectFormat: .sha256
        )
        let mismatched = HistoryRemoteList(identity: otherIdentity, remotes: [])!
        let request = fixture.request("identity-remotes", target: .remotes)
        HistoryReducer.reduce(&state, .requestStarted(request))
        HistoryReducer.reduce(
            &state,
            .requestSucceeded(request, .remotes(mismatched))
        )
        guard case let .failed(error) = state.remotes else {
            preconditionFailure("A mismatched repository identity remained loading")
        }
        precondition(error.code == .invalidIdentity)
        precondition(state.latestRequests[request.target] == nil)
        precondition(state.repositoryIdentity == fixture.identity)
    }

    private static func verifyMalformedIdentitiesAndBounds(_ fixture: Fixture) {
        precondition(HistoryRunID("../run") == nil)
        precondition(HistoryRunID("run/other") == nil)
        precondition(HistoryBranchName("../main") == nil)
        precondition(HistoryBranchName("Main") == nil)
        precondition(HistoryBranchName("main//topic") == nil)
        precondition(HistoryBranchName(String(repeating: "a", count: 64)) == nil)
        precondition(HistoryRemoteName("Origin") == nil)
        precondition(HistoryRemoteName("1origin") == nil)
        precondition(HistoryRemoteName(String(repeating: "o", count: 33)) == nil)
        precondition(HistoryOID("HEAD") == nil)
        precondition(HistoryOID(String(repeating: "A", count: 64)) == nil)
        precondition(HistoryOID(String(repeating: "a", count: 40), objectFormat: .sha256) == nil)
        precondition(
            HistoryStateHash("sha256:" + String(repeating: "a", count: 64))?.rawValue
                == "sha256:" + String(repeating: "a", count: 64)
        )
        precondition(HistoryStateHash(String(repeating: "a", count: 64)) == nil)
        precondition(HistoryStateHash("sha1:" + String(repeating: "a", count: 64)) == nil)
        precondition(HistoryOperationID("NOT-A-UUID") == nil)

        let tooManyBranches = (0 ... HistoryLimits.maximumBranches).map { index in
            HistoryBranch(
                name: HistoryBranchName("branch-\(index)")!,
                tip: fixture.localOID,
                objectFormat: .sha256
            )!
        }
        precondition(
            HistoryBranchList(identity: fixture.identity, branches: tooManyBranches) == nil
        )
    }

    private static func verifyPersistedSelection(_ fixture: Fixture) {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        let decoder = JSONDecoder()

        let selection = HistoryPersistedSelection.remoteBranch(
            remote: fixture.remote,
            branch: fixture.alternate
        )
        let data = try! encoder.encode(selection)
        precondition(try! decoder.decode(HistoryPersistedSelection.self, from: data) == selection)
        let JSON = String(decoding: data, as: UTF8.self)
        precondition(!JSON.contains("url"))
        precondition(!JSON.contains("credential"))
        precondition(!JSON.contains("authentication"))

        let comparison = HistoryPersistedSelection.comparison(
            base: .branch(fixture.main),
            head: .commit(fixture.remoteOID)
        )
        let comparisonData = try! encoder.encode(comparison)
        precondition(
            try! decoder.decode(HistoryPersistedSelection.self, from: comparisonData)
                == comparison
        )

        let restoration = HistoryRestorationState(selection: selection)
        let restorationData = try! encoder.encode(restoration)
        precondition(
            try! decoder.decode(
                HistoryRestorationState.self,
                from: restorationData
            ) == restoration
        )
        let restorationJSON = String(decoding: restorationData, as: UTF8.self)
        precondition(!restorationJSON.contains("url"))
        precondition(!restorationJSON.contains("credential"))
        precondition(!restorationJSON.contains("authentication"))

        let injectedRestorationSecret = Data(
            #"{"selection":{"kind":"overview"},"url":"https://user:secret@example.invalid/repository"}"#.utf8
        )
        precondition(decodeRestorationFails(injectedRestorationSecret, decoder: decoder))

        let injectedSecret = Data(
            #"{"kind":"remote_branch","remote":"origin","branch":"main","url":"https://user:secret@example.invalid/repository"}"#.utf8
        )
        precondition(decodeSelectionFails(injectedSecret, decoder: decoder))

        let oversizedBranch = String(repeating: "a", count: 64)
        let malformedIdentity = Data(
            "{\"kind\":\"local_branch\",\"branch\":\"\(oversizedBranch)\"}".utf8
        )
        precondition(decodeSelectionFails(malformedIdentity, decoder: decoder))
    }

    private static func decodeSelectionFails(
        _ data: Data,
        decoder: JSONDecoder
    ) -> Bool {
        do {
            _ = try decoder.decode(HistoryPersistedSelection.self, from: data)
            return false
        } catch {
            return true
        }
    }

    private static func decodeRestorationFails(
        _ data: Data,
        decoder: JSONDecoder
    ) -> Bool {
        do {
            _ = try decoder.decode(HistoryRestorationState.self, from: data)
            return false
        } catch {
            return true
        }
    }

    private static func verifyBridgeHistoryDecoding(_ fixture: Fixture) {
        let oid = String(repeating: "a", count: 64)
        let digest = String(repeating: "b", count: 64)
        let overview = JSONValue.object([
            "run_id": .string(fixture.runID.rawValue),
            "project": .string(fixture.projectID.rawValue),
            "object_format": .string("sha256"),
            "generation": .string("ver-history-1"),
            "active_branch": .string("main"),
            "active_commit": .string(oid),
            "authored_state_sha256": .string(digest),
            "sha256_enabled": .bool(true),
            "branches": .array([.object([
                "name": .string("main"),
                "tip": .string(oid),
            ])]),
        ])
        var decodedOperation: HistoryDurableOperation?
        switch BridgeHistoryDecoder.result(
            runID: fixture.runID.rawValue,
            resultType: "overview",
            value: overview
        ) {
        case let .success(.overview(value)):
            precondition(value.identity == fixture.identity)
        default:
            preconditionFailure("valid history overview did not decode")
        }

        let historicalSourceRunID = "historical-source-run"
        func restoreAcceptanceValue(
            contextRun: JSONValue?,
            sourceRun: JSONValue?,
            restoredRun: String = "run-restored-1"
        ) -> JSONValue {
            var fields: [String: JSONValue] = [
                "identity": .object([
                    "run_id": .string(fixture.runID.rawValue),
                    "project": .string(fixture.projectID.rawValue),
                    "object_format": .string("sha256"),
                ]),
                "run_id": .string(restoredRun),
                "source_commit": .string(oid),
                "branch": .string("main"),
                "requires_regeneration": .bool(true),
            ]
            fields["context_run"] = contextRun
            fields["source_run"] = sourceRun
            return .object(fields)
        }

        let validRestoreAcceptance = restoreAcceptanceValue(
            contextRun: .string(fixture.runID.rawValue),
            sourceRun: .string(historicalSourceRunID)
        )
        let restoreEnvelope = RawBridgeEventEnvelope(
            version: 3,
            workspaceID: fixture.workspaceID.rawValue,
            requestID: "history-restore",
            type: "history_result",
            payload: .object([
                "run_id": .string("run-restored-1"),
                "result_type": .string("restore_accepted"),
                "result": validRestoreAcceptance,
            ])
        ).typed()
        if case let .historyResult(contextRunID, .mutation(.restoreAccepted(receipt))) = restoreEnvelope.event {
            precondition(contextRunID == fixture.runID.rawValue)
            precondition(receipt.sourceIdentity == fixture.identity)
            precondition(receipt.commitSourceRunID.rawValue == historicalSourceRunID)
            precondition(receipt.restoredRunID.rawValue == "run-restored-1")
        } else {
            preconditionFailure("restore acceptance did not preserve context/source correlation")
        }

        let invalidRestoreAcceptances: [(String, JSONValue)] = [
            (
                "mismatched context run",
                restoreAcceptanceValue(
                    contextRun: .string("other-context-run"),
                    sourceRun: .string(historicalSourceRunID)
                )
            ),
            (
                "malformed context run",
                restoreAcceptanceValue(
                    contextRun: .string("bad/context"),
                    sourceRun: .string(historicalSourceRunID)
                )
            ),
            (
                "missing context run",
                restoreAcceptanceValue(
                    contextRun: nil,
                    sourceRun: .string(historicalSourceRunID)
                )
            ),
            (
                "malformed source run",
                restoreAcceptanceValue(
                    contextRun: .string(fixture.runID.rawValue),
                    sourceRun: .string("bad/source")
                )
            ),
            (
                "missing source run",
                restoreAcceptanceValue(
                    contextRun: .string(fixture.runID.rawValue),
                    sourceRun: nil
                )
            ),
            (
                "restored run aliases context",
                restoreAcceptanceValue(
                    contextRun: .string(fixture.runID.rawValue),
                    sourceRun: .string(historicalSourceRunID),
                    restoredRun: fixture.runID.rawValue
                )
            ),
            (
                "restored run aliases historical source",
                restoreAcceptanceValue(
                    contextRun: .string(fixture.runID.rawValue),
                    sourceRun: .string(historicalSourceRunID),
                    restoredRun: historicalSourceRunID
                )
            ),
        ]
        for (label, value) in invalidRestoreAcceptances {
            switch BridgeHistoryDecoder.result(
                runID: fixture.runID.rawValue,
                resultType: "restore_accepted",
                value: value
            ) {
            case let .failure(error):
                precondition(
                    error.code == .malformedResponse,
                    "\(label) returned the wrong typed error"
                )
            default:
                preconditionFailure("\(label) crossed the Swift history boundary")
            }
        }

        let operationID = "00000000-0000-0000-0000-000000000001"
        let identity = JSONValue.object([
            "run_id": .string(fixture.runID.rawValue),
            "project": .string(fixture.projectID.rawValue),
            "object_format": .string("sha256"),
        ])
        let operation = JSONValue.object([
            "identity": identity,
            "run_id": .string(fixture.runID.rawValue),
            "project_id": .string(fixture.projectID.rawValue),
            "id": .string(operationID),
            "action": .string("fetch"),
            "remote": .string("origin"),
            "request": .object([
                "branch": .null,
                "prune": .bool(true),
                "expected_remote_revision": .unsignedInteger(1),
                "expected_remote_tip": .null,
                "expected_local_tip": .null,
            ]),
            "state": .string("queued"),
            "cancel_requested": .bool(false),
            "created_at": .string("2026-01-01T00:00:00Z"),
            "updated_at": .string("2026-01-01T00:00:00Z"),
            "result": .null,
            "error": .null,
        ])
        switch BridgeHistoryDecoder.result(
            runID: fixture.runID.rawValue,
            resultType: "operation",
            value: operation
        ) {
        case let .success(.operation(value)):
            decodedOperation = value
            precondition(value.id.rawValue == operationID)
            precondition(value.request.expectedRemoteRevision == 1)
        default:
            preconditionFailure("valid history operation did not decode")
        }

        let observedEnvelope = RawBridgeEventEnvelope(
            version: 3,
            workspaceID: fixture.workspaceID.rawValue,
            requestID: "history-observation",
            type: "history_operation_observed",
            payload: .object([
                "run_id": .string(fixture.runID.rawValue),
                "operation_id": .string(operationID),
                "terminal": .bool(false),
                "operation": operation,
            ])
        ).typed()
        if case let .historyOperationObserved(_, observedID, terminal, observed) = observedEnvelope.event {
            precondition(observedID == operationID)
            precondition(!terminal)
            precondition(observed.id.rawValue == operationID)
        } else {
            preconditionFailure("Rust-shaped history operation observation did not decode")
        }

        let outerMismatch = RawBridgeEventEnvelope(
            version: 3,
            workspaceID: fixture.workspaceID.rawValue,
            requestID: "history-observation-mismatch",
            type: "history_operation_observed",
            payload: .object([
                "run_id": .string(fixture.runID.rawValue),
                "operation_id": .string("00000000-0000-0000-0000-000000000002"),
                "terminal": .bool(false),
                "operation": operation,
            ])
        ).typed()
        if case .historyObservationFailed = outerMismatch.event {} else {
            preconditionFailure("outer and nested operation IDs were not correlated")
        }

        var nestedResultMismatch = operation.objectValue!
        nestedResultMismatch["state"] = .string("succeeded")
        nestedResultMismatch["result"] = .object([
            "operation_id": .string("00000000-0000-0000-0000-000000000002"),
            "action": .string("push"),
            "remote": .string("mirror"),
            "branches": .array([]),
            "updated_tracking_refs": .array([]),
            "pruned_tracking_refs": .array([]),
        ])
        nestedResultMismatch["error"] = .null
        let nestedMismatch = RawBridgeEventEnvelope(
            version: 3,
            workspaceID: fixture.workspaceID.rawValue,
            requestID: "history-nested-result-mismatch",
            type: "history_operation_observed",
            payload: .object([
                "run_id": .string(fixture.runID.rawValue),
                "operation_id": .string(operationID),
                "terminal": .bool(true),
                "operation": .object(nestedResultMismatch),
            ])
        ).typed()
        if case .historyObservationFailed = nestedMismatch.event {} else {
            preconditionFailure("nested operation result identity was not validated")
        }

        let remotes = JSONValue.object([
            "identity": identity,
            "remotes": .array([.object([
                "name": .string("origin"),
                "transport": .string("file"),
                "display_url": .string("local Lattice history · repository.git"),
                "authentication": .string("none"),
                "capability": .string("available"),
                "revision": .unsignedInteger(1),
                "last_attempt": .null,
                "last_success": .null,
            ])]),
        ])
        switch BridgeHistoryDecoder.result(
            runID: fixture.runID.rawValue,
            resultType: "remotes",
            value: remotes
        ) {
        case let .success(.remotes(value)):
            precondition(value.remotes.count == 1)
            precondition(value.remotes[0].lastAttempt == nil)
            precondition(value.remotes[0].lastSuccess == nil)
        default:
            preconditionFailure("Rust-shaped remote list with null sync stamps did not decode")
        }

        var state = HistoryState(workspaceID: fixture.workspaceID)
        HistoryReducer.reduce(&state, .activateRun(
            workspaceID: fixture.workspaceID,
            runID: fixture.runID
        ))
        if let decodedOperation {
            HistoryReducer.reduce(
                &state,
                .operationObserved(
                    workspaceID: fixture.workspaceID,
                    runID: fixture.runID,
                    operation: decodedOperation
                )
            )
            if case let .loaded(value) = state.operationDetails[decodedOperation.id] {
                precondition(value.id == decodedOperation.id)
            } else {
                preconditionFailure("valid history operation observation was not applied")
            }
        }
        let request = fixture.request("bridge-request", target: .overview)
        HistoryReducer.reduce(&state, .requestStarted(request))
        HistoryReducer.reduce(&state, .requestFailed(
            request,
            HistoryErrorState(code: .malformedResponse, message: "Malformed response", isRetryable: true)!
        ))
        if case let .failed(error) = state.overview {
            precondition(error.code == .malformedResponse)
        } else {
            preconditionFailure("malformed correlated history result did not clear loading state")
        }
        let stale = fixture.request("bridge-stale", target: .overview)
        let current = fixture.request("bridge-current", target: .overview)
        HistoryReducer.reduce(&state, .requestStarted(stale))
        HistoryReducer.reduce(&state, .requestStarted(current))
        HistoryReducer.reduce(&state, .requestFailed(
            stale,
            HistoryErrorState(code: .requestUnavailable, message: "stale", isRetryable: true)!
        ))
        if case .loading(let requestID) = state.overview {
            precondition(requestID == current.requestID)
        } else {
            preconditionFailure("stale history request changed current loading state")
        }
    }

    private static func verifyRemoteSyncStampFormatting(_ fixture: Fixture) {
        precondition(HistoryRemoteSyncStampText.format(nil) == "Never")
        let operationID = HistoryOperationID(
            "12345678-1234-4234-8234-123456789abc"
        )!
        let failed = HistoryRemoteSyncStamp(
            operationID: operationID,
            action: .fetch,
            at: fixture.createdAt,
            result: .failed(.authenticationRequired),
            branchCount: 2
        )!
        let formatted = HistoryRemoteSyncStampText.format(failed)
        precondition(
            formatted
                == "Fetch failed (authentication required) · 2 branches"
                    + " · 2025-01-01T00:00:00Z"
                    + " · operation 12345678-1234-4234-8234-123456789abc"
        )
        precondition(
            formatted.utf8.count <= HistoryRemoteSyncStampText.maximumUTF8Count
        )

        let succeeded = HistoryRemoteSyncStamp(
            operationID: operationID,
            action: .push,
            at: fixture.createdAt,
            result: .succeeded,
            branchCount: 1
        )!
        precondition(
            HistoryRemoteSyncStampText.format(succeeded).contains(
                "Push succeeded · 1 branch"
            )
        )
        precondition(
            HistoryRemoteConfiguration(
                name: fixture.remote,
                transport: "file",
                displayLocation: "local Lattice history",
                authentication: "none",
                capability: "available",
                revision: 1,
                lastAttempt: failed,
                lastSuccess: failed
            ) == nil,
            "A failed attempt must not cross the model boundary as last success"
        )
    }
}

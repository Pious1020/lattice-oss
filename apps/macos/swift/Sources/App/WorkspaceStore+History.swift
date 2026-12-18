import Foundation

struct HistoryTerminalRemoteRefreshScope: Equatable, Sendable {
    let workspaceID: HistoryWorkspaceID
    let runID: HistoryRunID
    let selection: HistoryPersistedSelection
    let selectionGeneration: UInt64
    let remoteBranches: HistoryLoadState<HistoryRemoteBranchList>
    let remotes: HistoryLoadState<HistoryRemoteList>
    let remoteConfigurationGeneration: UInt64
    let remote: HistoryRemoteName
    let refreshesRemoteBranches: Bool
    let refreshesRemotes: Bool

    init?(history: HistoryState, remote: HistoryRemoteName) {
        guard history.lifecycle == .open, let runID = history.runID else {
            return nil
        }
        workspaceID = history.workspaceID
        self.runID = runID
        selection = history.selection
        selectionGeneration = history.selectionGeneration
        remoteBranches = history.remoteBranches
        remotes = history.remotes
        remoteConfigurationGeneration = history.remoteConfigurationGeneration
        self.remote = remote
        refreshesRemoteBranches = {
            if case .loading = history.remoteBranches {
                // A read for this same remote admitted before terminal truth
                // may return a pre-operation snapshot. Supersede it with the
                // sequenced post-terminal read. A different remote belongs to
                // the person's newer inspection and remains untouched.
                return history.latestRequests.keys.contains {
                    if case let .remoteBranches(loadingRemote) = $0 {
                        return loadingRemote == remote
                    }
                    return false
                }
            }
            if case let .remoteBranch(selectedRemote, _) = history.selection,
               selectedRemote == remote
            {
                return true
            }
            if case let .loaded(list) = history.remoteBranches {
                return list.remote == remote
            }
            return false
        }()
        // A list already in flight was admitted before terminal observation
        // and can carry stale sync stamps. The exact-state guard below lets a
        // genuinely later read win, while this captured read is superseded.
        refreshesRemotes = true
    }

    func repositoryIsCurrent(_ history: HistoryState) -> Bool {
        history.lifecycle == .open
            && history.workspaceID == workspaceID
            && history.runID == runID
    }

    func remoteBranchContextIsCurrent(_ history: HistoryState) -> Bool {
        refreshesRemoteBranches
            && repositoryIsCurrent(history)
            && history.selection == selection
            && history.selectionGeneration == selectionGeneration
            && history.remoteBranches == remoteBranches
    }

    func remoteListContextIsCurrent(_ history: HistoryState) -> Bool {
        refreshesRemotes
            && repositoryIsCurrent(history)
            && history.remoteConfigurationGeneration
                == remoteConfigurationGeneration
            && history.remotes == remotes
    }
}

extension WorkspaceStore {
    var historyViewActions: HistoryViewActions {
        HistoryViewActions(
            openWorkspace: { [weak self] in self?.openHistoryWorkspace() },
            refresh: { [weak self] in
                self?.perform { await $0.refreshHistory() }
            },
            select: { [weak self] selection in
                self?.selectHistory(selection)
            },
            selectBranch: { [weak self] branch in
                guard let self else { return }
                self.selectHistory(.localBranch(branch))
                let generation = self.history.selectionGeneration
                self.perform {
                    await $0.loadHistoryLog(
                        branch: branch,
                        selectionGeneration: generation
                    )
                }
            },
            selectCommit: { [weak self] commit in
                guard let self else { return }
                self.selectHistory(.commit(commit))
                let generation = self.history.selectionGeneration
                self.perform {
                    await $0.loadHistoryCommit(
                        commit,
                        selectionGeneration: generation
                    )
                }
            },
            createBranch: { [weak self] branch, commit in
                guard let self else { return }
                let generation = self.history.selectionGeneration
                self.perform {
                    await $0.createHistoryBranch(
                        branch,
                        from: commit,
                        selectionGeneration: generation
                    )
                }
            },
            compare: { [weak self] base, head in
                guard let self else { return }
                self.selectHistory(.comparison(base: base, head: head))
                let generation = self.history.selectionGeneration
                self.perform {
                    await $0.compareHistory(
                        base: base,
                        head: head,
                        selectionGeneration: generation
                    )
                }
            },
            previewMerge: { [weak self] ours, theirs in
                guard let self else { return }
                let generation = self.history.selectionGeneration
                self.perform {
                    await $0.previewHistoryMerge(
                        ours: ours,
                        theirs: theirs,
                        selectionGeneration: generation
                    )
                }
            },
            restore: { [weak self] commit, branch in
                guard let self else { return }
                let generation = self.history.selectionGeneration
                self.perform {
                    await $0.restoreHistory(
                        commit: commit,
                        branch: branch,
                        selectionGeneration: generation
                    )
                }
            },
            listRemoteBranches: { [weak self] remote in
                guard let self else { return }
                let generation = self.history.selectionGeneration
                self.perform {
                    await $0.loadRemoteBranches(
                        remote: remote,
                        selectionGeneration: generation
                    )
                }
            },
            configureRemote: {
                [weak self] name, location, expectedRevision in
                self?.perform {
                    await $0.configureHistoryRemote(
                        name: name,
                        location: location,
                        expectedRevision: expectedRevision
                    )
                }
            },
            removeRemote: { [weak self] name, expectedRevision in
                self?.perform {
                    await $0.removeHistoryRemote(
                        name: name,
                        expectedRevision: expectedRevision
                    )
                }
            },
            createLocalBranch: {
                [weak self] remote, remoteBranch, localBranch, expectedRemoteTip in
                guard let self else { return }
                let generation = self.history.selectionGeneration
                self.perform {
                    await $0.createLocalHistoryBranch(
                        remote: remote,
                        remoteBranch: remoteBranch,
                        localBranch: localBranch,
                        expectedRemoteTip: expectedRemoteTip,
                        selectionGeneration: generation
                    )
                }
            },
            startRemoteOperation: { [weak self] remote, action, request in
                guard let self else { return }
                let generation = self.history.selectionGeneration
                self.perform {
                    await $0.startHistoryRemoteOperation(
                        remote: remote,
                        action: action,
                        request: request,
                        selectionGeneration: generation
                    )
                }
            },
            cancelOperation: { [weak self] operationID in
                self?.perform { await $0.cancelHistoryOperation(operationID) }
            }
        )
    }

    func openHistoryWorkspace() {
        guard !closed else { return }
        isHistoryWorkspacePresented = true
        perform { await $0.refreshHistory() }
    }

    func refreshHistory() async {
        await sendHistoryRequest(target: .overview, type: "history_load_overview")
        await sendHistoryRequest(target: .branches, type: "history_load_branches")
        await sendHistoryRequest(target: .remotes, type: "history_list_remotes")
        await sendHistoryRequest(target: .operations, type: "history_list_operations")
    }

    /// Refreshes server-authored sync truth only after an explicit durable
    /// operation reaches a terminal state. These are read-only projections;
    /// this path never starts another remote operation.
    func refreshHistoryAfterTerminalRemoteOperation(
        _ scope: HistoryTerminalRemoteRefreshScope
    ) async {
        guard !closed, scope.repositoryIsCurrent(history) else { return }
        if scope.remoteBranchContextIsCurrent(history) {
            // Register the selection-bound read before yielding. A later
            // navigation or Inspect Branches request supersedes it through
            // the reducer's exact generation/request-channel guards.
            await loadRemoteBranches(
                remote: scope.remote,
                selectionGeneration: scope.selectionGeneration
            )
        }
        guard !closed, scope.remoteListContextIsCurrent(history) else { return }
        await sendHistoryRequest(
            target: .remotes,
            type: "history_list_remotes"
        )
    }

    /// Re-establishes the server-authored list after a configuration mutation
    /// succeeds or fails. The reducer's configuration generation ensures a
    /// read admitted before a later mutation cannot overwrite this projection.
    func refreshHistoryRemoteConfigurationProjection(
        after context: HistoryRequestContext
    ) async {
        switch context.target {
        case .configureRemote, .removeRemote:
            break
        default:
            return
        }
        guard
            !closed,
            history.lifecycle == .open,
            history.workspaceID == context.workspaceID,
            history.runID == context.runID
        else { return }
        await sendHistoryRequest(
            target: .remotes,
            type: "history_list_remotes"
        )
    }

    func takeHistoryRequest(_ requestID: String) -> HistoryRequestContext? {
        pendingHistoryRequestOrder.removeAll { $0 == requestID }
        return pendingHistoryRequests.removeValue(forKey: requestID)
    }

    private func loadHistoryLog(
        branch: HistoryBranchName,
        selectionGeneration: UInt64
    ) async {
        await sendHistoryRequest(
            target: .log(branch),
            type: "history_load_log",
            fields: ["branch": .string(branch.rawValue)],
            selectionGeneration: selectionGeneration
        )
    }

    private func loadHistoryCommit(
        _ commit: HistoryOID,
        selectionGeneration: UInt64
    ) async {
        await sendHistoryRequest(
            target: .commit(commit),
            type: "history_load_commit",
            fields: ["commit": .string(commit.rawValue)],
            selectionGeneration: selectionGeneration
        )
    }

    private func createHistoryBranch(
        _ branch: HistoryBranchName,
        from commit: HistoryOID,
        selectionGeneration: UInt64
    ) async {
        await sendHistoryRequest(
            target: .createBranch(name: branch, fromCommit: commit),
            type: "history_create_branch",
            fields: [
                "branch": .string(branch.rawValue),
                "from_commit": .string(commit.rawValue),
            ],
            selectionGeneration: selectionGeneration
        )
    }

    private func compareHistory(
        base: HistorySelector,
        head: HistorySelector,
        selectionGeneration: UInt64
    ) async {
        await sendHistoryRequest(
            target: .comparison(base: base, head: head),
            type: "history_compare",
            fields: [
                "base": selectorPayload(base),
                "head": selectorPayload(head),
            ],
            selectionGeneration: selectionGeneration
        )
    }

    private func previewHistoryMerge(
        ours: HistorySelector,
        theirs: HistorySelector,
        selectionGeneration: UInt64
    ) async {
        await sendHistoryRequest(
            target: .mergePreview(ours: ours, theirs: theirs),
            type: "history_merge_preview",
            fields: [
                "ours": selectorPayload(ours),
                "theirs": selectorPayload(theirs),
            ],
            selectionGeneration: selectionGeneration
        )
    }

    private func restoreHistory(
        commit: HistoryOID,
        branch: HistoryBranchName,
        selectionGeneration: UInt64
    ) async {
        await sendHistoryRequest(
            target: .restore(commit: commit, branch: branch),
            type: "history_restore",
            fields: [
                "commit": .string(commit.rawValue),
                "branch": .string(branch.rawValue),
            ],
            selectionGeneration: selectionGeneration
        )
    }

    private func loadRemoteBranches(
        remote: HistoryRemoteName,
        selectionGeneration: UInt64
    ) async {
        await sendHistoryRequest(
            target: .remoteBranches(remote),
            type: "history_list_remote_branches",
            fields: ["remote": .string(remote.rawValue)],
            selectionGeneration: selectionGeneration
        )
    }

    private func configureHistoryRemote(
        name: HistoryRemoteName,
        location: String,
        expectedRevision: UInt64?
    ) async {
        var fields: [String: JSONValue] = [
            "remote": .string(name.rawValue),
            "url": .string(location),
        ]
        if let expectedRevision {
            fields["expected_revision"] = .unsignedInteger(expectedRevision)
        }
        await sendHistoryRequest(
            target: .configureRemote(name),
            type: "history_configure_remote",
            fields: fields
        )
    }

    private func removeHistoryRemote(
        name: HistoryRemoteName,
        expectedRevision: UInt64
    ) async {
        await sendHistoryRequest(
            target: .removeRemote(name),
            type: "history_remove_remote",
            fields: [
                "remote": .string(name.rawValue),
                "expected_revision": .unsignedInteger(expectedRevision),
            ]
        )
    }

    private func createLocalHistoryBranch(
        remote: HistoryRemoteName,
        remoteBranch: HistoryBranchName,
        localBranch: HistoryBranchName,
        expectedRemoteTip: HistoryOID,
        selectionGeneration: UInt64
    ) async {
        await sendHistoryRequest(
            target: .createLocalBranch(
                remote: remote,
                remoteBranch: remoteBranch,
                localBranch: localBranch,
                expectedRemoteTip: expectedRemoteTip
            ),
            type: "history_create_local_branch",
            fields: [
                "remote": .string(remote.rawValue),
                "remote_branch": .string(remoteBranch.rawValue),
                "local_branch": .string(localBranch.rawValue),
                "expected_remote_tip": .string(expectedRemoteTip.rawValue),
            ],
            selectionGeneration: selectionGeneration
        )
    }

    private func startHistoryRemoteOperation(
        remote: HistoryRemoteName,
        action: HistoryRemoteAction,
        request: HistoryOperationRequest,
        selectionGeneration: UInt64
    ) async {
        var requestFields: [String: JSONValue] = [
            "prune": .bool(request.prune),
            "expected_remote_revision": .unsignedInteger(
                request.expectedRemoteRevision
            ),
        ]
        if let branch = request.branch {
            requestFields["branch"] = .string(branch.rawValue)
        }
        if let tip = request.expectedRemoteTip {
            requestFields["expected_remote_tip"] = .string(tip.rawValue)
        }
        if let tip = request.expectedLocalTip {
            requestFields["expected_local_tip"] = .string(tip.rawValue)
        }
        await sendHistoryRequest(
            target: .startRemoteOperation(
                action: action,
                remote: remote,
                request: request
            ),
            type: "history_start_remote_operation",
            fields: [
                "remote": .string(remote.rawValue),
                "action": .string(action.rawValue),
                "request": .object(requestFields),
            ],
            selectionGeneration: selectionGeneration
        )
    }

    private func cancelHistoryOperation(
        _ operationID: HistoryOperationID
    ) async {
        await sendHistoryRequest(
            target: .cancelOperation(operationID),
            type: "history_cancel_operation",
            fields: ["operation_id": .string(operationID.rawValue)]
        )
    }

    private func sendHistoryRequest(
        target: HistoryRequestTarget,
        type: String,
        fields: [String: JSONValue] = [:],
        selectionGeneration: UInt64? = nil
    ) async {
        guard
            history.lifecycle == .open,
            let runID = history.runID,
            let requestID = HistoryRequestID(UUID().uuidString.lowercased())
        else {
            notice = WorkspaceNotice(
                kind: .attention,
                message: "Select a version with recorded design history first.",
                actionTitle: nil
            )
            return
        }
        let context = HistoryRequestContext(
            workspaceID: history.workspaceID,
            runID: runID,
            requestID: requestID,
            target: target,
            selectionGeneration: selectionGeneration
                ?? history.selectionGeneration,
            remoteConfigurationGeneration:
                history.remoteConfigurationGeneration
        )
        HistoryReducer.reduce(&history, .requestStarted(context))
        guard history.latestRequests[target] == requestID else { return }
        registerHistoryRequest(context)
        var payload = fields
        payload["run_id"] = .string(runID.rawValue)
        do {
            try await sendCommand(
                type: type,
                payload: .object(payload),
                requestID: requestID.rawValue
            )
        } catch {
            _ = takeHistoryRequest(requestID.rawValue)
            HistoryReducer.reduce(
                &history,
                .requestFailed(
                    context,
                    historyFailure(
                        code: .requestUnavailable,
                        message: error.localizedDescription,
                        isRetryable: true
                    )
                )
            )
        }
    }

    private func registerHistoryRequest(_ context: HistoryRequestContext) {
        let replacedIDs = pendingHistoryRequests.compactMap { requestID, pending in
            pending.target == context.target ? requestID : nil
        }
        for requestID in replacedIDs {
            pendingHistoryRequests.removeValue(forKey: requestID)
            pendingHistoryRequestOrder.removeAll { $0 == requestID }
        }
        while pendingHistoryRequestOrder.count >= HistoryLimits.maximumActiveRequests,
              let oldest = pendingHistoryRequestOrder.first
        {
            pendingHistoryRequestOrder.removeFirst()
            guard let displaced = pendingHistoryRequests.removeValue(forKey: oldest) else {
                continue
            }
            HistoryReducer.reduce(
                &history,
                .requestFailed(
                    displaced,
                    historyFailure(
                        code: .operationConflict,
                        message: "A newer history request replaced this request.",
                        isRetryable: true
                    )
                )
            )
        }
        pendingHistoryRequests[context.requestID.rawValue] = context
        pendingHistoryRequestOrder.append(context.requestID.rawValue)
    }

    private func historyFailure(
        code: HistoryErrorCode,
        message: String,
        isRetryable: Bool
    ) -> HistoryErrorState {
        let scrubbed = Self.scrub(message)
        let bounded = String(
            scrubbed.prefix(HistoryLimits.maximumPublicMessageBytes)
        )
        return HistoryErrorState(
            code: code,
            message: bounded.isEmpty ? "The history request failed." : bounded,
            isRetryable: isRetryable
        )!
    }

    private func selectorPayload(_ selector: HistorySelector) -> JSONValue {
        switch selector {
        case let .branch(branch):
            .object([
                "kind": .string("branch"),
                "value": .string(branch.rawValue),
            ])
        case let .commit(commit):
            .object([
                "kind": .string("commit"),
                "value": .string(commit.rawValue),
            ])
        }
    }
}

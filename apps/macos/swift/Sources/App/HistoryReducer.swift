import Foundation

enum HistoryLoadState<Value: Equatable & Sendable>: Equatable, Sendable {
    case idle
    case loading(HistoryRequestID)
    case loaded(Value)
    case failed(HistoryErrorState)
    case closed
}

enum HistoryLifecycleTruth: Equatable, Sendable {
    case open
    case closeRequested
    case closed
}

enum HistoryCancellationTruth: Equatable, Sendable {
    case idle
    case requesting(HistoryRequestID)
    case requested
    case confirmed
    case completedBeforeCancellation
    case failed(HistoryErrorState)
    case workspaceClosedOperationMayContinue
}

enum HistoryRequestTarget: Hashable, Sendable {
    case overview
    case branches
    case log(HistoryBranchName)
    case commit(HistoryOID)
    case comparison(base: HistorySelector, head: HistorySelector)
    case mergePreview(ours: HistorySelector, theirs: HistorySelector)
    case remotes
    case remoteBranches(HistoryRemoteName)
    case operations
    case operation(HistoryOperationID)
    case cancelOperation(HistoryOperationID)
    case createBranch(name: HistoryBranchName, fromCommit: HistoryOID)
    case restore(commit: HistoryOID, branch: HistoryBranchName)
    case configureRemote(HistoryRemoteName)
    case removeRemote(HistoryRemoteName)
    case createLocalBranch(
        remote: HistoryRemoteName,
        remoteBranch: HistoryBranchName,
        localBranch: HistoryBranchName,
        expectedRemoteTip: HistoryOID
    )
    case startRemoteOperation(
        action: HistoryRemoteAction,
        remote: HistoryRemoteName,
        request: HistoryOperationRequest
    )
}

struct HistoryRequestContext: Hashable, Sendable {
    let workspaceID: HistoryWorkspaceID
    let runID: HistoryRunID
    let requestID: HistoryRequestID
    let target: HistoryRequestTarget
    let selectionGeneration: UInt64
    let remoteConfigurationGeneration: UInt64

    init(
        workspaceID: HistoryWorkspaceID,
        runID: HistoryRunID,
        requestID: HistoryRequestID,
        target: HistoryRequestTarget,
        selectionGeneration: UInt64 = 0,
        remoteConfigurationGeneration: UInt64 = 0
    ) {
        self.workspaceID = workspaceID
        self.runID = runID
        self.requestID = requestID
        self.target = target
        self.selectionGeneration = selectionGeneration
        self.remoteConfigurationGeneration = remoteConfigurationGeneration
    }
}

enum HistoryRequestPayload: Equatable, Sendable {
    case overview(HistoryOverview)
    case branches(HistoryBranchList)
    case log(HistoryCommitLog)
    case commit(HistoryCommitDetails)
    case comparison(HistoryComparison)
    case mergePreview(HistoryMergePreview)
    case remotes(HistoryRemoteList)
    case remoteBranches(HistoryRemoteBranchList)
    case operations(HistoryOperationList)
    case operation(HistoryDurableOperation)
    case mutation(HistoryMutationReceipt)
}

enum HistoryAction: Sendable {
    case activateRun(
        workspaceID: HistoryWorkspaceID,
        runID: HistoryRunID
    )
    case deactivateRun(workspaceID: HistoryWorkspaceID)
    case select(
        workspaceID: HistoryWorkspaceID,
        selection: HistoryPersistedSelection
    )
    case requestStarted(HistoryRequestContext)
    case requestSucceeded(HistoryRequestContext, HistoryRequestPayload)
    case requestFailed(HistoryRequestContext, HistoryErrorState)
    case operationObserved(
        workspaceID: HistoryWorkspaceID,
        runID: HistoryRunID,
        operation: HistoryDurableOperation
    )
    case closeRequested(workspaceID: HistoryWorkspaceID)
    case closeConfirmed(workspaceID: HistoryWorkspaceID)
}

struct HistoryState: Equatable, Sendable {
    let workspaceID: HistoryWorkspaceID
    var runID: HistoryRunID?
    var lifecycle: HistoryLifecycleTruth
    var selection: HistoryPersistedSelection
    var selectionGeneration: UInt64
    var remoteConfigurationGeneration: UInt64
    var repositoryIdentity: HistoryRepositoryIdentity?

    var overview: HistoryLoadState<HistoryOverview>
    var branches: HistoryLoadState<HistoryBranchList>
    var log: HistoryLoadState<HistoryCommitLog>
    var commit: HistoryLoadState<HistoryCommitDetails>
    var comparison: HistoryLoadState<HistoryComparison>
    var mergePreview: HistoryLoadState<HistoryMergePreview>
    var remotes: HistoryLoadState<HistoryRemoteList>
    var remoteBranches: HistoryLoadState<HistoryRemoteBranchList>
    var operations: HistoryLoadState<HistoryOperationList>
    var mutation: HistoryLoadState<HistoryMutationReceipt>
    var operationDetails: [HistoryOperationID: HistoryLoadState<HistoryDurableOperation>]
    var cancellationTruth: [HistoryOperationID: HistoryCancellationTruth]

    /// Exact latest request identities. This is operational state only and is
    /// deliberately excluded from document persistence.
    var latestRequests: [HistoryRequestTarget: HistoryRequestID]

    init(workspaceID: HistoryWorkspaceID) {
        self.workspaceID = workspaceID
        runID = nil
        lifecycle = .open
        selection = .overview
        selectionGeneration = 0
        remoteConfigurationGeneration = 0
        repositoryIdentity = nil
        overview = .idle
        branches = .idle
        log = .idle
        commit = .idle
        comparison = .idle
        mergePreview = .idle
        remotes = .idle
        remoteBranches = .idle
        operations = .idle
        mutation = .idle
        operationDetails = [:]
        cancellationTruth = [:]
        latestRequests = [:]
    }
}

/// Pure, workspace-scoped history reducer. A completion must match the active
/// workspace, run, semantic request channel, and exact request identity.
struct HistoryReducer: Sendable {
    static func reduce(_ state: inout HistoryState, _ action: HistoryAction) {
        switch action {
        case let .activateRun(workspaceID, runID):
            guard
                state.workspaceID == workspaceID,
                state.lifecycle == .open,
                state.runID != runID
            else { return }
            state.runID = runID
            state.selection = .overview
            state.selectionGeneration = 0
            state.repositoryIdentity = nil
            resetResources(&state)

        case let .deactivateRun(workspaceID):
            guard
                state.workspaceID == workspaceID,
                state.lifecycle == .open,
                state.runID != nil
            else { return }
            state.runID = nil
            state.selection = .overview
            state.selectionGeneration = 0
            state.repositoryIdentity = nil
            resetResources(&state)

        case let .select(workspaceID, selection):
            guard
                state.workspaceID == workspaceID,
                state.lifecycle == .open
            else { return }
            guard state.selection != selection else { return }
            state.selection = selection
            state.selectionGeneration &+= 1
            invalidateSelectionRequests(&state)

        case let .requestStarted(context):
            guard contextIsCurrent(context, state: state) else { return }
            let started = begin(context, state: &state)
            if started,
               let affectedRemote = context.target.remoteConfigurationMutationRemote
            {
                // A list response admitted before this mutation can be stale
                // even when it arrives after the mutation receipt. Advance a
                // monotonic projection generation and retire that exact read.
                state.remoteConfigurationGeneration &+= 1
                state.latestRequests.removeValue(forKey: .remotes)
                let staleBranchTargets = state.latestRequests.keys.filter {
                    if case let .remoteBranches(remote) = $0 {
                        return remote == affectedRemote
                    }
                    return false
                }
                for target in staleBranchTargets {
                    state.latestRequests.removeValue(forKey: target)
                }
                if !staleBranchTargets.isEmpty
                    || loadedRemoteBranchList(state.remoteBranches)?.remote
                        == affectedRemote
                {
                    state.remoteBranches = .idle
                }
            }

        case let .requestSucceeded(context, payload):
            guard contextIsCurrent(context, state: state),
                  state.latestRequests[context.target] == context.requestID
            else { return }
            guard payload.matches(context) else {
                _ = claim(context, state: &state)
                apply(
                    protocolFailure(
                        code: .malformedResponse,
                        message: "The history response did not match its request."
                    ),
                    for: context.target,
                    state: &state
                )
                return
            }
            guard identityCanApply(payload.identity, state: state) else {
                _ = claim(context, state: &state)
                apply(
                    protocolFailure(
                        code: .invalidIdentity,
                        message: "The history response identity did not match this run."
                    ),
                    for: context.target,
                    state: &state
                )
                return
            }
            guard claim(context, state: &state) else { return }
            apply(payload, for: context, state: &state)

        case let .requestFailed(context, error):
            guard claim(context, state: &state) else { return }
            apply(error, for: context.target, state: &state)

        case let .operationObserved(workspaceID, runID, operation):
            guard
                state.lifecycle == .open,
                state.workspaceID == workspaceID,
                state.runID == runID,
                identityCanApply(operation.identity, state: state)
            else { return }
            establishIdentity(operation.identity, state: &state)
            applyObserved(operation, state: &state)

        case let .closeRequested(workspaceID):
            guard
                state.workspaceID == workspaceID,
                state.lifecycle == .open
            else { return }
            state.lifecycle = .closeRequested
            state.latestRequests.removeAll(keepingCapacity: false)

        case let .closeConfirmed(workspaceID):
            guard
                state.workspaceID == workspaceID,
                state.lifecycle == .closeRequested
            else { return }
            state.lifecycle = .closed
            state.latestRequests.removeAll(keepingCapacity: false)
            state.overview = .closed
            state.branches = .closed
            state.log = .closed
            state.commit = .closed
            state.comparison = .closed
            state.mergePreview = .closed
            state.remotes = .closed
            state.remoteBranches = .closed
            state.operations = .closed
            state.mutation = .closed
            for operationID in state.operationDetails.keys {
                state.operationDetails[operationID] = .closed
            }
            for (operationID, truth) in state.cancellationTruth
            where truth == .requested || isRequesting(truth) {
                state.cancellationTruth[operationID] =
                    .workspaceClosedOperationMayContinue
            }
        }
    }

    fileprivate enum RequestChannel: Hashable {
        case overview
        case branches
        case log
        case commit
        case comparison
        case mergePreview
        case remotes
        case remoteBranches
        case operations
        case mutation
        case operation(HistoryOperationID)
        case cancellation(HistoryOperationID)
    }

    private static func contextIsCurrent(
        _ context: HistoryRequestContext,
        state: HistoryState
    ) -> Bool {
        state.lifecycle == .open
            && context.workspaceID == state.workspaceID
            && context.runID == state.runID
            && (!context.target.isSelectionBound
                || context.selectionGeneration == state.selectionGeneration)
            && (!context.target.readsRemoteConfiguration
                || (context.remoteConfigurationGeneration
                    == state.remoteConfigurationGeneration
                    && !state.latestRequests.keys.contains {
                        $0.remoteConfigurationMutationRemote != nil
                    }))
    }

    private static func begin(
        _ context: HistoryRequestContext,
        state: inout HistoryState
    ) -> Bool {
        let channel = context.target.channel
        let obsolete = state.latestRequests.keys.filter { $0.channel == channel }
        for target in obsolete {
            state.latestRequests.removeValue(forKey: target)
        }
        guard
            state.latestRequests.count < HistoryLimits.maximumActiveRequests
                || state.latestRequests[context.target] != nil
        else { return false }

        switch context.target {
        case .overview:
            state.overview = .loading(context.requestID)
        case .branches:
            state.branches = .loading(context.requestID)
        case .log:
            state.log = .loading(context.requestID)
        case .commit:
            state.commit = .loading(context.requestID)
        case .comparison:
            state.comparison = .loading(context.requestID)
        case .mergePreview:
            state.mergePreview = .loading(context.requestID)
        case .remotes:
            state.remotes = .loading(context.requestID)
        case .remoteBranches:
            state.remoteBranches = .loading(context.requestID)
        case .operations:
            state.operations = .loading(context.requestID)
        case .createBranch, .restore, .configureRemote, .removeRemote,
             .createLocalBranch, .startRemoteOperation:
            state.mutation = .loading(context.requestID)
        case let .operation(operationID):
            guard
                state.operationDetails[operationID] != nil
                    || state.operationDetails.count < HistoryLimits.maximumOperations
            else { return false }
            state.operationDetails[operationID] = .loading(context.requestID)
        case let .cancelOperation(operationID):
            guard state.operationExists(operationID) else { return false }
            state.cancellationTruth[operationID] = .requesting(context.requestID)
        }
        state.latestRequests[context.target] = context.requestID
        return true
    }

    private static func claim(
        _ context: HistoryRequestContext,
        state: inout HistoryState
    ) -> Bool {
        guard
            contextIsCurrent(context, state: state),
            state.latestRequests[context.target] == context.requestID
        else { return false }
        state.latestRequests.removeValue(forKey: context.target)
        return true
    }

    private static func apply(
        _ payload: HistoryRequestPayload,
        for context: HistoryRequestContext,
        state: inout HistoryState
    ) {
        establishIdentity(payload.identity, state: &state)
        switch payload {
        case let .overview(value):
            state.overview = .loaded(value)
        case let .branches(value):
            state.branches = .loaded(value)
        case let .log(value):
            state.log = .loaded(value)
        case let .commit(value):
            state.commit = .loaded(value)
        case let .comparison(value):
            state.comparison = .loaded(value)
        case let .mergePreview(value):
            state.mergePreview = .loaded(value)
        case let .remotes(value):
            state.remotes = .loaded(value)
        case let .remoteBranches(value):
            state.remoteBranches = .loaded(value)
        case let .operations(value):
            var merged = value
            if case let .loaded(existing) = state.operations {
                for operation in existing.operations {
                    if let updated = merged.replacing(operation) {
                        merged = updated
                    }
                }
            }
            for operation in value.operations {
                let preferred = preferredOperation(
                    incoming: operation,
                    existing: loadedOperation(
                        state.operationDetails[operation.id]
                    )
                )
                state.operationDetails[operation.id] = .loaded(preferred)
                if let updated = merged.replacing(preferred) {
                    merged = updated
                }
                state.cancellationTruth[operation.id] = cancellationTruth(
                    for: preferred,
                    previous: state.cancellationTruth[operation.id]
                )
            }
            state.operations = .loaded(merged)
            trimOperationState(&state)
        case let .operation(value):
            applyObserved(value, state: &state)
        case let .mutation(value):
            state.mutation = .loaded(value)
            applyMutation(value, state: &state)
        }

        if case let .cancelOperation(operationID) = context.target,
           case let .operation(operation) = payload,
           operation.id == operationID
        {
            state.cancellationTruth[operationID] = cancellationTruth(
                for: operation,
                previous: state.cancellationTruth[operationID]
            )
        }
    }

    private static func apply(
        _ error: HistoryErrorState,
        for target: HistoryRequestTarget,
        state: inout HistoryState
    ) {
        switch target {
        case .overview:
            state.overview = .failed(error)
        case .branches:
            state.branches = .failed(error)
        case .log:
            state.log = .failed(error)
        case .commit:
            state.commit = .failed(error)
        case .comparison:
            state.comparison = .failed(error)
        case .mergePreview:
            state.mergePreview = .failed(error)
        case .remotes:
            state.remotes = .failed(error)
        case .remoteBranches:
            state.remoteBranches = .failed(error)
        case .operations:
            state.operations = .failed(error)
        case .createBranch, .restore, .configureRemote, .removeRemote,
             .createLocalBranch, .startRemoteOperation:
            state.mutation = .failed(error)
        case let .operation(operationID):
            state.operationDetails[operationID] = .failed(error)
        case let .cancelOperation(operationID):
            state.cancellationTruth[operationID] = .failed(error)
        }
    }

    private static func cancellationTruth(
        for operation: HistoryDurableOperation,
        previous: HistoryCancellationTruth?
    ) -> HistoryCancellationTruth {
        if operation.state == .cancelled {
            return .confirmed
        }
        if operation.state.isTerminal {
            switch previous {
            case .requesting, .requested:
                return .completedBeforeCancellation
            default:
                return .idle
            }
        }
        if operation.cancelRequested {
            return .requested
        }
        return previous ?? .idle
    }

    private static func trimOperationState(_ state: inout HistoryState) {
        guard state.operationDetails.count > HistoryLimits.maximumOperations else {
            return
        }
        let retainedIDs: Set<HistoryOperationID>
        if case let .loaded(list) = state.operations {
            retainedIDs = Set(list.operations.map(\.id))
        } else {
            retainedIDs = []
        }
        let removable = state.operationDetails.keys
            .filter { !retainedIDs.contains($0) }
            .sorted { $0.rawValue < $1.rawValue }
        for operationID in removable where
            state.operationDetails.count > HistoryLimits.maximumOperations
        {
            state.operationDetails.removeValue(forKey: operationID)
            state.cancellationTruth.removeValue(forKey: operationID)
        }
    }

    private static func resetResources(_ state: inout HistoryState) {
        state.remoteConfigurationGeneration = 0
        state.overview = .idle
        state.branches = .idle
        state.log = .idle
        state.commit = .idle
        state.comparison = .idle
        state.mergePreview = .idle
        state.remotes = .idle
        state.remoteBranches = .idle
        state.operations = .idle
        state.mutation = .idle
        state.operationDetails.removeAll(keepingCapacity: false)
        state.cancellationTruth.removeAll(keepingCapacity: false)
        state.latestRequests.removeAll(keepingCapacity: false)
    }

    private static func invalidateSelectionRequests(_ state: inout HistoryState) {
        let invalidatedMutation = state.latestRequests.keys.contains {
            $0.isSelectionBound && $0.channel == .mutation
        }
        state.latestRequests = state.latestRequests.filter {
            !$0.key.isSelectionBound
        }
        state.log = .idle
        state.commit = .idle
        state.comparison = .idle
        state.mergePreview = .idle
        state.remoteBranches = .idle
        if invalidatedMutation, case .loading = state.mutation {
            state.mutation = .idle
        }
    }

    private static func isRequesting(_ truth: HistoryCancellationTruth) -> Bool {
        if case .requesting = truth { return true }
        return false
    }

    private static func identityCanApply(
        _ identity: HistoryRepositoryIdentity,
        state: HistoryState
    ) -> Bool {
        identity.runID == state.runID
            && (state.repositoryIdentity == nil || state.repositoryIdentity == identity)
    }

    private static func establishIdentity(
        _ identity: HistoryRepositoryIdentity,
        state: inout HistoryState
    ) {
        if state.repositoryIdentity == nil {
            state.repositoryIdentity = identity
        }
    }

    private static func applyObserved(
        _ operation: HistoryDurableOperation,
        state: inout HistoryState
    ) {
        let preferred = preferredOperation(
            incoming: operation,
            existing: loadedOperation(state.operationDetails[operation.id])
        )
        state.operationDetails[operation.id] = .loaded(preferred)
        if case let .loaded(list) = state.operations,
           let updated = list.replacing(preferred)
        {
            state.operations = .loaded(updated)
        }
        state.cancellationTruth[preferred.id] = cancellationTruth(
            for: preferred,
            previous: state.cancellationTruth[preferred.id]
        )
        trimOperationState(&state)
    }

    private static func loadedOperation(
        _ state: HistoryLoadState<HistoryDurableOperation>?
    ) -> HistoryDurableOperation? {
        guard case let .loaded(operation) = state else { return nil }
        return operation
    }

    private static func preferredOperation(
        incoming: HistoryDurableOperation,
        existing: HistoryDurableOperation?
    ) -> HistoryDurableOperation {
        guard let existing else { return incoming }
        guard
            incoming.id == existing.id,
            incoming.identity == existing.identity,
            incoming.action == existing.action,
            incoming.remote == existing.remote,
            incoming.request == existing.request,
            incoming.createdAt == existing.createdAt
        else { return existing }
        if incoming.updatedAt > existing.updatedAt { return incoming }
        if incoming.updatedAt < existing.updatedAt { return existing }
        if existing.state.isTerminal { return existing }
        if incoming.state.isTerminal { return incoming }
        if existing.state == .running, incoming.state == .queued { return existing }
        if incoming.state == .running, existing.state == .queued { return incoming }
        if existing.cancelRequested, !incoming.cancelRequested { return existing }
        return incoming
    }

    private static func protocolFailure(
        code: HistoryErrorCode,
        message: String
    ) -> HistoryErrorState {
        HistoryErrorState(code: code, message: message, isRetryable: true)!
    }

    private static func applyMutation(
        _ receipt: HistoryMutationReceipt,
        state: inout HistoryState
    ) {
        switch receipt {
        case let .branchCreated(value):
            if case let .loaded(list) = state.branches {
                var branches = list.branches.filter { $0.name != value.branch.name }
                branches.append(value.branch)
                branches.sort { $0.name.rawValue < $1.name.rawValue }
                if let updated = HistoryBranchList(identity: list.identity, branches: branches) {
                    state.branches = .loaded(updated)
                }
            }
        case let .remoteConfigured(value):
            clearRemoteBranchProjection(
                for: value.configuration.name,
                resetsSelection: false,
                state: &state
            )
            if case let .loaded(list) = state.remotes {
                var remotes = list.remotes.filter {
                    $0.name != value.configuration.name
                }
                remotes.append(value.configuration)
                remotes.sort { $0.name.rawValue < $1.name.rawValue }
                if let updated = HistoryRemoteList(identity: list.identity, remotes: remotes) {
                    state.remotes = .loaded(updated)
                }
            }
        case let .remoteRemoved(value):
            clearRemoteBranchProjection(
                for: value.remote,
                resetsSelection: true,
                state: &state
            )
            if case let .loaded(list) = state.remotes,
               let updated = HistoryRemoteList(
                   identity: list.identity,
                   remotes: list.remotes.filter { $0.name != value.remote }
               )
            {
                state.remotes = .loaded(updated)
            }
        case .restoreAccepted:
            break
        case let .operationAccepted(operation):
            applyObserved(operation, state: &state)
        }
    }

    private static func loadedRemoteBranchList(
        _ state: HistoryLoadState<HistoryRemoteBranchList>
    ) -> HistoryRemoteBranchList? {
        if case let .loaded(list) = state { return list }
        return nil
    }

    private static func clearRemoteBranchProjection(
        for remote: HistoryRemoteName,
        resetsSelection: Bool,
        state: inout HistoryState
    ) {
        if loadedRemoteBranchList(state.remoteBranches)?.remote == remote {
            state.remoteBranches = .idle
        }
        guard resetsSelection,
              case let .remoteBranch(selectedRemote, _) = state.selection,
              selectedRemote == remote
        else { return }
        state.selection = .overview
        state.selectionGeneration &+= 1
        invalidateSelectionRequests(&state)
    }
}

private extension HistoryRequestTarget {
    var channel: HistoryReducer.RequestChannel {
        switch self {
        case .overview: .overview
        case .branches: .branches
        case .log: .log
        case .commit: .commit
        case .comparison: .comparison
        case .mergePreview: .mergePreview
        case .remotes: .remotes
        case .remoteBranches: .remoteBranches
        case .operations: .operations
        case .createBranch, .restore, .configureRemote, .removeRemote,
             .createLocalBranch, .startRemoteOperation: .mutation
        case let .operation(operationID): .operation(operationID)
        case let .cancelOperation(operationID): .cancellation(operationID)
        }
    }

    var isSelectionBound: Bool {
        switch self {
        case .overview, .branches, .remotes, .operations, .operation,
             .cancelOperation, .configureRemote, .removeRemote:
            false
        case .log, .commit, .comparison, .mergePreview, .remoteBranches,
             .createBranch, .restore, .createLocalBranch, .startRemoteOperation:
            true
        }
    }

    var readsRemoteConfiguration: Bool {
        switch self {
        case .remotes, .remoteBranches:
            true
        default:
            false
        }
    }

    var remoteConfigurationMutationRemote: HistoryRemoteName? {
        switch self {
        case let .configureRemote(remote), let .removeRemote(remote):
            remote
        default:
            nil
        }
    }
}

private extension HistoryRequestPayload {
    func matches(_ context: HistoryRequestContext) -> Bool {
        guard identity.runID == context.runID else { return false }
        switch (context.target, self) {
        case (.overview, .overview), (.branches, .branches), (.remotes, .remotes),
             (.operations, .operations):
            return true
        case let (.log(branch), .log(value)):
            return value.branch == branch
        case let (.commit(commit), .commit(value)):
            return value.commit == commit
        case let (.comparison(base, head), .comparison(value)):
            return value.baseSelector == base && value.headSelector == head
        case let (.mergePreview(ours, theirs), .mergePreview(value)):
            return value.oursSelector == ours && value.theirsSelector == theirs
        case let (.remoteBranches(remote), .remoteBranches(value)):
            return value.remote == remote
        case let (.operation(operationID), .operation(value)),
             let (.cancelOperation(operationID), .operation(value)):
            return value.id == operationID
        case let (.createBranch(name, fromCommit), .mutation(.branchCreated(value))):
            return value.remote == nil
                && value.branch.name == name
                && value.branch.tip == fromCommit
        case let (.restore(commit, branch), .mutation(.restoreAccepted(value))):
            return value.sourceCommit == commit && value.branch == branch
        case let (.configureRemote(remote), .mutation(.remoteConfigured(value))):
            return value.configuration.name == remote
        case let (.removeRemote(remote), .mutation(.remoteRemoved(value))):
            return value.remote == remote
        case let (
            .createLocalBranch(remote, remoteBranch, localBranch, expectedRemoteTip),
            .mutation(.branchCreated(value))
        ):
            return value.remote == remote
                && value.remoteBranch == remoteBranch
                && value.branch.name == localBranch
                && value.branch.tip == expectedRemoteTip
        case let (
            .startRemoteOperation(action, remote, request),
            .mutation(.operationAccepted(value))
        ):
            return value.action == action
                && value.remote == remote
                && value.request == request
        default:
            return false
        }
    }

    var identity: HistoryRepositoryIdentity {
        switch self {
        case let .overview(value): value.identity
        case let .branches(value): value.identity
        case let .log(value): value.identity
        case let .commit(value): value.identity
        case let .comparison(value): value.identity
        case let .mergePreview(value): value.identity
        case let .remotes(value): value.identity
        case let .remoteBranches(value): value.identity
        case let .operations(value): value.identity
        case let .operation(value): value.identity
        case let .mutation(value): value.identity
        }
    }
}

private extension HistoryState {
    func operationExists(_ operationID: HistoryOperationID) -> Bool {
        if operationDetails[operationID] != nil { return true }
        if case let .loaded(list) = operations {
            return list.operations.contains { $0.id == operationID }
        }
        return false
    }
}

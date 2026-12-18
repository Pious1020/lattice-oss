import SwiftUI

/// Commands emitted by the history presentation.  The views intentionally do
/// not know about HTTP, bridge envelopes, or credentials: the workspace store
/// supplies the implementation and owns request scoping and cancellation.
struct HistoryViewActions: Sendable {
    var openWorkspace: @MainActor @Sendable () -> Void
    var refresh: @MainActor @Sendable () -> Void
    var select: @MainActor @Sendable (HistoryPersistedSelection) -> Void
    var selectBranch: @MainActor @Sendable (HistoryBranchName) -> Void
    var selectCommit: @MainActor @Sendable (HistoryOID) -> Void
    var createBranch: @MainActor @Sendable (HistoryBranchName, HistoryOID) -> Void
    var compare: @MainActor @Sendable (HistorySelector, HistorySelector) -> Void
    var previewMerge: @MainActor @Sendable (HistorySelector, HistorySelector) -> Void
    var restore: @MainActor @Sendable (HistoryOID, HistoryBranchName) -> Void
    var listRemoteBranches: @MainActor @Sendable (HistoryRemoteName) -> Void
    var configureRemote: @MainActor @Sendable (
        HistoryRemoteName,
        String,
        UInt64?
    ) -> Void
    var removeRemote: @MainActor @Sendable (HistoryRemoteName, UInt64) -> Void
    var createLocalBranch: @MainActor @Sendable (
        HistoryRemoteName,
        HistoryBranchName,
        HistoryBranchName,
        HistoryOID
    ) -> Void
    var startRemoteOperation: @MainActor @Sendable (HistoryRemoteName, HistoryRemoteAction, HistoryOperationRequest) -> Void
    var cancelOperation: @MainActor @Sendable (HistoryOperationID) -> Void

    static let unavailable = Self(
        openWorkspace: {}, refresh: {}, select: { _ in }, selectBranch: { _ in },
        selectCommit: { _ in }, createBranch: { _, _ in }, compare: { _, _ in },
        previewMerge: { _, _ in }, restore: { _, _ in }, listRemoteBranches: { _ in },
        configureRemote: { _, _, _ in }, removeRemote: { _, _ in },
        createLocalBranch: { _, _, _, _ in },
        startRemoteOperation: { _, _, _ in }, cancelOperation: { _ in }
    )
}

/// Compact inspector content.  It is deliberately observational: opening the
/// application does not fetch, publish, push, or pull a remote.
struct HistoryInspector: View {
    let state: HistoryState
    var actions: HistoryViewActions = .unavailable

    var body: some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingS) {
            summary
            Divider()
            selection
            Spacer(minLength: 0)
            HStack {
                Button("Refresh", action: actions.refresh)
                    .help("Refresh local history information. This does not contact a remote.")
                Spacer()
                Button("Open History…", action: actions.openWorkspace)
                    .accessibilityHint("Opens the full history workspace")
            }
        }
        .padding(LatticeMetrics.spacingM)
        .frame(minWidth: 280, idealWidth: 340, maxWidth: 440, alignment: .topLeading)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("History inspector")
    }

    @ViewBuilder private var summary: some View {
        switch state.overview {
        case let .loaded(overview):
            VStack(alignment: .leading, spacing: LatticeMetrics.spacingXS) {
                Label("Local history", systemImage: "clock.arrow.circlepath")
                    .latticeText(.section)
                LabeledContent("Branch", value: overview.activeBranch.rawValue)
                LabeledContent("Commit", value: abbreviated(overview.activeCommit))
                    .fontDesign(.monospaced)
                LabeledContent("Object format", value: overview.identity.objectFormat.rawValue.uppercased())
                Text("History records authored state. Derived artifacts and measurements may need regeneration.")
                    .latticeText(.caption)
                    .foregroundStyle(LatticeTheme.secondary)
            }
        case .loading:
            ProgressView("Loading local history")
        case let .failed(error):
            unavailableMessage(error.message)
        case .closed:
            unavailableMessage("The history workspace is closed.")
        case .idle:
            unavailableMessage("Local history is ready to inspect when this workspace is active.")
        }
    }

    @ViewBuilder private var selection: some View {
        switch state.selection {
        case .overview:
            Label("Overview selected", systemImage: "rectangle.grid.1x2")
        case let .localBranch(branch):
            Label("Branch: \(branch.rawValue)", systemImage: "point.topleft.down.curvedto.point.bottomright.up")
        case let .remoteBranch(remote, branch):
            Label("\(remote.rawValue)/\(branch.rawValue)", systemImage: "network")
        case let .commit(commit):
            Label("Commit \(abbreviated(commit))", systemImage: "circle.hexagongrid")
                .fontDesign(.monospaced)
        case .comparison:
            Label("Comparison selected", systemImage: "arrow.left.arrow.right")
        case .operations:
            Label("Operations selected", systemImage: "list.bullet.rectangle")
        }
    }

    private func unavailableMessage(_ message: String) -> some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingXS) {
            Label("History unavailable", systemImage: "exclamationmark.circle")
                .foregroundStyle(LatticeTheme.secondary)
            Text(message).latticeText(.caption).foregroundStyle(LatticeTheme.secondary)
        }
    }
}

func abbreviated(_ oid: HistoryOID) -> String {
    String(oid.rawValue.prefix(12))
}

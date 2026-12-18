import Foundation
import SwiftUI

enum HistoryRemoteSyncStampText {
    static let maximumUTF8Count = 192

    static func format(_ stamp: HistoryRemoteSyncStamp?) -> String {
        guard let stamp else { return "Never" }
        let outcome: String = switch stamp.result {
        case .succeeded:
            "succeeded"
        case let .failed(code):
            "failed (\(code.rawValue.replacingOccurrences(of: "_", with: " ")))"
        }
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        formatter.timeZone = TimeZone(secondsFromGMT: 0)
        let branchLabel = stamp.branchCount == 1 ? "branch" : "branches"
        let formatted = "\(stamp.action.rawValue.capitalized) \(outcome)"
            + " · \(stamp.branchCount) \(branchLabel)"
            + " · \(formatter.string(from: stamp.at))"
            + " · operation \(stamp.operationID.rawValue)"
        guard formatted.utf8.count <= maximumUTF8Count else {
            return "Sync status unavailable."
        }
        return formatted
    }
}

/// A native, deliberately explicit design-history workspace. Network activity
/// only starts from one of the labeled remote controls below.
struct HistoryWorkspaceView: View {
    let state: HistoryState
    var actions: HistoryViewActions = .unavailable

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @State private var section: Page = .local
    @State private var branchName = ""
    @State private var remoteName = ""
    @State private var remoteURL = ""
    @State private var baseSelector: HistorySelector?
    @State private var headSelector: HistorySelector?
    @State private var oursSelector: HistorySelector?
    @State private var theirsSelector: HistorySelector?
    @State private var restoreBranchName = ""
    @State private var localBranchName = ""
    @State private var pendingRestore: RestorePrompt?
    @State private var pendingRemoteAction: RemoteActionPrompt?
    @State private var pendingRemoval: HistoryRemoteConfiguration?

    private enum Page: String, CaseIterable, Identifiable {
        case local = "Local"
        case compare = "Compare"
        case remotes = "Remotes"
        case operations = "Operations"
        var id: String { rawValue }
    }

    private struct RemoteActionPrompt: Identifiable {
        let remote: HistoryRemoteConfiguration
        let action: HistoryRemoteAction
        let status: HistoryRemoteBranchStatus?
        var id: String {
            "\(remote.name.rawValue)-\(action.rawValue)-\(status?.branch.rawValue ?? "all")"
        }
    }

    private struct RestorePrompt: Identifiable {
        let commit: HistoryOID
        let branch: HistoryBranchName
        var id: String { "\(commit.rawValue)-\(branch.rawValue)" }
    }

    init(
        state: HistoryState,
        actions: HistoryViewActions = .unavailable
    ) {
        self.state = state
        self.actions = actions
        _section = State(initialValue: Self.initialPage(for: state.selection))

        var initialBase: HistorySelector?
        var initialHead: HistorySelector?
        if case let .comparison(base, head) = state.selection {
            initialBase = base
            initialHead = head
        }
        if case let .loaded(result) = state.comparison {
            initialBase = result.baseSelector
            initialHead = result.headSelector
        }
        _baseSelector = State(initialValue: initialBase)
        _headSelector = State(initialValue: initialHead)

        if case let .loaded(preview) = state.mergePreview {
            _oursSelector = State(initialValue: preview.oursSelector)
            _theirsSelector = State(initialValue: preview.theirsSelector)
        }
    }

    private static func initialPage(for selection: HistoryPersistedSelection) -> Page {
        switch selection {
        case .comparison:
            return .compare
        case .remoteBranch:
            return .remotes
        case .operations:
            return .operations
        case .overview, .localBranch, .commit:
            return .local
        }
    }

    private var motionIsReduced: Bool {
        reduceMotion || Goal9Fixture.forcesAccessibilityPresentation
    }

    private var transparencyIsReduced: Bool {
        reduceTransparency || Goal9Fixture.forcesAccessibilityPresentation
    }

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider()
            Picker("History section", selection: $section) {
                ForEach(Page.allCases) { item in
                    Text(item.rawValue).tag(item)
                }
            }
            .pickerStyle(.segmented)
            .padding()
            mutationStatus
            Divider()
            Group {
                switch section {
                case .local: local
                case .compare: comparison
                case .remotes: remotes
                case .operations: operations
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .frame(minWidth: 760, idealWidth: 900, minHeight: 560, idealHeight: 620)
        .confirmationDialog(
            "Restore this commit?",
            isPresented: Binding(
                get: { pendingRestore != nil },
                set: { if !$0 { pendingRestore = nil } }
            ),
            titleVisibility: .visible
        ) {
            if let prompt = pendingRestore {
                Button("Restore and start a fresh run", role: .destructive) {
                    actions.restore(prompt.commit, prompt.branch)
                    pendingRestore = nil
                }
            }
            Button("Cancel", role: .cancel) { pendingRestore = nil }
        } message: {
            Text(restoreConfirmationMessage)
        }
        .confirmationDialog(
            pendingRemoteAction.map { "\($0.action.rawValue.capitalized) \($0.remote.name.rawValue)?" } ?? "Remote operation",
            isPresented: Binding(
                get: { pendingRemoteAction != nil },
                set: { if !$0 { pendingRemoteAction = nil } }
            ),
            titleVisibility: .visible
        ) {
            if let prompt = pendingRemoteAction {
                Button(remoteActionLabel(prompt.action)) {
                    startRemote(prompt)
                    pendingRemoteAction = nil
                }
            }
            Button("Cancel", role: .cancel) { pendingRemoteAction = nil }
        } message: {
            Text(remoteConfirmationMessage)
        }
        .confirmationDialog(
            pendingRemoval.map { "Remove \($0.name.rawValue)?" } ?? "Remove remote?",
            isPresented: Binding(
                get: { pendingRemoval != nil },
                set: { if !$0 { pendingRemoval = nil } }
            ),
            titleVisibility: .visible
        ) {
            if let remote = pendingRemoval {
                Button("Remove Remote", role: .destructive) {
                    actions.removeRemote(remote.name, remote.revision)
                    pendingRemoval = nil
                }
            }
            Button("Cancel", role: .cancel) { pendingRemoval = nil }
        } message: {
            Text("This removes this local remote configuration. It does not delete anything at the remote location.")
        }
        .animation(motionIsReduced ? nil : .default, value: section)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Design history workspace")
    }

    private var header: some View {
        HStack(alignment: .firstTextBaseline) {
            VStack(alignment: .leading, spacing: 3) {
                Text("Design History").font(.title2.weight(.semibold))
                Text("Local authored-state history; remotes are unsigned transport peers.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            Button("Refresh", action: actions.refresh)
                .help("Refreshes local history state. It does not synchronize with a remote.")
        }
        .padding()
        .background(
            transparencyIsReduced
                ? Color(nsColor: .windowBackgroundColor)
                : Color(nsColor: .underPageBackgroundColor)
        )
    }

    private var local: some View {
        HSplitView {
            localSidebar
                .frame(minWidth: 230, idealWidth: 290, maxWidth: 360)
            localDetail
                .frame(minWidth: 430)
        }
    }

    @ViewBuilder private var localSidebar: some View {
        List(selection: Binding(
            get: { selectionToken },
            set: { selectToken($0) }
        )) {
            Section("Branches") {
                switch state.branches {
                case let .loaded(list):
                    ForEach(list.branches, id: \.name) { branch in
                        Label(branch.name.rawValue, systemImage: "arrow.triangle.branch")
                            .tag("branch:\(branch.name.rawValue)")
                    }
                case .loading:
                    ProgressView().controlSize(.small)
                case let .failed(error):
                    Text(error.message).foregroundStyle(.secondary)
                case .idle, .closed:
                    Text("No branches loaded").foregroundStyle(.secondary)
                }
            }
            Section("Recent commits") {
                if case let .loaded(log) = state.log {
                    ForEach(log.commits.prefix(HistoryLimits.maximumCommits), id: \.OID) { commit in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(commit.message).lineLimit(1)
                            Text("\(abbreviated(commit.OID)) · \(parentShape(commit.parents))")
                                .font(.caption.monospaced())
                                .foregroundStyle(.secondary)
                            if let generation = commit.sourceGeneration {
                                Text("Source generation \(generation)")
                                    .font(.caption2)
                                    .foregroundStyle(.secondary)
                            }
                        }
                        .tag("commit:\(commit.OID.rawValue)")
                        .accessibilityLabel("Commit \(abbreviated(commit.OID)): \(commit.message)")
                    }
                } else {
                    Text("Select a branch to inspect its recent commits.")
                        .foregroundStyle(.secondary)
                }
            }
        }
        .listStyle(.sidebar)
    }

    @ViewBuilder private var localDetail: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 16) {
                overviewCard
                branchCreationCard
                switch state.commit {
                case let .loaded(details): commitDetails(details)
                case .loading: ProgressView("Loading commit")
                case let .failed(error): errorCard(error)
                case .idle, .closed:
                    ContentUnavailableView(
                        "Select a commit",
                        systemImage: "circle.hexagongrid",
                        description: Text("Commit details include authored state and any derived or artifact pointers retained with it."))
                }
            }
            .padding()
        }
    }

    @ViewBuilder private var overviewCard: some View {
        if case let .loaded(overview) = state.overview {
            GroupBox("Current local state") {
                Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 8) {
                    GridRow { Text("Active branch").foregroundStyle(.secondary); Text(overview.activeBranch.rawValue) }
                    GridRow {
                        Text("Active commit").foregroundStyle(.secondary)
                        exactIdentity(overview.activeCommit.rawValue)
                    }
                    GridRow {
                        Text("Object format").foregroundStyle(.secondary)
                        Text(overview.identity.objectFormat.rawValue.uppercased())
                    }
                    GridRow {
                        Text("Authored digest").foregroundStyle(.secondary)
                        exactIdentity(overview.authoredStateSHA256.rawValue)
                    }
                    GridRow { Text("SHA-256 integrity").foregroundStyle(.secondary); Text(overview.SHA256Enabled ? "Recorded" : "Not enabled") }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Current local state")
        } else if case let .failed(error) = state.overview {
            errorCard(error)
        }
    }

    private var branchCreationCard: some View {
        GroupBox("Create branch from a commit") {
            VStack(alignment: .leading, spacing: 8) {
                Text("Branch names use lowercase letters, numbers, hyphens, and slash-separated segments.")
                    .font(.caption).foregroundStyle(.secondary)
                HStack {
                    TextField("feature/name", text: $branchName)
                        .textFieldStyle(.roundedBorder)
                        .accessibilityLabel("New branch name")
                    Button("Create") {
                        guard let name = HistoryBranchName(branchName), let commit = selectedCommit else { return }
                        actions.createBranch(name, commit)
                        branchName = ""
                    }
                    .disabled(HistoryBranchName(branchName) == nil || selectedCommit == nil)
                    .help(
                        selectedCommit == nil
                            ? "Select a commit first"
                            : (HistoryBranchName(branchName) == nil
                                ? "Enter a valid lowercase branch name"
                                : "Create a local branch at the selected commit")
                    )
                }
                Text(selectedCommit.map { "Starts at \(abbreviated($0))." } ?? "Select a commit first.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private func commitDetails(_ details: HistoryCommitDetails) -> some View {
        VStack(alignment: .leading, spacing: 16) {
            GroupBox("Commit \(abbreviated(details.commit))") {
                Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 8) {
                    GridRow {
                        Text("Commit").foregroundStyle(.secondary)
                        exactIdentity(details.commit.rawValue)
                    }
                    GridRow {
                        Text("Parents").foregroundStyle(.secondary)
                        Text(parentShape(details.parents))
                    }
                    GridRow { Text("Operation").foregroundStyle(.secondary); Text(details.operation) }
                    GridRow { Text("Actor").foregroundStyle(.secondary); Text("\(details.actor.name) (\(details.actor.kind))") }
                    GridRow { Text("Created").foregroundStyle(.secondary); Text(details.createdAt.formatted(date: .abbreviated, time: .standard)) }
                    if let sourceRun = details.sourceRunID {
                        GridRow { Text("Source run").foregroundStyle(.secondary); Text(sourceRun.rawValue).fontDesign(.monospaced) }
                    }
                    if let generation = details.sourceGeneration {
                        GridRow { Text("Source generation").foregroundStyle(.secondary); Text(generation).fontDesign(.monospaced) }
                    }
                    if let stateHash = details.sourceStateHash {
                        GridRow { Text("Source state").foregroundStyle(.secondary); exactIdentity(stateHash.rawValue) }
                    }
                    GridRow {
                        Text("Authored digest").foregroundStyle(.secondary)
                        exactIdentity(details.authoredStateSHA256.rawValue)
                    }
                    GridRow {
                        Text("History bytes").foregroundStyle(.secondary)
                        Text(details.byteAvailability.bytesInHistory ? "Recorded" : "Pointers only")
                    }
                    GridRow {
                        Text("Local backing").foregroundStyle(.secondary)
                        Text(details.byteAvailability.localBackingState.rawValue.replacingOccurrences(of: "_", with: " "))
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                if !details.parents.isEmpty {
                    VStack(alignment: .leading, spacing: 3) {
                        ForEach(Array(details.parents.enumerated()), id: \.offset) { index, parent in
                            Text("Parent \(index + 1): \(parent.rawValue)")
                                .font(.caption.monospaced())
                                .textSelection(.enabled)
                        }
                    }
                    .padding(.top, 6)
                }
                VStack(alignment: .leading, spacing: 6) {
                    TextField("restore/new-branch", text: $restoreBranchName)
                        .textFieldStyle(.roundedBorder)
                        .accessibilityLabel("New restore branch name")
                    Button("Restore as fresh run", role: .destructive) {
                        guard let branch = HistoryBranchName(restoreBranchName) else { return }
                        pendingRestore = RestorePrompt(commit: details.commit, branch: branch)
                    }
                    .disabled(HistoryBranchName(restoreBranchName) == nil)
                    .help(
                        HistoryBranchName(restoreBranchName) == nil
                            ? "Enter a valid new branch name before restoring"
                            : "Restore as a fresh run on the named branch"
                    )
                    .accessibilityHint(
                        "Confirms a fresh regeneration run on a new named branch; history is not rewound"
                    )
                    Text("Restore never rewinds a branch. It admits a new run only after backing inputs are verified.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                .padding(.top, 8)
            }
            entitySection("Authored entities", entities: details.authoredEntities, icon: "pencil.and.list.clipboard")
            entitySection("Derived entities", entities: details.derivedEntities, icon: "function")
            pointerSection("Artifact pointers", pointers: details.artifactPointers)
            pointerSection("Input pointers", pointers: details.inputPointers)
            if !details.unsealedArtifactIDs.isEmpty {
                GroupBox("Unavailable artifact bytes") {
                    ForEach(details.unsealedArtifactIDs, id: \.self) { artifactID in
                        Text(artifactID.rawValue).textSelection(.enabled)
                    }
                    Text("These commits retain references, not verified executable artifact bytes.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            if !details.invalidatedEntities.isEmpty {
                GroupBox("Invalidated after restore") {
                    ForEach(details.invalidatedEntities.prefix(HistoryLimits.maximumFieldChanges), id: \.self) { value in
                        Label(value, systemImage: "arrow.clockwise")
                    }
                    Text("Invalidated or derived data must be regenerated; it is not presented as executable or measured.")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
        }
    }

    private func entitySection(_ title: String, entities: [HistoryEntitySnapshot], icon: String) -> some View {
        GroupBox(title) {
            if entities.isEmpty {
                Text("None recorded.").foregroundStyle(.secondary)
            } else {
                ForEach(entities.prefix(HistoryLimits.maximumEntities), id: \.id) { entity in
                    Label("\(entity.id.rawValue) · \(entity.kind)", systemImage: icon)
                        .textSelection(.enabled)
                }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(title)
    }

    private func pointerSection(_ title: String, pointers: [HistoryArtifactPointer]) -> some View {
        GroupBox(title) {
            if pointers.isEmpty {
                Text("None recorded.").foregroundStyle(.secondary)
            } else {
                ForEach(pointers.prefix(HistoryLimits.maximumPointers), id: \.id) { pointer in
                    VStack(alignment: .leading, spacing: 3) {
                        Text("\(pointer.id.rawValue) · \(pointer.kind)")
                        Text(pointerTruth(pointer))
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    .padding(.vertical, 2)
                }
            }
        }
    }

    private var comparison: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 16) {
                selectorCard(
                    title: "Compare authored state",
                    firstTitle: "Base", secondTitle: "Head",
                    first: $baseSelector, second: $headSelector,
                    actionTitle: "Compare", action: actions.compare
                )
                if case let .loaded(result) = state.comparison,
                   baseSelector == result.baseSelector,
                   headSelector == result.headSelector
                {
                    comparisonResult(result)
                } else if case .loaded = state.comparison {
                    Text("Selections changed. Compare again to replace the previous result.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                else if case .loading = state.comparison { ProgressView("Comparing authored state") }
                else if case let .failed(error) = state.comparison { errorCard(error) }
                Divider()
                selectorCard(
                    title: "Preview merge",
                    firstTitle: "Ours", secondTitle: "Theirs",
                    first: $oursSelector, second: $theirsSelector,
                    actionTitle: "Preview merge", action: actions.previewMerge
                )
                Text("A preview never publishes a merge. Resolve conflicts in an explicit authored-state workflow, then regenerate derived artifacts or measurements as needed.")
                    .font(.caption).foregroundStyle(.secondary)
                if case let .loaded(preview) = state.mergePreview,
                   oursSelector == preview.oursSelector,
                   theirsSelector == preview.theirsSelector
                {
                    mergePreview(preview)
                } else if case .loaded = state.mergePreview {
                    Text("Selections changed. Preview again to replace the previous result.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                else if case .loading = state.mergePreview { ProgressView("Computing merge preview") }
                else if case let .failed(error) = state.mergePreview { errorCard(error) }
            }
            .padding()
        }
    }

    private func selectorCard(
        title: String,
        firstTitle: String,
        secondTitle: String,
        first: Binding<HistorySelector?>,
        second: Binding<HistorySelector?>,
        actionTitle: String,
        action: @escaping (HistorySelector, HistorySelector) -> Void
    ) -> some View {
        GroupBox(title) {
            VStack(alignment: .leading, spacing: 10) {
                selectorMenu(firstTitle, selection: first)
                selectorMenu(secondTitle, selection: second)
                Button(actionTitle) {
                    if let lhs = first.wrappedValue, let rhs = second.wrappedValue { action(lhs, rhs) }
                }
                .disabled(first.wrappedValue == nil || second.wrappedValue == nil)
                .help(
                    first.wrappedValue == nil || second.wrappedValue == nil
                        ? "Choose both history references first"
                        : actionTitle
                )
            }
        }
    }

    private func selectorMenu(_ label: String, selection: Binding<HistorySelector?>) -> some View {
        Menu {
            ForEach(selectorOptions, id: \.token) { option in
                Button(option.label) { selection.wrappedValue = option.selector }
            }
        } label: {
            LabeledContent(label, value: selectedSelectorLabel(selection.wrappedValue))
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .accessibilityLabel("\(label) selector")
    }

    private func comparisonResult(_ result: HistoryComparison) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            GroupBox("Comparison result") {
                VStack(alignment: .leading, spacing: 4) {
                    Text("\(abbreviated(result.baseOID)) → \(abbreviated(result.headOID))").fontDesign(.monospaced)
                    Text("Base: \(result.baseOID.rawValue)")
                        .font(.caption.monospaced()).textSelection(.enabled)
                    Text("Head: \(result.headOID.rawValue)")
                        .font(.caption.monospaced()).textSelection(.enabled)
                    if result.mergeBases.isEmpty {
                        Text("Merge base: none reported").font(.caption)
                    } else {
                        ForEach(Array(result.mergeBases.enumerated()), id: \.offset) { index, mergeBase in
                            Text("Merge base \(index + 1): \(mergeBase.rawValue)")
                                .font(.caption.monospaced()).textSelection(.enabled)
                        }
                    }
                    Text(result.authoredStateChanged ? "Authored state changed" : "No authored-state change")
                    Text("Artifact and measurement entries are references or reported deltas, not a claim that bytes are executable or measurements are current.")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            diffSection("Authored", diff: result.authored)
            diffSection("Derived", diff: result.derived)
            valueDeltaSection("Artifact references", values: result.artifactChanges)
            valueDeltaSection("Measurement deltas", values: result.measurementChanges)
        }
    }

    private func diffSection(_ title: String, diff: HistoryEntityDiff) -> some View {
        GroupBox(title) {
            VStack(alignment: .leading, spacing: 4) {
                deltaLabel("Added", values: diff.added.map(\.rawValue), symbol: "plus.circle")
                deltaLabel("Removed", values: diff.removed.map(\.rawValue), symbol: "minus.circle")
                deltaLabel("Changed", values: diff.changed.map(\.id.rawValue), symbol: "pencil.circle")
                ForEach(diff.changed, id: \.id) { entity in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(entity.id.rawValue).font(.caption.weight(.semibold))
                        ForEach(Array(entity.fields.enumerated()), id: \.offset) { _, field in
                            Text(field.path).font(.caption2).foregroundStyle(.secondary)
                        }
                    }
                }
            }
        }
    }

    private func valueDeltaSection(_ title: String, values: [HistoryValueDelta]) -> some View {
        GroupBox(title) {
            if values.isEmpty {
                Text("No recorded changes.").foregroundStyle(.secondary)
            } else {
                ForEach(values.prefix(HistoryLimits.maximumEntityChanges), id: \.id) { value in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(value.id.rawValue).textSelection(.enabled)
                        Text("Before: \(value.before?.conciseDescription ?? "not recorded")")
                            .font(.caption2).foregroundStyle(.secondary).lineLimit(3)
                        Text("After: \(value.after?.conciseDescription ?? "not recorded")")
                            .font(.caption2).foregroundStyle(.secondary).lineLimit(3)
                    }
                }
            }
        }
    }

    private func deltaLabel(_ title: String, values: [String], symbol: String) -> some View {
        Group {
            if values.isEmpty {
                Label("\(title): none", systemImage: symbol).foregroundStyle(.secondary)
            } else {
                Label("\(title): \(values.prefix(12).joined(separator: ", "))", systemImage: symbol)
            }
        }
    }

    private func mergePreview(_ preview: HistoryMergePreview) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            GroupBox("Merge preview") {
                VStack(alignment: .leading, spacing: 4) {
                    Label(preview.clean ? "Clean authored-state preview" : "Conflicts need resolution", systemImage: preview.clean ? "checkmark.circle" : "exclamationmark.triangle")
                    Text("Base: \(preview.baseCommit.rawValue)")
                        .font(.caption.monospaced()).textSelection(.enabled)
                    Text("Ours: \(preview.oursCommit.rawValue)")
                        .font(.caption.monospaced()).textSelection(.enabled)
                    Text("Theirs: \(preview.theirsCommit.rawValue)")
                        .font(.caption.monospaced()).textSelection(.enabled)
                    if let digest = preview.authoredStateSHA256 {
                        Text("Preview authored digest: \(digest.rawValue)")
                            .font(.caption.monospaced()).textSelection(.enabled)
                    }
                    if preview.requiresRegeneration {
                        Text("Derived artifacts or measurements require regeneration after applying authored-state changes.")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Merge preview")
            if !preview.conflicts.isEmpty {
                GroupBox("Conflicts") {
                    ForEach(
                        Array(preview.conflicts.prefix(HistoryLimits.maximumConflicts).enumerated()),
                        id: \.offset
                    ) { _, conflict in
                        VStack(alignment: .leading, spacing: 2) {
                            Text("\(conflict.entityID.rawValue) · \(conflict.path)")
                            Text(conflict.reason).font(.caption).foregroundStyle(.secondary)
                            Text("Base: \(conflict.base?.conciseDescription ?? "deleted")")
                                .font(.caption2).foregroundStyle(.secondary).lineLimit(3)
                            Text("Ours: \(conflict.ours?.conciseDescription ?? "deleted")")
                                .font(.caption2).foregroundStyle(.secondary).lineLimit(3)
                            Text("Theirs: \(conflict.theirs?.conciseDescription ?? "deleted")")
                                .font(.caption2).foregroundStyle(.secondary).lineLimit(3)
                        }
                    }
                }
            }
            if !preview.mergedEntityIDs.isEmpty {
                GroupBox("Stable entity result") {
                    ForEach(preview.mergedEntityIDs, id: \.self) { entityID in
                        Text(entityID.rawValue).textSelection(.enabled)
                    }
                }
            }
            if !preview.invalidatedEntities.isEmpty {
                GroupBox("Invalidated") {
                    ForEach(preview.invalidatedEntities.prefix(HistoryLimits.maximumFieldChanges), id: \.self) { Text($0) }
                }
            }
        }
    }

    private var remotes: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 16) {
                GroupBox("Configure remote") {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("The URL is held only while this sheet is open; it is not saved in document restoration state.")
                            .font(.caption).foregroundStyle(.secondary)
                        TextField("Remote name", text: $remoteName)
                            .textFieldStyle(.roundedBorder)
                            .accessibilityLabel("Remote name")
                        TextField("Remote URL", text: $remoteURL)
                            .textFieldStyle(.roundedBorder)
                            .accessibilityLabel("Remote URL")
                        HStack {
                            Button("Save remote") {
                                guard let name = HistoryRemoteName(remoteName) else { return }
                                actions.configureRemote(
                                    name,
                                    remoteURL,
                                    configuredRevision(for: name)
                                )
                                remoteURL = ""
                            }
                            .disabled(HistoryRemoteName(remoteName) == nil || remoteURL.isEmpty || remoteURL.utf8.count > 512)
                            .help(
                                HistoryRemoteName(remoteName) == nil
                                    ? "Enter a valid remote name"
                                    : (remoteURL.isEmpty || remoteURL.utf8.count > 512
                                        ? "Enter a remote URL of 512 bytes or fewer"
                                        : "Save this remote for the current history workspace")
                            )
                            Button("Clear") { remoteURL = ""; remoteName = "" }
                        }
                    }
                }
                .accessibilityElement(children: .contain)
                .accessibilityLabel("Configure remote")
                remoteList
                remoteBranches
            }
            .padding()
        }
    }

    @ViewBuilder private var remoteList: some View {
        switch state.remotes {
        case let .loaded(list):
            if list.remotes.isEmpty {
                ContentUnavailableView("No remotes", systemImage: "network", description: Text("Configure a remote explicitly. Lattice never synchronizes automatically."))
            } else {
                ForEach(list.remotes.prefix(HistoryLimits.maximumRemotes), id: \.name) { remote in
                    remoteCard(remote)
                }
            }
        case .loading: ProgressView("Loading remotes")
        case let .failed(error): errorCard(error)
        case .idle, .closed:
            Text("Remote configuration is unavailable until history is active.").foregroundStyle(.secondary)
        }
    }

    private func remoteCard(_ remote: HistoryRemoteConfiguration) -> some View {
        let status = preferredRemoteStatus(for: remote.name)
        return GroupBox(remote.name.rawValue) {
            VStack(alignment: .leading, spacing: 8) {
                LabeledContent("Transport", value: remote.transport)
                LabeledContent("Authentication", value: remote.authentication.replacingOccurrences(of: "-", with: " "))
                LabeledContent("Capability", value: remote.capability.replacingOccurrences(of: "_", with: " "))
                Text("Remote location: \(remote.displayLocation)")
                    .font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                LabeledContent(
                    "Last attempt",
                    value: HistoryRemoteSyncStampText.format(remote.lastAttempt)
                )
                LabeledContent(
                    "Last success",
                    value: HistoryRemoteSyncStampText.format(remote.lastSuccess)
                )
                if remote.capability != "available" {
                    Label(capabilityExplanation(remote), systemImage: "exclamationmark.shield")
                        .font(.caption).foregroundStyle(.secondary)
                }
                HStack {
                    Button("Inspect branches") { actions.listRemoteBranches(remote.name) }
                    Menu("Synchronize") {
                        ForEach(HistoryRemoteAction.allCases, id: \.self) { action in
                            Button(remoteActionLabel(action)) {
                                pendingRemoteAction = RemoteActionPrompt(
                                    remote: remote,
                                    action: action,
                                    status: status
                                )
                            }
                            .disabled(!canStart(action, on: remote, status: status))
                            .help(remoteDisabledReason(action, remote: remote, status: status))
                        }
                    }
                    .disabled(remote.capability != "available")
                    .help(
                        remote.capability == "available"
                            ? "Remote actions"
                            : "Remote actions are unavailable until this remote reports available"
                    )
                    Button("Remove", role: .destructive) { pendingRemoval = remote }
                }
            }
        }
    }

    @ViewBuilder private var remoteBranches: some View {
        if case let .loaded(list) = state.remoteBranches {
            GroupBox("Remote branch status · \(list.remote.rawValue)") {
                if list.branches.isEmpty {
                    Text("No remote branches reported.").foregroundStyle(.secondary)
                } else {
                    ForEach(list.branches.prefix(HistoryLimits.maximumRemoteBranchStatuses), id: \.branch) { status in
                        Button {
                            actions.select(.remoteBranch(
                                remote: status.remote,
                                branch: status.branch
                            ))
                        } label: {
                            HStack {
                                Text(status.branch.rawValue)
                                Spacer()
                                Text(status.state.rawValue.replacingOccurrences(of: "_", with: " "))
                                    .foregroundStyle(.secondary)
                                Text("+\(status.ahead) / −\(status.behind)")
                                    .font(.caption.monospaced())
                            }
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel(
                            "Remote branch \(status.branch.rawValue), \(status.state.rawValue), \(status.ahead) ahead and \(status.behind) behind"
                        )
                    }
                    selectedRemoteBranchControls(list)
                }
            }
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Remote branch status · \(list.remote.rawValue)")
        } else if case .loading = state.remoteBranches {
            ProgressView("Loading remote branch status")
        } else if case let .failed(error) = state.remoteBranches {
            errorCard(error)
        }
    }

    @ViewBuilder private func selectedRemoteBranchControls(
        _ list: HistoryRemoteBranchList
    ) -> some View {
        if case let .remoteBranch(remote, branch) = state.selection,
           remote == list.remote,
           let status = list.branches.first(where: { $0.branch == branch })
        {
            Divider()
            VStack(alignment: .leading, spacing: 8) {
                Text("Selected: \(remote.rawValue)/\(branch.rawValue)")
                    .font(.headline)
                if status.state == .diverged {
                    Label(
                        "Diverged history is never pulled or merged automatically. Compare and preview the authored-state conflict first.",
                        systemImage: "arrow.triangle.branch"
                    )
                    .font(.caption)
                    .foregroundStyle(.secondary)
                }
                if status.localTip == nil, let remoteTip = status.remoteTip {
                    HStack {
                        TextField("local/branch-name", text: $localBranchName)
                            .textFieldStyle(.roundedBorder)
                            .accessibilityLabel("New local branch name")
                        Button("Create local branch") {
                            guard let local = HistoryBranchName(localBranchName) else {
                                return
                            }
                            actions.createLocalBranch(
                                remote,
                                branch,
                                local,
                                remoteTip
                            )
                            localBranchName = ""
                        }
                        .disabled(HistoryBranchName(localBranchName) == nil)
                        .help(
                            HistoryBranchName(localBranchName) == nil
                                ? "Enter a valid lowercase local branch name"
                                : "Create a local design branch at the exact verified remote tip"
                        )
                    }
                }
                if let localTip = status.localTip, let remoteTip = status.remoteTip {
                    HStack {
                        Button("Compare tips") {
                            actions.compare(.commit(localTip), .commit(remoteTip))
                            section = .compare
                        }
                        Button("Preview merge") {
                            actions.previewMerge(.commit(localTip), .commit(remoteTip))
                            section = .compare
                        }
                    }
                    Text(
                        "Local \(abbreviated(localTip)) · remote \(abbreviated(remoteTip))"
                    )
                    .font(.caption.monospaced())
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
                }
            }
            .padding(.top, 6)
        }
    }

    private var operations: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 12) {
                Text("Operations are durable server records. Closing this workspace does not imply a remote operation stopped.")
                    .font(.caption).foregroundStyle(.secondary)
                switch state.operations {
                case let .loaded(list):
                    if list.operations.isEmpty {
                        ContentUnavailableView("No remote operations", systemImage: "list.bullet.rectangle", description: Text("Explicit Fetch, Publish, Push, and Pull actions will appear here."))
                    } else {
                        ForEach(list.operations.prefix(HistoryLimits.maximumOperations), id: \.id) { operation in
                            operationCard(operation)
                        }
                    }
                case .loading: ProgressView("Loading operations")
                case let .failed(error): errorCard(error)
                case .idle, .closed: Text("Operations are unavailable until history is active.").foregroundStyle(.secondary)
                }
            }
            .padding()
        }
    }

    private func operationCard(_ operation: HistoryDurableOperation) -> some View {
        GroupBox("\(operation.action.rawValue.capitalized) · \(operation.remote.rawValue)") {
            VStack(alignment: .leading, spacing: 6) {
                LabeledContent("State", value: operation.state.rawValue.capitalized)
                LabeledContent("Updated", value: operation.updatedAt.formatted(date: .abbreviated, time: .standard))
                if operation.cancelRequested { Text("Cancellation requested; wait for the durable result.").font(.caption).foregroundStyle(.secondary) }
                if let error = operation.error {
                    Text(error.message)
                        .font(.caption)
                        .foregroundStyle(LatticeTheme.failure)
                }
                if let result = operation.result, result.reconciledAfterInterrupt {
                    Text("Reconciled after interruption.").font(.caption).foregroundStyle(.secondary)
                }
                if !operation.state.isTerminal {
                    Button("Cancel operation", role: .destructive) { actions.cancelOperation(operation.id) }
                        .disabled(operation.cancelRequested || cancellationIsPending(operation.id))
                        .help(
                            operation.cancelRequested || cancellationIsPending(operation.id)
                                ? "A cancellation request is already pending"
                                : "Request cancellation of this history operation"
                        )
                }
            }
        }
    }

    private func errorCard(_ error: HistoryErrorState) -> some View {
        GroupBox("History error") {
            Label(error.message, systemImage: "exclamationmark.triangle")
            if error.isRetryable { Text("You can retry this explicit action after checking the reported condition.").font(.caption).foregroundStyle(.secondary) }
        }
    }

    @ViewBuilder private var mutationStatus: some View {
        switch state.mutation {
        case .idle, .closed:
            EmptyView()
        case .loading:
            ProgressView("Applying explicit history action")
                .controlSize(.small)
                .padding(.horizontal)
                .padding(.bottom, 8)
        case let .failed(error):
            Label(error.message, systemImage: "exclamationmark.triangle")
                .font(.caption)
                .foregroundStyle(.secondary)
                .padding(.horizontal)
                .padding(.bottom, 8)
        case let .loaded(receipt):
            Label(mutationMessage(receipt), systemImage: "checkmark.circle")
                .font(.caption)
                .foregroundStyle(.secondary)
                .padding(.horizontal)
                .padding(.bottom, 8)
        }
    }

    private func mutationMessage(_ receipt: HistoryMutationReceipt) -> String {
        switch receipt {
        case let .branchCreated(value):
            "Created branch \(value.branch.name.rawValue) at \(abbreviated(value.branch.tip))."
        case let .remoteConfigured(value):
            "Saved remote \(value.configuration.name.rawValue) revision \(value.configuration.revision)."
        case let .remoteRemoved(value):
            "Removed remote \(value.remote.rawValue)."
        case let .restoreAccepted(value):
            "Accepted fresh regeneration run \(value.restoredRunID.rawValue)."
        case let .operationAccepted(value):
            "Started \(value.action.rawValue) operation \(value.id.rawValue)."
        }
    }

    private func cancellationIsPending(_ operationID: HistoryOperationID) -> Bool {
        guard let truth = state.cancellationTruth[operationID] else { return false }
        switch truth {
        case .requesting, .requested:
            return true
        case .idle, .confirmed, .completedBeforeCancellation, .failed,
             .workspaceClosedOperationMayContinue:
            return false
        }
    }

    private func parentShape(_ parents: [HistoryOID]) -> String {
        switch parents.count {
        case 0: "root commit"
        case 1: "1 parent"
        default: "merge · \(parents.count) parents"
        }
    }

    private func exactIdentity(_ value: String) -> some View {
        Text(value)
            .fontDesign(.monospaced)
            .lineLimit(1)
            .truncationMode(.middle)
            .textSelection(.enabled)
            .help(value)
    }

    private var selectedCommit: HistoryOID? {
        if case let .commit(commit) = state.selection { return commit }
        if case let .loaded(details) = state.commit { return details.commit }
        return nil
    }

    private var selectionToken: String? {
        switch state.selection {
        case let .localBranch(branch): return "branch:\(branch.rawValue)"
        case let .commit(commit): return "commit:\(commit.rawValue)"
        default: return nil
        }
    }

    private func selectToken(_ token: String?) {
        guard let token else { return }
        if token.hasPrefix("branch:"), let branch = HistoryBranchName(String(token.dropFirst(7))) {
            actions.selectBranch(branch)
        } else if token.hasPrefix("commit:"), let commit = HistoryOID(String(token.dropFirst(7))) {
            actions.selectCommit(commit)
        }
    }

    private struct SelectorOption {
        let selector: HistorySelector
        let label: String
        var token: String {
            switch selector {
            case let .branch(branch): return "branch:\(branch.rawValue)"
            case let .commit(commit): return "commit:\(commit.rawValue)"
            }
        }
    }

    private var selectorOptions: [SelectorOption] {
        var result: [SelectorOption] = []
        if case let .loaded(branches) = state.branches {
            result.append(contentsOf: branches.branches.map { SelectorOption(selector: .branch($0.name), label: "Branch · \($0.name.rawValue)") })
        }
        if case let .loaded(log) = state.log {
            result.append(contentsOf: log.commits.map { SelectorOption(selector: .commit($0.OID), label: "Commit · \(abbreviated($0.OID))") })
        }
        if case let .loaded(remoteBranches) = state.remoteBranches {
            result.append(contentsOf: remoteBranches.branches.compactMap { status in
                status.remoteTip.map {
                    SelectorOption(
                        selector: .commit($0),
                        label: "Remote · \(remoteBranches.remote.rawValue)/\(status.branch.rawValue) · \(abbreviated($0))"
                    )
                }
            })
        }
        return Array(result.prefix(HistoryLimits.maximumBranches + HistoryLimits.maximumCommits))
    }

    private func selectedSelectorLabel(_ selector: HistorySelector?) -> String {
        guard let selector else { return "Choose a branch or commit" }
        switch selector {
        case let .branch(branch): return "Branch · \(branch.rawValue)"
        case let .commit(commit): return "Commit · \(abbreviated(commit))"
        }
    }

    private func pointerTruth(_ pointer: HistoryArtifactPointer) -> String {
        if pointer.availability.bytesInHistory { return "Recorded bytes are in history." }
        switch pointer.availability.localBackingState {
        case .retainedUnverified: return "Bytes are retained locally but unverified; not executable or measured."
        case .unavailable: return "Bytes are unavailable locally; this is a pointer only."
        }
    }

    private func capabilityExplanation(_ remote: HistoryRemoteConfiguration) -> String {
        switch remote.capability {
        case "authentication_required": return "This remote requires an explicit noninteractive credential capability that is not available here."
        case "capability_unavailable": return "This transport is configured but unavailable on this runtime."
        default: return "Remote synchronization is unavailable for this configuration."
        }
    }

    private func remoteActionLabel(_ action: HistoryRemoteAction) -> String { action.rawValue.capitalized }

    private var restoreConfirmationMessage: String {
        guard let prompt = pendingRestore else { return "" }
        return "Restore commit \(abbreviated(prompt.commit)) on new branch \(prompt.branch.rawValue). This creates a fresh regeneration run; it does not rewind history or make prior derived bytes executable, measured, or approved."
    }

    private var remoteConfirmationMessage: String {
        guard let prompt = pendingRemoteAction else { return "" }
        let revision = "Remote configuration revision \(prompt.remote.revision)."
        let tips: String
        if let status = prompt.status {
            let local = status.localTip.map(abbreviated) ?? "none"
            let remote = status.remoteTip.map(abbreviated) ?? "none"
            tips = "Branch \(status.branch.rawValue): expected local tip \(local), expected remote tip \(remote)."
        } else {
            tips = "All bounded design branches will be considered; no local branch is changed by Fetch."
        }
        switch prompt.action {
        case .fetch:
            return "\(revision) \(tips) Fetch admits remote objects through isolated verification and updates only remote-tracking refs."
        case .publish:
            return "\(revision) \(tips) Publish creates that remote branch only while the exact local tip and remote revision still match."
        case .push:
            return "\(revision) \(tips) Push is lease-checked and fast-forward only. No force push is available."
        case .pull:
            return "\(revision) \(tips) Pull fast-forwards only from a verified descendant. Divergence mutates neither branch and never publishes a merge."
        }
    }

    private func canStart(
        _ action: HistoryRemoteAction,
        on remote: HistoryRemoteConfiguration,
        status: HistoryRemoteBranchStatus?
    ) -> Bool {
        remote.capability == "available"
            && remoteOperationRequest(action, remote: remote, status: status) != nil
    }

    private func remoteDisabledReason(
        _ action: HistoryRemoteAction,
        remote: HistoryRemoteConfiguration,
        status: HistoryRemoteBranchStatus?
    ) -> String {
        if remote.capability != "available" {
            return capabilityExplanation(remote)
        }
        guard action != .fetch else { return "Fetch remote design branches explicitly" }
        guard let status else {
            return "Inspect remote branches first so the exact lease and tips are visible."
        }
        switch action {
        case .fetch:
            return "Fetch this remote explicitly"
        case .publish:
            return status.state == .unpublished
                ? "Publish the exact local tip as a new remote branch"
                : "Publish is available only when the remote branch does not exist."
        case .push:
            return status.state == .ahead
                ? "Push the local fast-forward with the displayed remote-tip lease"
                : "Push is available only when the local branch is strictly ahead."
        case .pull:
            return status.state == .behind
                ? "Fast-forward the local branch from the displayed verified remote tip"
                : "Pull is available only when the local branch is strictly behind; divergence requires comparison."
        }
    }

    private func preferredRemoteStatus(
        for remote: HistoryRemoteName
    ) -> HistoryRemoteBranchStatus? {
        guard case let .loaded(list) = state.remoteBranches,
              list.remote == remote
        else { return nil }
        if case let .remoteBranch(selectedRemote, selectedBranch) = state.selection,
           selectedRemote == remote
        {
            return list.branches.first { $0.branch == selectedBranch }
        }
        guard case let .loaded(overview) = state.overview else { return nil }
        return list.branches.first { $0.branch == overview.activeBranch }
    }

    private func configuredRevision(for name: HistoryRemoteName) -> UInt64? {
        guard case let .loaded(list) = state.remotes else { return nil }
        return list.remotes.first { $0.name == name }?.revision
    }

    private func startRemote(_ prompt: RemoteActionPrompt) {
        guard let request = remoteOperationRequest(
            prompt.action,
            remote: prompt.remote,
            status: prompt.status
        ) else { return }
        actions.startRemoteOperation(prompt.remote.name, prompt.action, request)
    }

    private func remoteOperationRequest(
        _ action: HistoryRemoteAction,
        remote: HistoryRemoteConfiguration,
        status: HistoryRemoteBranchStatus?
    ) -> HistoryOperationRequest? {
        switch action {
        case .fetch:
            return HistoryOperationRequest(
                action: action,
                branch: status?.branch,
                prune: false,
                expectedRemoteRevision: remote.revision,
                expectedRemoteTip: nil,
                expectedLocalTip: nil
            )
        case .publish:
            guard
                let status,
                status.state == .unpublished,
                let localTip = status.localTip,
                status.remoteTip == nil
            else { return nil }
            return HistoryOperationRequest(
                action: action,
                branch: status.branch,
                prune: false,
                expectedRemoteRevision: remote.revision,
                expectedRemoteTip: nil,
                expectedLocalTip: localTip
            )
        case .push:
            guard
                let status,
                status.state == .ahead,
                let localTip = status.localTip,
                let remoteTip = status.remoteTip
            else { return nil }
            return HistoryOperationRequest(
                action: action,
                branch: status.branch,
                prune: false,
                expectedRemoteRevision: remote.revision,
                expectedRemoteTip: remoteTip,
                expectedLocalTip: localTip
            )
        case .pull:
            guard
                let status,
                status.state == .behind,
                let localTip = status.localTip,
                status.remoteTip != nil
            else { return nil }
            return HistoryOperationRequest(
                action: action,
                branch: status.branch,
                prune: false,
                expectedRemoteRevision: remote.revision,
                expectedRemoteTip: nil,
                expectedLocalTip: localTip
            )
        }
    }
}

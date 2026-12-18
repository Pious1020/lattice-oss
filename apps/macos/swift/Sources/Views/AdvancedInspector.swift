import AppKit
import SwiftUI

enum AssistantDraftIntent: Equatable {
    case message(String)
    case search(String)
    case attach
    case help
    case unknown(String)

    static func parse(_ draft: String) -> AssistantDraftIntent {
        let trimmed = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.hasPrefix("/") else { return .message(trimmed) }
        let components = trimmed.split(
            maxSplits: 1,
            whereSeparator: { $0.isWhitespace }
        )
        let command = components.first.map(String.init)?.lowercased() ?? ""
        let argument = components.count > 1
            ? String(components[1]).trimmingCharacters(in: .whitespacesAndNewlines)
            : ""
        switch command {
        case "/search": return .search(argument)
        case "/attach": return .attach
        case "/help": return .help
        default: return .unknown(command)
        }
    }
}

private struct AssistantSlashCommand: Identifiable {
    let name: String
    let detail: String
    let symbol: String
    var id: String { name }
}

private struct AssistantExample: Identifiable {
    let title: String
    let detail: String
    let prompt: String
    var id: String { title }
}

enum InspectorTab: String, CaseIterable, Identifiable {
    case assistant = "Assistant"
    case details = "Details"
    case evidence = "Evidence"
    case history = "History"
    var id: String { rawValue }

    /// Xcode's inspector switches sections with icons, not words: it keeps a
    /// narrow pane narrow and stops the selected segment from becoming a
    /// wide block of accent colour.
    var symbolName: String {
        switch self {
        case .assistant: "bubble.left.and.text.bubble.right"
        case .details: "doc.text"
        case .evidence: "checkmark.seal"
        case .history: "clock"
        }
    }
}

struct AdvancedInspector: View {
    @ObservedObject var store: WorkspaceStore
    @State private var visibleMessageLimit = 200
    @Environment(\.openSettings) private var openSettings
    @Environment(\.latticeTextScale) private var textScale
    @State private var commandFeedback: String?
    @State private var ratedMessages: [String: Bool] = [:]
    @State private var showsModelOptions = false
    let openHistory: @MainActor @Sendable () -> Void

    init(store: WorkspaceStore, openHistory: @escaping @MainActor @Sendable () -> Void = {}) {
        self.store = store
        self.openHistory = openHistory
        let fixture = ProcessInfo.processInfo.environment["LATTICE_UI_FIXTURE"]?.lowercased()
        _showsModelOptions = State(initialValue: fixture?.contains("model-options") == true)
    }

    var body: some View {
        VStack(spacing: 0) {
            LatticeIconTabStrip(
                selection: $store.inspectorTab,
                symbol: \.symbolName,
                title: \.rawValue
            )
            .padding(.horizontal, LatticeMetrics.spacingS)
            .padding(.vertical, LatticeMetrics.spacingXS)
            Divider()
            Group {
                switch store.inspectorTab {
                case .assistant: assistant
                case .details: details
                case .evidence: EvidenceInspector(store: store)
                case .history:
                    HistoryInspector(
                        state: store.history,
                        actions: historyActions
                    )
                }
            }
        }
        // `.inspector` owns the floating system chrome. Do not recreate that
        // container with a material, stroke, or opaque pane around reading content;
        // the only custom Liquid Glass remains on interactive controls below.
        .padding(LatticeMetrics.spacingM)
    }

    private var assistantAvailabilityTitle: String {
        switch store.assistantAvailability {
        case let .ready(model):
            model.isEmpty ? "Assistant ready" : "Assistant ready · \(model)"
        case .connecting:
            "Connecting to generation server"
        case .localOnly:
            "Local inspection only"
        case .unavailable, .offline:
            "Generation unavailable"
        }
    }

    private var configuredServerAddress: String {
        (try? RuntimeEndpoint.resolve().absoluteString) ?? RuntimeEndpoint.fallback
    }

    private var configuredServerIsLocal: Bool {
        guard let url = try? RuntimeEndpoint.resolve(),
              let host = url.host?.lowercased()
        else {
            return false
        }
        return ["localhost", "127.0.0.1", "::1", "[::1]"].contains(host)
    }

    private var offlineAssistantBanner: some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingS) {
            Label(assistantAvailabilityTitle, systemImage: "network.slash")
                .font(.callout.weight(.semibold))
            Text(offlineAssistantExplanation)
                .font(.caption)
                .foregroundStyle(LatticeTheme.secondary)
                .lineLimit(6)

            if configuredServerIsLocal,
               store.assistantAvailability != .connecting
            {
                Text("Start from a source checkout: uv run --no-sync lattice api --port 8000")
                    .font(.caption.monospaced())
                    .foregroundStyle(LatticeTheme.secondary)
                    .lineLimit(2)
                    .textSelection(.enabled)
            }

            HStack(spacing: LatticeMetrics.spacingS) {
                offlineAssistantActions
            }
        }
        .padding(LatticeMetrics.spacingM)
        .background(
            LatticeTheme.surfaceRaised,
            in: RoundedRectangle(
                cornerRadius: LatticeMetrics.radiusM,
                style: .continuous
            )
        )
        .padding(.horizontal, LatticeMetrics.spacingS)
        .padding(.vertical, LatticeMetrics.spacingXS)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(
            "Generation unavailable. Tried \(configuredServerAddress). "
                + "The prompt has not been submitted."
        )
    }

    @ViewBuilder
    private var offlineAssistantActions: some View {
        Button("Server…") { openSettings() }
            .buttonStyle(.borderless)
        if configuredServerIsLocal {
            Button("Copy Command") {
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(
                    "uv run --no-sync lattice api --port 8000",
                    forType: .string
                )
            }
            .buttonStyle(.borderless)
        }
        Button("Import STL…") {
            store.perform { await $0.importSTLFromPanel() }
        }
        .buttonStyle(.borderless)
    }

    private var offlineAssistantExplanation: String {
        switch store.assistantAvailability {
        case .connecting:
            return "Checking \(configuredServerAddress). Prompt submission stays disabled until the server responds."
        case .localOnly:
            return "This build can inspect local models, but no generation server is configured. Drafts stay on this Mac and are not submitted."
        case .unavailable, .offline:
            let requirement = configuredServerIsLocal
                ? "This DMG has no server. Start one or choose another address."
                : "Start that server or choose another address."
            return "Cannot reach \(configuredServerAddress). \(requirement) Draft not submitted. Import STL remains available."
        case .ready:
            return "The generation server is ready."
        }
    }

    private var historyActions: HistoryViewActions {
        var actions = store.historyViewActions
        actions.openWorkspace = openHistory
        return actions
    }

    private var assistant: some View {
        VStack(spacing: 0) {
            HStack {
                Label(
                    assistantAvailabilityTitle,
                    systemImage: store.assistantAvailability.isInteractive
                        ? "checkmark.circle"
                        : "exclamationmark.triangle"
                )
                .font(.caption)
                .foregroundStyle(
                    store.assistantAvailability.isInteractive
                        ? LatticeTheme.secondary
                        : LatticeTheme.warning
                )
                .accessibilityLabel(
                    "Assistant status: \(assistantAvailabilityTitle)"
                )
                Spacer()
                if store.chat.activeTurnID != nil,
                   store.chat.searchPermission.state == "exhausted",
                   store.assistantCapabilities.canReconnect
                {
                    Button("Reconnect") {
                        store.perform { await $0.reconnectAssistantTurn() }
                    }
                    .buttonStyle(.link)
                    .accessibilityHint("Replays this turn after the last received assistant event")
                }
                if !store.assistantAvailability.isInteractive {
                    Button("Change Server") { openSettings() }
                        .buttonStyle(.link)
                }
            }
            .padding(.horizontal, LatticeMetrics.spacingM)
            .padding(.top, LatticeMetrics.spacingXS)
            if !store.assistantAvailability.isInteractive {
                offlineAssistantBanner
            }
            if store.chat.activeTurnID != nil || store.turnTelemetry != nil {
                TurnStatusCluster(
                    telemetry: store.turnTelemetry,
                    isActive: store.chat.activeTurnID != nil,
                    authoritativeLabel: currentActivityTitle
                )
                .padding(.horizontal, LatticeMetrics.spacingS)
                .padding(.vertical, LatticeMetrics.spacingXS)
            }
            if store.turnTelemetry?.phase == .failed {
                HStack(spacing: LatticeMetrics.spacingS) {
                    Button("Adjust Request") {
                        prepareComposer("Adjust this request: ")
                    }
                    Button("Import Model…") {
                        store.perform { await $0.importSTLFromPanel() }
                    }
                }
                .buttonStyle(.borderless)
                .padding(.horizontal, LatticeMetrics.spacingM)
                .padding(.bottom, LatticeMetrics.spacingXS)
                .accessibilityLabel("Recovery actions")
            }
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 28) {
                    if store.chat.messages.count > visibleMessageLimit {
                        Button("Show earlier messages") {
                            visibleMessageLimit = min(
                                store.chat.messages.count,
                                visibleMessageLimit + 200
                            )
                        }
                        .buttonStyle(.link)
                    }
                    ForEach(
                        store.chat.messages
                            .suffix(visibleMessageLimit)
                            .filter { $0.role != .status }
                    ) { message in
                        chatMessage(message)
                    }
                    if !visibleStatusMessages.isEmpty {
                        compactRunLog(visibleStatusMessages)
                    }
                    if store.chat.messages.isEmpty {
                        assistantEmptyState
                    }
                }
                .padding(LatticeMetrics.spacingM)
            }
            .scrollEdgeEffectStyle(.automatic, for: .top)
            Divider()
            if let clarification = store.chat.pendingClarification {
                blockingAdvancedComposer(clarification)
            } else {
                advancedComposer
                    .frame(height: advancedComposerHeight)
                    .clipped()
            }
        }
    }

    private func chatMessage(_ message: ChatMessage) -> some View {
        HStack(alignment: .top, spacing: 0) {
            if message.role == .user {
                Spacer(minLength: LatticeMetrics.spacingXL)
            }
            VStack(alignment: .leading, spacing: LatticeMetrics.spacingS) {
                if message.role != .user && message.role != .assistant {
                    Text(roleTitle(message.role))
                        .font(.caption.weight(.medium))
                        .foregroundStyle(LatticeTheme.secondary)
                }

                Text(displayText(message))
                    .font(message.role == .assistant
                        ? .system(size: 15.5, weight: .regular)
                        : .system(size: 14, weight: .regular))
                    .lineSpacing(message.role == .assistant ? 8 : 2)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)

                ForEach(message.citations) { citation in
                    if let url = citation.url {
                        Button {
                            NSWorkspace.shared.open(url)
                        } label: {
                            citationLabel(citation)
                        }
                        .buttonStyle(.link)
                        .font(.caption)
                        .accessibilityHint("Opens the cited source in your default browser")
                    } else {
                        VStack(alignment: .leading, spacing: 2) {
                            citationLabel(citation)
                            Label("Link unavailable or unsafe", systemImage: "exclamationmark.shield")
                                .font(.caption2)
                        }
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    }
                }

                if let clarification = message.clarification,
                   !clarification.isResolved
                {
                    if !store.assistantCapabilities.canClarify {
                        Label(
                            "Reply in the composer to continue this clarification.",
                            systemImage: "info.circle"
                        )
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    }
                    ViewThatFits(in: .horizontal) {
                        HStack {
                            ForEach(clarification.options, id: \.self) { option in
                                clarificationButton(option)
                            }
                        }
                        VStack(alignment: .leading) {
                            ForEach(clarification.options, id: \.self) { option in
                                clarificationButton(option)
                            }
                        }
                    }
                }

                ForEach(message.artifacts) { artifact in
                    Label(
                        "\(artifact.name) · assistant-reported status: \(artifact.resultTruth)",
                        systemImage: "shippingbox"
                    )
                    .font(.caption)
                }

                if message.role == .assistant, !message.isStreaming {
                    responseActions(for: message)
                }
            }
            .padding(.horizontal, message.role == .user ? LatticeMetrics.spacingM : 0)
            .padding(.vertical, message.role == .user ? LatticeMetrics.spacingS : 0)
            .background(
                message.role == .user ? LatticeTheme.surfaceRaised : .clear,
                in: RoundedRectangle(cornerRadius: 18, style: .continuous)
            )
            .modifier(ChatMessageMeasure(role: message.role))
            .accessibilityElement(children: .contain)

            if message.role != .user {
                Spacer(minLength: LatticeMetrics.spacingS)
            }
        }
        .frame(maxWidth: .infinity, alignment: message.role == .user ? .trailing : .leading)
    }

    private func responseActions(for message: ChatMessage) -> some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
            HStack(spacing: LatticeMetrics.spacingXXS) {
                responseAction(symbol: "document.on.document", label: "Copy Response") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(displayText(message), forType: .string)
                }
                responseAction(symbol: "arrow.triangle.branch", label: "Branch from Response") {
                    store.reduceChat(.setDraft("Continue from this response:\n\n\(displayText(message))\n\n"))
                    store.focusAssistantComposer()
                }
            }
            feedbackActions(for: message)
        }
        .foregroundStyle(LatticeTheme.secondary)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Response actions and feedback")
    }

    @ViewBuilder
    private func feedbackActions(for message: ChatMessage) -> some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
            if messageProducedGeometry(message) {
                feedbackAction(
                    title: "Report incorrect measurement",
                    symbol: "ruler"
                ) {
                    ratedMessages[message.id] = false
                    prepareComposer("The generated geometry has an incorrect measurement: ")
                }
                feedbackAction(
                    title: "Report wrong interpretation",
                    symbol: "arrow.triangle.branch"
                ) {
                    ratedMessages[message.id] = false
                    prepareComposer("The generated geometry misinterpreted my request: ")
                }
            } else if messageRepresentsFailedTurn(message) {
                feedbackAction(
                    title: "This should have worked",
                    symbol: "exclamationmark.bubble"
                ) {
                    ratedMessages[message.id] = false
                    prepareComposer("This request should have worked because: ")
                }
                feedbackAction(
                    title: "The request was misread",
                    symbol: "text.bubble"
                ) {
                    ratedMessages[message.id] = false
                    prepareComposer("The assistant misread this request: ")
                }
            } else {
                feedbackAction(
                    title: "Response was useful",
                    symbol: ratedMessages[message.id] == true
                        ? "checkmark.circle.fill"
                        : "checkmark.circle",
                    selected: ratedMessages[message.id] == true
                ) {
                    ratedMessages[message.id] = ratedMessages[message.id] == true ? nil : true
                }
                feedbackAction(
                    title: "The request was misread",
                    symbol: "text.bubble"
                ) {
                    ratedMessages[message.id] = false
                    prepareComposer("The assistant misread this request: ")
                }
            }
        }
    }

    private func messageProducedGeometry(_ message: ChatMessage) -> Bool {
        if !message.artifacts.isEmpty { return true }
        let lastAssistantID = store.chat.messages.last(where: { $0.role == .assistant })?.id
        return message.id == lastAssistantID && !store.chat.artifacts.isEmpty
    }

    private func messageRepresentsFailedTurn(_ message: ChatMessage) -> Bool {
        let lastAssistantID = store.chat.messages.last(where: { $0.role == .assistant })?.id
        return message.id == lastAssistantID && store.turnTelemetry?.phase == .failed
    }

    private func feedbackAction(
        title: String,
        symbol: String,
        selected: Bool = false,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            Label(title, systemImage: symbol)
                .font(.caption)
                .fontWeight(selected ? .semibold : .regular)
        }
        .buttonStyle(.borderless)
        .accessibilityLabel(title)
    }

    private func responseAction(
        symbol: String,
        label: String,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            Image(systemName: symbol)
                .frame(width: 24, height: 24)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(label)
        .accessibilityLabel(label)
    }

    private func messageSymbol(_ role: ChatRole) -> String {
        switch role {
        case .assistant: "sparkles"
        case .tool: "wrench.and.screwdriver"
        case .status: "waveform.path.ecg"
        case .clarification: "questionmark"
        case .user: "person"
        }
    }

    private var assistantEmptyState: some View {
        // Xcode's empty and template states are a small bold heading, one line
        // of grey explanation, and a hairline-divided list of dense rows. No
        // oversized display type, no bordered cards, and no color until you
        // move the pointer onto a row.
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingM) {
            VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
                Text("What are we building?")
                    .latticeText(.section)
                Text("Describe a part, ask an engineering question, or start from one of these.")
                    .latticeText(.secondary)
                    .foregroundStyle(LatticeTheme.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            VStack(spacing: 0) {
                ForEach(Array(examplePrompts.enumerated()), id: \.element.id) { index, example in
                    if index > 0 {
                        LatticeTheme.separator.frame(height: LatticeMetrics.hairline)
                    }
                    Button {
                        store.reduceChat(.setDraft(example.prompt))
                        store.focusAssistantComposer()
                    } label: {
                        HStack(spacing: LatticeMetrics.spacingS) {
                            Text(example.title)
                                .latticeText(.body)
                                .lineLimit(1)
                            Spacer(minLength: LatticeMetrics.spacingS)
                            Text(example.detail)
                                .latticeText(.caption)
                                .foregroundStyle(LatticeTheme.secondary)
                                .lineLimit(1)
                        }
                        .padding(.vertical, LatticeMetrics.spacingXS)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(LatticeRowButtonStyle())
                    .help(example.prompt)
                    .accessibilityLabel("Start from example: \(example.prompt)")
                }
            }

            Text("Type / for commands")
                .latticeText(.caption)
                .foregroundStyle(LatticeTheme.tertiary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.vertical, LatticeMetrics.spacingS)
    }

    private var examplePrompts: [AssistantExample] {
        [
            AssistantExample(
                title: "Compressor wheel",
                detail: "11 + 11 blades · 54 mm exducer",
                prompt: "Design a turbocharger compressor wheel with 11 main and 11 splitter blades, a 54 mm exducer diameter, and 30 degrees of backsweep at the tip."
            ),
            AssistantExample(
                title: "Planetary gearset",
                detail: "24/18/60 T · module 1.5",
                prompt: "Design a helical planetary gearset: 24-tooth sun, three 18-tooth planets, 60-tooth ring, module 1.5, 20 degree pressure angle, 15 degree helix."
            ),
            AssistantExample(
                title: "Exhaust manifold",
                detail: "4 into 1 · 42 mm primaries",
                prompt: "Design a 4-into-1 exhaust manifold with 42 mm primaries of equal length within 15 mm, merging into a 63 mm collector."
            ),
            AssistantExample(
                title: "Connecting rod",
                detail: "145 mm centres · I-beam",
                prompt: "Design a connecting rod with 145 mm centre distance, a 52 mm big end bore, a 22 mm small end bore, and an I-beam web."
            ),
        ]
    }

    private var currentActivityTitle: String {
        store.chat.activities.reversed().compactMap { activity in
            guard !activity.isComplete else { return nil }
            return userFacingStatusText(activity.title)
        }.first
            ?? store.chat.messages.reversed().compactMap { message in
                guard message.role == .status else { return nil }
                return userFacingStatusText(message.text)
            }.first
            ?? "Waiting for the next server update"
    }

    private var visibleStatusMessages: [ChatMessage] {
        store.chat.messages
            .suffix(visibleMessageLimit)
            .filter { $0.role == .status && shouldDisplayMessage($0) }
    }

    private func compactRunLog(_ messages: [ChatMessage]) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Label("Run log", systemImage: "terminal")
                .font(.caption.weight(.semibold))
                .foregroundStyle(LatticeTheme.secondary)
            ForEach(Array(messages.enumerated()), id: \.element.id) { index, message in
                HStack(alignment: .firstTextBaseline, spacing: LatticeMetrics.spacingS) {
                    Text((index + 1).formatted(.number.precision(.integerLength(2))))
                        .foregroundStyle(LatticeTheme.tertiary)
                    Text(userFacingStatusText(message.text) ?? "Status unavailable")
                        .foregroundStyle(LatticeTheme.secondary)
                }
                .font(.caption.monospaced())
                .textSelection(.enabled)
            }
        }
        .padding(.vertical, LatticeMetrics.spacingXS)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Run log")
    }

    private func roleTitle(_ role: ChatRole) -> String {
        switch role {
        case .user: "You"
        case .assistant: "Lattice Assistant"
        case .tool: "Tool"
        case .status: "Status"
        case .clarification: "Question"
        }
    }

    private func shouldDisplayMessage(_ message: ChatMessage) -> Bool {
        guard message.role == .status else { return true }
        return userFacingStatusText(message.text) != nil
    }

    private func userFacingStatusText(_ rawValue: String) -> String? {
        let value = rawValue.trimmingCharacters(in: .whitespacesAndNewlines)
        switch value.lowercased() {
        case "", "intake_recorded":
            return nil
        case "planning", "plan_started":
            return "Planning the design"
        case "building", "generation_started":
            return "Building native geometry"
        case "verifying", "verification_started":
            return "Checking requirements"
        case "searching":
            return "Searching allowed sources"
        case "starting an engineering tool":
            return "Starting engineering tool"
        case "failed":
            return "Tool attempt failed"
        case "pass", "passed":
            return "Tool step completed"
        case "validation completed":
            return "Validation completed"
        case "completed":
            return "Report ready"
        case "canceled", "cancelled":
            return "The turn was canceled"
        default:
            let isMachineIdentifier = value.allSatisfy {
                $0.isLowercase || $0.isNumber || $0 == "_"
            } && value.contains("_")
            if isMachineIdentifier {
                #if DEBUG
                assertionFailure("Unmapped assistant status identifier: \(value)")
                #endif
                return nil
            }
            return value
        }
    }

    private func displayText(_ message: ChatMessage) -> String {
        let text = message.text.trimmingCharacters(in: .whitespacesAndNewlines)
        if message.role == .status {
            return userFacingStatusText(text) ?? ""
        }
        if !text.isEmpty { return text }
        if let prompt = message.clarification?.prompt.trimmingCharacters(in: .whitespacesAndNewlines),
           !prompt.isEmpty {
            return prompt
        }
        if message.role == .clarification {
            return "A design detail is needed. Describe the missing requirement in the composer."
        }
        return message.isStreaming ? "Waiting for the first response…" : "No response text was provided. Try again or revise the request."
    }

    private func citationLabel(_ citation: ChatCitation) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Label(
                [citation.title, citation.domain, citation.date]
                    .compactMap { $0 }
                    .filter { !$0.isEmpty }
                    .joined(separator: " · "),
                systemImage: "link"
            )
            if let claim = citation.claim, !claim.isEmpty {
                Text(claim).foregroundStyle(.secondary)
            }
            citationTruthLabel(citation)
                .font(.caption2)
                .foregroundStyle(citation.hasConflict ? LatticeTheme.warning : LatticeTheme.secondary)
        }
        .multilineTextAlignment(.leading)
    }

    private func citationTruthLabel(_ citation: ChatCitation) -> Label<Text, Image> {
        if citation.hasConflict {
            return Label("Conflicting retrieved source · verify before use", systemImage: "exclamationmark.triangle")
        }
        if citation.verificationState == .independentlyVerified {
            return Label("Retrieved source claim · independently verified", systemImage: "checkmark.shield")
        }
        return Label("Retrieved source · not measured geometry", systemImage: "shield.lefthalf.filled")
    }

    private func clarificationButton(_ option: String) -> some View {
        let isSelected = store.chat.pendingClarification?.answer == option
        return Button {
            store.reduceChat(.answerClarification(option))
            store.reduceChat(.setDraft(option))
            store.focusAssistantComposer()
        } label: {
            Label(option, systemImage: isSelected ? "largecircle.fill.circle" : "circle")
        }
        .disabled(!store.assistantCapabilities.canClarify || store.pendingClarificationSubmissionID != nil)
        .help(
            store.pendingClarificationSubmissionID != nil
                ? "Wait for the current clarification answer to finish sending"
                : (store.assistantCapabilities.canClarify
                    ? "Use this answer as an editable starting point"
                    : "This Assistant does not support clarification answers")
        )
        .accessibilityLabel(option)
        .accessibilityValue(isSelected ? "Selected" : "Not selected")
        .accessibilityAddTraits(isSelected ? .isSelected : [])
        .accessibilityHint("Places this answer in the shared composer so you can review and send it")
    }

    private func blockingAdvancedComposer(_ clarification: ClarificationRequest) -> some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingS) {
            Label("Waiting on you", systemImage: "questionmark.circle")
                .latticeText(.section)
                .foregroundStyle(LatticeTheme.accent)
            Text(clarification.prompt)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
                .accessibilityLabel("Blocking question: \(clarification.prompt)")

            if !clarification.options.isEmpty {
                VStack(alignment: .leading, spacing: LatticeMetrics.spacingXS) {
                    ForEach(clarification.options, id: \.self) { option in
                        clarificationButton(option)
                    }
                }
                .accessibilityElement(children: .contain)
                .accessibilityLabel(
                    clarification.answer == nil
                        ? "Answer options. No option is selected."
                        : "Answer options. \(clarification.answer ?? "") is selected."
                )
            }

            HStack(alignment: .bottom, spacing: LatticeMetrics.spacingXS) {
                attachmentMenu

                AppKitComposer(
                    text: Binding(
                        get: { store.chat.draft },
                        set: { store.reduceChat(.setDraft($0)) }
                    ),
                    focusGeneration: store.forgeFocusGeneration,
                    onSend: sendAssistant,
                    onPasteFiles: store.addAttachments
                )
                .frame(height: 54)

                Button("Send Answer", action: sendAssistant)
                    .buttonStyle(.bordered)
                    .accessibilityLabel("Send")
                    .keyboardShortcut(.return, modifiers: [.command])
                    .disabled(!store.canSendAssistant)
                    .help(assistantSendHelp)
            }

            Text("No answer is selected by default. Type or choose an option, then send.")
                .latticeText(.caption)
                .foregroundStyle(LatticeTheme.secondary)
            Text("Type / for commands")
                .latticeText(.caption)
                .foregroundStyle(LatticeTheme.tertiary)
        }
        .padding(LatticeMetrics.spacingM)
        .background(
            LatticeTheme.surfaceElevated,
            in: RoundedRectangle(cornerRadius: 26, style: .continuous)
        )
        .latticeGlass(cornerRadius: 26)
        .padding(LatticeMetrics.spacingS)
    }

    private var advancedComposerHeight: Double {
        let base = !store.attachments.isEmpty || !matchingSlashCommands.isEmpty ? 278.0 : 132.0
        return base * textScale
    }

    private var advancedComposer: some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingXS) {
            if !matchingSlashCommands.isEmpty {
                slashCommandMenu
                    .transition(.opacity.combined(with: .move(edge: .bottom)))
            }
            if let query = store.chat.searchPermission.queryDisclosure {
                Label("\(searchStateTitle): \(query)", systemImage: "magnifyingglass")
                    .font(.caption)
                    .foregroundStyle(LatticeTheme.secondary)
                    .textSelection(.enabled)
            }

            VStack(spacing: LatticeMetrics.spacingS) {
                if !store.attachments.isEmpty {
                    AttachmentChips(store: store)
                }

                ZStack(alignment: .topLeading) {
                    AppKitComposer(
                        text: Binding(
                            get: { store.chat.draft },
                            set: { newValue in
                                store.reduceChat(.setDraft(newValue))
                                if !newValue.trimmingCharacters(in: .whitespacesAndNewlines)
                                    .hasPrefix("/")
                                {
                                    commandFeedback = nil
                                }
                            }
                        ),
                        focusGeneration: store.forgeFocusGeneration,
                        onSend: sendAssistant,
                        onPasteFiles: store.addAttachments
                    )
                    .frame(height: 54)

                    if store.chat.draft.isEmpty {
                        Text("Message Lattice…")
                            .font(.system(size: 14.5))
                            .foregroundStyle(LatticeTheme.placeholder)
                            .padding(.horizontal, LatticeMetrics.spacingXXS)
                            .padding(.vertical, 3)
                            .allowsHitTesting(false)
                            .accessibilityHidden(true)
                    }
                }
                .frame(height: 88)
                .overlay(alignment: .top) {
                    composerControls
                        .padding(.top, 58)
                }

                if let commandFeedback {
                    Text(commandFeedback)
                        .font(.caption)
                        .foregroundStyle(LatticeTheme.warning)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .textSelection(.enabled)
                } else if !matchingSlashCommands.isEmpty {
                    Text("Choose a command")
                        .font(.caption)
                        .foregroundStyle(LatticeTheme.secondary)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            .frame(
                height: store.attachments.isEmpty ? 88 : 234,
                alignment: .top
            )
            .clipped()
            .padding(.horizontal, LatticeMetrics.spacingM)
            .padding(.vertical, LatticeMetrics.spacingS)
            .background(
                LatticeTheme.surfaceElevated,
                in: RoundedRectangle(cornerRadius: 26, style: .continuous)
            )
            .latticeGlass(cornerRadius: 26)

            Text("Type / for commands")
                .font(.caption)
                .foregroundStyle(LatticeTheme.tertiary)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(LatticeMetrics.spacingS)
    }

    private var composerControls: some View {
        HStack(spacing: LatticeMetrics.spacingXS) {
            attachmentMenu

            Button {
                openSettings()
            } label: {
                Image(systemName: "gearshape")
                    .frame(width: 24, height: 24)
            }
            .buttonStyle(.plain)
            .foregroundStyle(LatticeTheme.secondary)
            .help("Open Assistant settings")
            .accessibilityLabel("Assistant Settings")

            if store.chat.activeTurnID != nil {
                ProgressView()
                    .controlSize(.small)
                    .help("Assistant is working")
                    .accessibilityLabel("Assistant working")
            }

            modelChip

            Spacer(minLength: 0)

            Button {
                commandFeedback = "Use Start Dictation in the Edit menu for voice input."
                store.focusAssistantComposer()
            } label: {
                Image(systemName: "mic")
                    .frame(width: 24, height: 24)
            }
            .buttonStyle(.plain)
            .foregroundStyle(LatticeTheme.secondary)
            .help("Use macOS Dictation")
            .accessibilityLabel("Voice Input")

            composerAction
        }
    }

    private var attachmentMenu: some View {
        Menu {
            Section {
                Button("Files and Folders…") {
                    store.perform { await $0.chooseAttachments() }
                }
                Button("Attach from Finder…") {
                    store.perform { await $0.chooseAttachments() }
                }
                Button("Work in a Project") {
                    prepareComposer("Work in this project: ")
                }
                Button("Goal") {
                    prepareComposer("Goal: ")
                }
                Button("Plan Mode") {
                    prepareComposer("Plan this design before generating: ")
                }
                Button("Record a Skill") {
                    prepareComposer("Record this reusable workflow: ")
                }
            }
            Section("Plugins") {
                Button(store.chat.searchPermission.allowed ? "Disable Web Search" : "Enable Web Search") {
                    store.reduceChat(.setSearchPermission(!store.chat.searchPermission.allowed))
                }
                .disabled(!store.assistantCapabilities.canSearch)
            }
        } label: {
            Image(systemName: "plus")
                .frame(width: 24, height: 24)
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .foregroundStyle(LatticeTheme.secondary)
        .help("Add files, context, or a working mode")
        .accessibilityLabel("Attach Files")
    }

    private var modelChip: some View {
        Button {
            showsModelOptions.toggle()
        } label: {
            HStack(spacing: LatticeMetrics.spacingXXS) {
                Image(systemName: "bolt.fill")
                    .font(.caption2)
                Text(modelDisplayName)
                    .font(.caption.weight(.medium))
                    .lineLimit(1)
                Image(systemName: "chevron.down")
                    .font(.caption2)
            }
            .padding(.horizontal, LatticeMetrics.spacingXS)
            .padding(.vertical, LatticeMetrics.spacingXXS)
            .background(LatticeTheme.surfaceRaised, in: Capsule())
        }
        .buttonStyle(.plain)
        .help("Show model, effort, and speed")
        .accessibilityLabel("Model Options, \(modelDisplayName)")
        .popover(isPresented: $showsModelOptions, arrowEdge: .top) {
            modelOptions
        }
    }

    private var modelOptions: some View {
        VStack(spacing: 0) {
            modelOptionRow("Model", value: modelDisplayName)
            Divider()
            modelOptionRow("Effort", value: "Server managed")
            Divider()
            modelOptionRow("Speed", value: "Server managed")
            Divider()
            Button("Advanced…") {
                showsModelOptions = false
                openSettings()
            }
            .buttonStyle(.plain)
            .padding(.horizontal, LatticeMetrics.spacingM)
            .frame(maxWidth: .infinity, minHeight: 34, alignment: .leading)
        }
        .frame(width: 260)
        .padding(.vertical, LatticeMetrics.spacingXS)
    }

    private func modelOptionRow(_ title: String, value: String) -> some View {
        HStack(spacing: LatticeMetrics.spacingS) {
            Text(title)
            Spacer()
            Text(value)
                .foregroundStyle(LatticeTheme.secondary)
                .lineLimit(1)
            Image(systemName: "chevron.right")
                .font(.caption2)
                .foregroundStyle(LatticeTheme.tertiary)
        }
        .padding(.horizontal, LatticeMetrics.spacingM)
        .frame(minHeight: 34)
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(title), \(value)")
    }

    @ViewBuilder
    private var composerAction: some View {
        if (store.chat.activeTurnID != nil && store.chat.pendingClarification == nil)
            || store.pendingAssistantTurnSubmissionID != nil
            || store.pendingClarificationSubmissionID != nil {
            Button {
                store.requestCancellation()
                store.perform { await $0.stopWatching() }
            } label: {
                Image(systemName: store.cancellationRequested ? "hourglass" : "stop.fill")
                    .frame(width: 24, height: 24)
            }
            .buttonStyle(.bordered)
            .buttonBorderShape(.circle)
            .disabled(store.cancellationRequested)
            .help(store.cancellationRequested ? "The stop request is already in progress" : "Stop local monitoring for this turn")
            .accessibilityLabel(store.cancellationRequested ? "Stopping" : "Stop")
        } else {
            Button(action: sendAssistant) {
                Image(systemName: store.canRetryAssistant ? "arrow.clockwise" : "arrow.up")
                    .font(.body.weight(.semibold))
                    .frame(width: 24, height: 24)
            }
            .buttonStyle(.bordered)
            .buttonBorderShape(.circle)
            .keyboardShortcut(.return, modifiers: [.command])
            .disabled(!canActivateComposer)
            .help(assistantSendHelp)
            .accessibilityLabel(store.canRetryAssistant ? "Retry" : "Send")
        }
    }

    private var modelDisplayName: String {
        switch store.assistantAvailability {
        case .connecting:
            return "Connecting…"
        case .localOnly, .unavailable, .offline:
            return "Server offline"
        case .ready:
            let model = store.assistantCapabilities.model.trimmingCharacters(
                in: .whitespacesAndNewlines
            )
            return model.isEmpty ? "Model not reported" : model
        }
    }

    private func prepareComposer(_ prefix: String) {
        store.reduceChat(.setDraft(prefix))
        store.focusAssistantComposer()
    }

    private var slashCommands: [AssistantSlashCommand] {
        [
            AssistantSlashCommand(
                name: "/search",
                detail: "Search the web for this turn",
                symbol: "magnifyingglass"
            ),
            AssistantSlashCommand(
                name: "/attach",
                detail: "Attach a reference file",
                symbol: "paperclip"
            ),
            AssistantSlashCommand(
                name: "/help",
                detail: "Show available commands",
                symbol: "questionmark.circle"
            ),
        ]
    }

    private var matchingSlashCommands: [AssistantSlashCommand] {
        guard let query = slashCommandQuery else { return [] }
        return slashCommands.filter { command in
            query == "/" || command.name.hasPrefix(query.lowercased())
        }
    }

    private var slashCommandQuery: String? {
        let value = store.chat.draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard value.hasPrefix("/"), !value.contains(where: { $0.isWhitespace }) else {
            return nil
        }
        return value
    }

    private var slashCommandMenu: some View {
        VStack(spacing: 0) {
            ForEach(matchingSlashCommands) { command in
                Button {
                    applySlashCommand(command)
                } label: {
                    HStack(spacing: LatticeMetrics.spacingXS) {
                        Image(systemName: command.symbol)
                            .foregroundStyle(LatticeTheme.secondary)
                            .frame(width: 22)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(command.name)
                                .fontDesign(.monospaced)
                                .fontWeight(.medium)
                            Text(command.detail)
                                .latticeText(.caption)
                                .foregroundStyle(LatticeTheme.secondary)
                        }
                        Spacer(minLength: 0)
                    }
                    .padding(.horizontal, LatticeMetrics.spacingS)
                    .padding(.vertical, LatticeMetrics.spacingXS)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("\(command.name), \(command.detail)")
                if command.id != matchingSlashCommands.last?.id {
                    Divider().padding(.leading, 42)
                }
            }
        }
        .latticeGlass()
    }

    private var searchIsPrepared: Bool {
        if store.chat.searchPermission.allowed { return true }
        if case .search = AssistantDraftIntent.parse(store.chat.draft) { return true }
        return false
    }

    private var canActivateComposer: Bool {
        if store.chat.pendingClarification != nil { return store.canSendAssistant }
        switch AssistantDraftIntent.parse(store.chat.draft) {
        case .message:
            return store.canSendAssistant
        case let .search(query):
            return store.assistantCapabilities.canSearch
                && !query.isEmpty
                && store.canSendAssistant
        case .attach, .help:
            return true
        case .unknown:
            return false
        }
    }

    private var composerGuidance: String {
        if let commandFeedback { return commandFeedback }
        if !matchingSlashCommands.isEmpty { return "Choose a command" }
        switch AssistantDraftIntent.parse(store.chat.draft) {
        case let .search(query) where query.isEmpty:
            return "Add a query after /search"
        case .search:
            return "Web search will be allowed for this turn"
        case let .unknown(command) where !command.isEmpty:
            return "Unknown command \(command)"
        default:
            return "Return sends · Shift-Return adds a line · Type / for commands"
        }
    }

    private var assistantSendHelp: String {
        if store.chat.pendingClarification != nil {
            if store.chat.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                return "Type or choose an answer to the blocking question"
            }
            return "Send this clarification answer"
        }
        if store.chat.pendingClarification == nil {
            switch AssistantDraftIntent.parse(store.chat.draft) {
            case let .search(query) where query.isEmpty:
                return "Add a query after /search"
            case .search where !store.assistantCapabilities.canSearch:
                return "This Assistant does not report governed search events"
            case .attach:
                return "Choose reference files"
            case .help:
                return "Show available slash commands"
            case let .unknown(command):
                return "Unknown slash command \(command)"
            default:
                break
            }
        }
        if store.chat.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return "Write a design brief or question first"
        }
        if !store.assistantAvailability.isInteractive {
            return "Generation is unavailable. Lattice cannot reach \(configuredServerAddress). The prompt remains on this Mac and has not been submitted."
        }
        if store.chat.activeTurnID != nil {
            return "Wait for the active turn to finish, or stop watching it"
        }
        return store.canRetryAssistant ? "Retry the failed assistant turn" : "Send this turn to the configured Assistant"
    }

    private func sendAssistant() {
        if store.chat.pendingClarification != nil {
            store.perform { await $0.submitAssistantTurn() }
            return
        }
        switch AssistantDraftIntent.parse(store.chat.draft) {
        case .message:
            commandFeedback = nil
            store.perform { await $0.submitAssistantTurn() }
        case let .search(query):
            guard store.assistantCapabilities.canSearch else {
                commandFeedback = "Web search is unavailable for this Assistant."
                return
            }
            guard !query.isEmpty else {
                commandFeedback = "Add a query after /search."
                return
            }
            store.reduceChat(.setSearchPermission(true))
            store.reduceChat(.setDraft(query))
            commandFeedback = nil
            store.perform { await $0.submitAssistantTurn() }
        case .attach:
            store.reduceChat(.setDraft(""))
            commandFeedback = nil
            store.perform { await $0.chooseAttachments() }
        case .help:
            store.reduceChat(.setDraft(""))
            commandFeedback = "Commands: /search, /attach, and /help."
            store.focusAssistantComposer()
        case let .unknown(command):
            commandFeedback = "Unknown command \(command). Type / to see available commands."
        }
    }

    private func applySlashCommand(_ command: AssistantSlashCommand) {
        commandFeedback = nil
        switch command.name {
        case "/search":
            guard store.assistantCapabilities.canSearch else {
                commandFeedback = "Web search is unavailable for this Assistant."
                return
            }
            store.reduceChat(.setSearchPermission(true))
            store.reduceChat(.setDraft("/search "))
            store.focusAssistantComposer()
        case "/attach":
            store.reduceChat(.setDraft(""))
            store.perform { await $0.chooseAttachments() }
        case "/help":
            store.reduceChat(.setDraft(""))
            commandFeedback = "Commands: /search, /attach, and /help."
            store.focusAssistantComposer()
        default:
            break
        }
    }

    private func disableSearchCommand() {
        if case let .search(query) = AssistantDraftIntent.parse(store.chat.draft) {
            store.reduceChat(.setDraft(query))
        }
        store.reduceChat(.setSearchPermission(false))
        commandFeedback = nil
        store.focusAssistantComposer()
    }

    private var searchStateTitle: String {
        switch store.chat.searchPermission.state {
        case "searching": return "Searching"
        case "results_ready": return "Results ready"
        case "authorized_for_active_turn": return "Search allowed for this turn"
        case "error": return "Search unavailable"
        case "offline": return "Offline"
        default:
            #if DEBUG
            assertionFailure("Unmapped search permission state")
            #endif
            return "Search status unavailable"
        }
    }

    private var details: some View {
        List {
            Section("Selection") {
                Text(store.selection?.id ?? "Nothing selected")
                if let object = store.selectedObject { LabeledContent("Object", value: object.name) }
                if let version = store.selectedVersion { LabeledContent("Version", value: version.displayName) }
            }
            Section("Requirements") {
                if let version = store.selectedVersion, !version.assumptions.isEmpty {
                    ForEach(version.assumptions, id: \.self) { Text($0).textSelection(.enabled) }
                } else { Text("No recorded assumptions").foregroundStyle(.secondary) }
            }
        }
        .listStyle(.inset)
    }
}

private struct ChatMessageMeasure: ViewModifier {
    let role: ChatRole

    @ViewBuilder
    func body(content: Content) -> some View {
        if role == .user {
            content.containerRelativeFrame(.horizontal) { length, _ in
                length * 0.70
            }
        } else {
            content.frame(maxWidth: 770, alignment: .leading)
        }
    }
}

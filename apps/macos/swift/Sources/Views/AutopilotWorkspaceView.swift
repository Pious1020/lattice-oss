import SwiftUI
import AppKit

struct ModeChooserView: View {
    @ObservedObject var store: WorkspaceStore
    @EnvironmentObject private var session: AppSession

    var body: some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingL) {
            Text("How should Lattice help?").latticeText(.projectTitle)
            Text("You can switch modes at any time without losing the conversation or engineering state.")
                .foregroundStyle(.secondary)
                .textSelection(.enabled)
            HStack(alignment: .top, spacing: LatticeMetrics.spacingM) {
                modeButton(.autopilot, title: "Let Lattice figure it out", detail: "A calm chat-first workflow that reveals engineering controls after a usable artifact exists.", symbol: "sparkles")
                modeButton(.advanced, title: "Advanced controls", detail: "Design Map, native model stage, evidence, parameters, and explicit generation controls.", symbol: "slider.horizontal.3")
            }
        }
        .padding(LatticeMetrics.spacingXL)
        .frame(minWidth: 680, minHeight: 420)
        .navigationTitle("Choose a workspace")
    }

    private func modeButton(_ mode: WorkspaceMode, title: String, detail: String, symbol: String) -> some View {
        Button {
            store.chooseMode(mode)
        } label: {
            VStack(alignment: .leading, spacing: LatticeMetrics.spacingS) {
                Label(title, systemImage: symbol).latticeText(.section)
                Text(detail).foregroundStyle(.secondary).multilineTextAlignment(.leading)
                Text(mode == .autopilot ? "Recommended" : "For hands-on engineering")
                    .font(.caption).foregroundStyle(.secondary)
            }
            .frame(maxWidth: .infinity, minHeight: 150, alignment: .topLeading)
            .padding(LatticeMetrics.spacingM)
            .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title)
        .accessibilityHint(detail)
    }
}

struct AutopilotWorkspaceView: View {
    @ObservedObject var store: WorkspaceStore
    @EnvironmentObject private var session: AppSession
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @FocusState private var composerFocused: Bool
    @State private var visibleMessageLimit = 200

    var body: some View {
        Group {
            if store.hasUsableArtifact {
                reviewWorkspace
            } else {
                chatOnlyWorkspace
            }
        }
        .background(LatticeTheme.windowBackground)
        .latticeText(.body)
        .environment(\.latticeTextScale, session.textScale)
        .toolbar {
            ToolbarItem(placement: .automatic) {
                Menu {
                    Button("Switch to Advanced") { store.chooseMode(.advanced) }
                } label: {
                    Label("Autopilot", systemImage: "sparkles")
                        .accessibilityLabel("Autopilot mode")
                }
                .accessibilityLabel("Autopilot mode")
                .accessibilityHint("Switch to Advanced without losing project or conversation state")
            }
        }
        .focusedSceneValue(\.workspacePresentation, WorkspacePresentationActions(switchMode: { mode in
            store.chooseMode(mode)
        }))
        .dropDestination(for: URL.self) { urls, _ in
            let accepted = urls.filter(AttachmentPolicy.accepts)
            guard !accepted.isEmpty else { return false }
            store.addAttachments(accepted)
            return true
        } isTargeted: { targeted in
            store.isDropTargeted = targeted
        }
        .overlay {
            if store.isDropTargeted {
                ZStack {
                    LatticeTheme.surfaceRaised.opacity(0.65)
                    Label("Drop reference files to attach", systemImage: "paperclip")
                        .padding(LatticeMetrics.spacingM)
                        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 10))
                }
                .allowsHitTesting(false)
                .accessibilityHidden(true)
            }
        }
        .animation(effectiveReduceMotion ? nil : .snappy, value: store.hasUsableArtifact)
    }

    private var chatOnlyWorkspace: some View {
        VStack(spacing: 0) {
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: LatticeMetrics.spacingS) {
                        if store.chat.messages.isEmpty {
                            assistantEmptyState
                        }
                        olderMessagesButton
                        ForEach(visibleMessages) { message in messageView(message) }
                    }
                    .padding(LatticeMetrics.spacingL)
                }
                .onChange(of: store.chat.messages.count) { _, _ in
                    if visibleMessageLimit == 200, let id = store.chat.messages.last?.id {
                        proxy.scrollTo(id, anchor: .bottom)
                    }
                }
            }
            turnStatus
            activityDisclosure
            composer
        }
        .frame(minWidth: 620, minHeight: 520)
        .navigationTitle("Autopilot")
    }

    private var reviewWorkspace: some View {
        HStack(spacing: 0) {
            VStack(spacing: 0) {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: LatticeMetrics.spacingS) {
                        olderMessagesButton
                        ForEach(visibleMessages) { messageView($0) }
                    }
                    .padding(LatticeMetrics.spacingM)
                }
                turnStatus
                activityDisclosure
                composer
            }
            .frame(minWidth: 360, idealWidth: 480, maxWidth: 620)
            Divider()
            VStack(alignment: .leading, spacing: LatticeMetrics.spacingS) {
                MetalStage(store: store)
                ArtifactTray(store: store)
            }
            .frame(minWidth: 420)
        }
        .navigationTitle("Autopilot review")
    }

    @ViewBuilder private var turnStatus: some View {
        if store.chat.activeTurnID != nil || store.turnTelemetry != nil {
            TurnStatusCluster(
                telemetry: store.turnTelemetry,
                isActive: store.chat.activeTurnID != nil,
                authoritativeLabel: currentActivityTitle
            )
            .padding(.horizontal, LatticeMetrics.spacingM)
            .padding(.vertical, LatticeMetrics.spacingXS)
        }
    }

    private var currentActivityTitle: String {
        store.chat.activities.last(where: { !$0.isComplete })?.title
            ?? store.chat.messages.last(where: { $0.role == .status })?.text
            ?? "Waiting for the next server update"
    }

    private var assistantEmptyState: some View {
        VStack(spacing: LatticeMetrics.spacingM) {
            ContentUnavailableView(
                "Start with a design brief",
                systemImage: "cube.transparent",
                description: Text("Describe the part, its constraints, and how you’ll verify it. Lattice only starts after you send.")
            )
            .frame(maxWidth: .infinity)
            VStack(alignment: .leading, spacing: LatticeMetrics.spacingXS) {
                Text("Try an example")
                    .latticeText(.section)
                    .foregroundStyle(LatticeTheme.secondary)
                ForEach(examplePrompts, id: \.self) { prompt in
                    Button(prompt) {
                        store.reduceChat(.setDraft(prompt))
                        composerFocused = true
                    }
                    .buttonStyle(.plain)
                    .padding(.horizontal, LatticeMetrics.spacingS)
                    .frame(minHeight: LatticeMetrics.controlComfortable)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(LatticeTheme.surfaceRaised, in: RoundedRectangle(cornerRadius: LatticeMetrics.radiusM))
                    .help("Use this example as an editable starting point")
                }
            }
            .frame(maxWidth: 560)
        }
        .padding(.vertical, LatticeMetrics.spacingXL)
        .frame(maxWidth: .infinity, minHeight: 300)
    }

    private var examplePrompts: [String] {
        [
            "Design a turbocharger compressor wheel with 11 main and 11 splitter blades, a 54 mm exducer diameter, and 30 degrees of backsweep at the tip.",
            "Design a helical planetary gearset: 24-tooth sun, three 18-tooth planets, 60-tooth ring, module 1.5, 20 degree pressure angle, 15 degree helix.",
            "Design a 4-into-1 exhaust manifold with 42 mm primaries of equal length within 15 mm, merging into a 63 mm collector.",
        ]
    }

    @ViewBuilder private var activityDisclosure: some View {
        if !store.chat.activities.isEmpty {
            DisclosureGroup("Activity") {
                VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
                    ForEach(store.chat.activities.suffix(20)) { activity in
                        Label(
                            activity.title,
                            systemImage: activity.isComplete ? "checkmark.circle" : "circle.dotted"
                        )
                        .font(.caption)
                        .foregroundStyle(activity.isComplete ? .secondary : .primary)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.top, LatticeMetrics.spacingXS)
            }
            .padding(.horizontal, LatticeMetrics.spacingM)
            .padding(.vertical, LatticeMetrics.spacingXS)
            .background(Color(nsColor: .controlBackgroundColor))
            .accessibilityHint("Shows up to the twenty most recent human-readable engineering activities")
        }
    }

    private var visibleMessages: ArraySlice<ChatMessage> {
        store.chat.messages.suffix(visibleMessageLimit)
    }

    @ViewBuilder private var olderMessagesButton: some View {
        if store.chat.messages.count > visibleMessageLimit {
            Button("Show earlier messages") {
                visibleMessageLimit = min(store.chat.messages.count, visibleMessageLimit + 200)
            }
            .buttonStyle(.link)
            .accessibilityHint("Loads up to 200 earlier messages without moving to the newest message")
        }
    }

    @ViewBuilder private func messageView(_ message: ChatMessage) -> some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
            Text(roleTitle(message.role))
                .latticeText(.caption)
                .foregroundStyle(LatticeTheme.secondary)
            Text(displayText(message))
                .textSelection(.enabled)
            if !message.citations.isEmpty {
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
                        .font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
            if let clarification = message.clarification, !clarification.isResolved {
                VStack(alignment: .leading, spacing: LatticeMetrics.spacingXS) {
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
            }
        }
        .padding(LatticeMetrics.spacingS)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            message.role == .user ? LatticeTheme.surfaceRaised : Color.clear,
            in: RoundedRectangle(cornerRadius: LatticeMetrics.radiusM)
        )
        .accessibilityElement(children: .contain)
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

    private func displayText(_ message: ChatMessage) -> String {
        let text = message.text.trimmingCharacters(in: .whitespacesAndNewlines)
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
            composerFocused = true
        } label: {
            Label(option, systemImage: isSelected ? "largecircle.fill.circle" : "circle")
        }
        .accessibilityLabel("\(option), \(isSelected ? "selected" : "not selected")")
        .accessibilityAddTraits(isSelected ? .isSelected : [])
        .accessibilityHint("Places this answer in the composer so you can review and send it")
    }

    private var composer: some View {
        VStack(spacing: LatticeMetrics.spacingXS) {
            if let clarification = store.chat.pendingClarification {
                blockingClarificationComposer(clarification)
            } else {
                standardComposer
            }
        }
        .padding(LatticeMetrics.spacingM)
        .modifier(ComposerSurface(reduceTransparency: effectiveReduceTransparency))
    }

    private var standardComposer: some View {
        VStack(spacing: LatticeMetrics.spacingXS) {
            if !store.attachments.isEmpty { AttachmentChips(store: store) }
            if let query = store.chat.searchPermission.queryDisclosure {
                Label("\(searchStateTitle): \(query)", systemImage: "magnifyingglass")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
                    .accessibilityLabel("Search \(searchStateTitle). Query: \(query)")
            }
            HStack(alignment: .bottom, spacing: LatticeMetrics.spacingXS) {
                Button { store.perform { await $0.chooseAttachments() } } label: { Image(systemName: "paperclip") }
                    .help("Attach files")
                    .accessibilityLabel("Attach files")
                AppKitComposer(
                    text: Binding(
                        get: { store.chat.draft },
                        set: { store.reduceChat(.setDraft($0)) }
                    ),
                    onSend: send,
                    onPasteFiles: store.addAttachments
                )
                .focused($composerFocused)
                .frame(minHeight: 42, maxHeight: 110)
                Toggle("Search", isOn: Binding(get: { store.chat.searchPermission.allowed }, set: { store.reduceChat(.setSearchPermission($0)) }))
                    .toggleStyle(.checkbox)
                    .disabled(!store.assistantCapabilities.canSearch)
                    .help(store.assistantCapabilities.canSearch ? "Allow governed web search for this turn" : "Search is unavailable because this Assistant does not report typed search events")
                if store.chat.activeTurnID != nil || store.activeVersion != nil {
                    Button(store.cancellationRequested ? "Stopping…" : "Stop") {
                        store.requestCancellation()
                        store.perform { await $0.stopWatching() }
                    }
                    .disabled(store.cancellationRequested)
                    .help(store.cancellationRequested ? "The stop request is already in progress" : "Stop local monitoring for this turn")
                } else {
                    Button(store.canRetryAssistant ? "Retry" : "Send") { send() }
                        .keyboardShortcut(.return, modifiers: [.command])
                        .disabled(!store.canSendAssistant)
                        .help(assistantSendHelp)
                }
                if store.canTryAgain {
                    Button("Retry") { store.perform { await $0.tryAgain() } }
                }
                if !store.chat.messages.isEmpty {
                    Button("Refine") { composerFocused = true }
                }
            }
            Text("Return sends · Shift-Return adds a line · Search is off by default")
                .font(.caption).foregroundStyle(.secondary)
        }
    }

    private func blockingClarificationComposer(_ clarification: ClarificationRequest) -> some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingS) {
            Label("Waiting on you", systemImage: "questionmark.circle")
                .latticeText(.section)
                .foregroundStyle(LatticeTheme.accent)
            Text(clarification.prompt)
                .fixedSize(horizontal: false, vertical: true)
                .textSelection(.enabled)
                .accessibilityLabel("Blocking question: \(clarification.prompt)")

            if !clarification.options.isEmpty {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: LatticeMetrics.spacingS) {
                        ForEach(clarification.options, id: \.self) { option in
                            clarificationButton(option)
                        }
                    }
                    VStack(alignment: .leading, spacing: LatticeMetrics.spacingXS) {
                        ForEach(clarification.options, id: \.self) { option in
                            clarificationButton(option)
                        }
                    }
                }
                .accessibilityLabel(
                    clarification.answer == nil
                        ? "Answer options. No option is selected."
                        : "Answer options. \(clarification.answer ?? "") is selected."
                )
            }

            HStack(alignment: .bottom, spacing: LatticeMetrics.spacingXS) {
                AppKitComposer(
                    text: Binding(
                        get: { store.chat.draft },
                        set: { store.reduceChat(.setDraft($0)) }
                    ),
                    onSend: send,
                    onPasteFiles: store.addAttachments
                )
                .focused($composerFocused)
                .frame(minHeight: 42, maxHeight: 110)
                Button("Send Answer") { send() }
                    .keyboardShortcut(.return, modifiers: [.command])
                    .disabled(!store.canSendAssistant)
                    .help(assistantSendHelp)
            }
            Text("No answer is selected by default. Type or choose an option, then send.")
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }

    private var assistantSendHelp: String {
        if store.chat.pendingClarification != nil {
            if store.chat.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                return "Type or choose an answer to the blocking question"
            }
            return "Send this clarification answer"
        }
        if store.chat.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return "Write a design brief or question first"
        }
        if !store.assistantAvailability.isInteractive {
            return "\(store.assistantAvailability.title). Open Settings or change the server to continue"
        }
        if store.chat.activeTurnID != nil {
            return "Wait for the active turn to finish, or stop watching it"
        }
        return store.canRetryAssistant ? "Retry the failed assistant turn" : "Send this turn to the configured Assistant"
    }

    private func send() {
        store.perform { await $0.submitAssistantTurn() }
    }

    private var effectiveReduceMotion: Bool {
        reduceMotion || Goal9Fixture.forcesAccessibilityPresentation
    }

    private var effectiveReduceTransparency: Bool {
        reduceTransparency || Goal9Fixture.forcesAccessibilityPresentation
    }

    private var searchStateTitle: String {
        switch store.chat.searchPermission.state {
        case "searching": "Searching"
        case "results_ready": "Results ready"
        case "authorized_for_active_turn": "Search allowed for this turn"
        case "error": "Search unavailable"
        case "offline": "Offline"
        default: store.chat.searchPermission.state.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }
}

struct ComposerSurface: ViewModifier {
    let reduceTransparency: Bool
    func body(content: Content) -> some View {
        if reduceTransparency {
            content.background(LatticeTheme.contentBackground)
        } else {
            GlassEffectContainer(spacing: LatticeMetrics.spacingXS) {
                content.glassEffect(.regular.interactive(), in: .rect(corners: .concentric))
            }
        }
    }
}

struct AppKitComposer: NSViewRepresentable {
    @Binding var text: String
    var focusGeneration = 0
    var onSend: () -> Void
    var onPasteFiles: ([URL]) -> Void = { _ in }

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.borderType = .noBorder
        scroll.scrollerStyle = .overlay
        scroll.drawsBackground = false
        let textView = ComposerTextView()
        textView.delegate = context.coordinator
        textView.font = NSFont.systemFont(ofSize: 14.5)
        textView.string = text
        textView.isRichText = false
        textView.allowsUndo = true
        textView.drawsBackground = false
        textView.backgroundColor = .clear
        textView.textColor = .labelColor
        textView.textContainerInset = NSSize(width: 0, height: 3)
        textView.textContainer?.lineFragmentPadding = 0
        textView.isAutomaticQuoteSubstitutionEnabled = false
        textView.onSend = onSend
        textView.onPasteFiles = onPasteFiles
        textView.setAccessibilityLabel("Message composer")
        textView.setAccessibilityHelp("Return sends. Shift-Return inserts a new line. Command-Return sends.")
        scroll.documentView = textView
        context.coordinator.appliedFocusGeneration = focusGeneration
        if focusGeneration > 0 {
            textView.requestFocus()
        }
        return scroll
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        guard let textView = scroll.documentView as? ComposerTextView else { return }
        if textView.string != text { textView.string = text }
        textView.onSend = onSend
        textView.onPasteFiles = onPasteFiles
        if context.coordinator.appliedFocusGeneration != focusGeneration {
            context.coordinator.appliedFocusGeneration = focusGeneration
            textView.requestFocus()
        }
    }

    func sizeThatFits(
        _ proposal: ProposedViewSize,
        nsView _: NSScrollView,
        context _: Context
    ) -> CGSize? {
        guard let width = proposal.width else { return nil }
        return CGSize(width: width, height: 54)
    }

    final class Coordinator: NSObject, NSTextViewDelegate {
        var parent: AppKitComposer
        var appliedFocusGeneration = 0
        init(_ parent: AppKitComposer) { self.parent = parent }
        func textDidChange(_ notification: Notification) {
            guard let view = notification.object as? NSTextView else { return }
            parent.text = view.string
        }
    }
}

private final class ComposerTextView: NSTextView {
    var onSend: (() -> Void)?
    var onPasteFiles: (([URL]) -> Void)?
    private var shouldFocusWhenAttached = false

    func requestFocus() {
        guard let window else {
            shouldFocusWhenAttached = true
            return
        }
        shouldFocusWhenAttached = false
        window.makeFirstResponder(self)
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        if shouldFocusWhenAttached {
            requestFocus()
        }
    }

    override func paste(_ sender: Any?) {
        let options: [NSPasteboard.ReadingOptionKey: Any] = [
            .urlReadingFileURLsOnly: true,
        ]
        let urls = (NSPasteboard.general.readObjects(
            forClasses: [NSURL.self],
            options: options
        ) as? [URL]) ?? []
        let accepted = urls.filter(AttachmentPolicy.accepts)
        if !accepted.isEmpty {
            onPasteFiles?(accepted)
            return
        }
        super.paste(sender)
    }

    override func doCommand(by selector: Selector) {
        guard selector == #selector(insertNewline(_:)) else {
            super.doCommand(by: selector)
            return
        }
        let flags = NSApp.currentEvent?.modifierFlags ?? []
        if flags.contains(.shift) && !flags.contains(.command) {
            insertNewline(nil)
        } else {
            onSend?()
        }
    }
}

struct AttachmentChips: View {
    @ObservedObject var store: WorkspaceStore

    var body: some View {
        ScrollView(.horizontal) {
            HStack(alignment: .top, spacing: LatticeMetrics.spacingS) {
                ForEach(store.attachments) { item in
                    attachmentPreview(item)
                }
            }
            .padding(.horizontal, LatticeMetrics.spacingXXS)
        }
        .scrollIndicators(.hidden)
        .accessibilityLabel("Attached files")
    }

    private func attachmentPreview(_ item: AttachmentReference) -> some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingXS) {
            ZStack(alignment: .topTrailing) {
                RoundedRectangle(cornerRadius: LatticeMetrics.radiusM, style: .continuous)
                    .fill(LatticeTheme.surfaceRaised)
                    .frame(width: 96, height: 58)
                    .overlay {
                        VStack(spacing: LatticeMetrics.spacingXXS) {
                            Image(systemName: previewSymbol(for: item))
                                .font(.system(size: 24, weight: .regular))
                                .foregroundStyle(item.transferState == .failed ? LatticeTheme.failure : LatticeTheme.secondary)
                            Text(fileType(for: item))
                                .font(.caption2.weight(.semibold))
                                .foregroundStyle(LatticeTheme.tertiary)
                        }
                    }

                Button {
                    dismiss(item)
                } label: {
                    Image(systemName: "xmark.circle.fill")
                        .symbolRenderingMode(.palette)
                        .foregroundStyle(LatticeTheme.label, LatticeTheme.surfaceElevated)
                        .frame(width: 20, height: 20)
                }
                .buttonStyle(.plain)
                .offset(x: 5, y: -5)
                .help(dismissHelp(for: item))
                .accessibilityLabel(dismissHelp(for: item))
            }

            Text(item.displayName)
                .font(.caption.weight(.medium))
                .lineLimit(2)
                .truncationMode(.middle)
                .frame(width: 104, alignment: .leading)
                .help(item.displayName)

            Text(detail(for: item))
                .font(.caption2)
                .foregroundStyle(LatticeTheme.secondary)
                .lineLimit(1)

            if item.transferState == .uploading {
                ProgressView(value: item.transferProgress)
                    .frame(width: 96)
                    .accessibilityLabel("Uploading \(item.displayName)")
                    .accessibilityValue("\(Int((item.transferProgress * 100).rounded())) percent")
            }

            if let error = item.transferError {
                Text(error)
                    .font(.caption2)
                    .foregroundStyle(LatticeTheme.failure)
                    .lineLimit(3)
                    .frame(width: 104, alignment: .leading)
                    .textSelection(.enabled)
            }
        }
        .padding(LatticeMetrics.spacingS)
        .background(
            LatticeTheme.surfaceElevated,
            in: RoundedRectangle(cornerRadius: 10, style: .continuous)
        )
        .overlay {
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .stroke(LatticeTheme.separator, lineWidth: LatticeMetrics.hairline)
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("\(item.displayName), \(detail(for: item)), \(item.transferState.rawValue)")
    }

    private func dismiss(_ item: AttachmentReference) {
        if item.transferState == .uploading {
            store.requestCancellation()
            store.perform { await $0.stopWatching() }
        } else {
            store.removeAttachment(id: item.id)
        }
    }

    private func dismissHelp(for item: AttachmentReference) -> String {
        item.transferState == .uploading
            ? "Cancel upload of \(item.displayName)"
            : "Remove \(item.displayName)"
    }

    private func previewSymbol(for item: AttachmentReference) -> String {
        if item.transferState == .failed { return "exclamationmark.triangle" }
        switch fileType(for: item).lowercased() {
        case "png", "jpg", "jpeg", "heic": return "photo"
        case "pdf": return "doc.richtext"
        case "step", "stp", "stl": return "cube"
        case "md", "txt": return "doc.text"
        default: return "doc"
        }
    }

    private func fileType(for item: AttachmentReference) -> String {
        let type = URL(fileURLWithPath: item.displayName).pathExtension.uppercased()
        return type.isEmpty ? "FILE" : type
    }

    private func detail(for item: AttachmentReference) -> String {
        let size = item.byteCount.map {
            ByteCountFormatter.string(fromByteCount: Int64(clamping: $0), countStyle: .file)
        } ?? "Size unavailable"
        let hash = item.sha256.map { "SHA-256 \($0.prefix(8))…" }
        return [size, hash].compactMap { $0 }.joined(separator: " · ")
    }
}

private struct ArtifactTray: View {
    @ObservedObject var store: WorkspaceStore

    var body: some View {
        ScrollView(.horizontal) {
            HStack(spacing: LatticeMetrics.spacingS) {
                ForEach(store.chat.artifacts) { artifact in
                    Label(
                        "\(artifact.name) · assistant-reported status: \(artifact.resultTruth)",
                        systemImage: artifact.status == "partial"
                            ? "exclamationmark.triangle"
                            : "shippingbox"
                    )
                    .help("Assistant-reported artifact status. A save action appears only for bridge-backed files.")
                }
                if let version = store.displayedModelVersion {
                    ForEach(version.artifacts) { artifact in
                        Button {
                            store.setSelection(
                                .export(artifact.id, versionID: version.id),
                                revealInspector: false
                            )
                            store.perform { await $0.saveSelectedArtifact() }
                        } label: {
                            Label(
                                "Save \(artifact.name)",
                                systemImage: "square.and.arrow.down"
                            )
                        }
                        .disabled(artifact.availability == .unavailable)
                        .help("Save this bridge-backed \(artifact.kind) artifact with a native panel")
                    }
                    if version.runID != nil {
                        Button {
                            store.perform { await $0.downloadSelectedPackage() }
                        } label: {
                            Label("Export package", systemImage: "shippingbox.and.arrow.backward")
                        }
                    }
                }
            }
            .padding(.horizontal, LatticeMetrics.spacingM)
            .padding(.bottom, LatticeMetrics.spacingS)
        }
        .accessibilityLabel("Artifacts and exports")
    }
}

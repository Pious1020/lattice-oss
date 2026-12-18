import AppKit
import Foundation
@preconcurrency import ScreenCaptureKit
import SwiftUI

/// Non-secret, fixed UI fixtures for the packaged native AX/screenshot proof.
/// They never connect to the runtime and are enabled only with
/// `LATTICE_UI_FIXTURE=<name>` in the process environment.
enum Goal9Fixture {
    static let fixedDate = Date(timeIntervalSince1970: 1_735_689_600)
    static var forcesAccessibilityPresentation: Bool {
        let environment = ProcessInfo.processInfo.environment
        return environment["LATTICE_UI_CAPTURE_ACCESSIBILITY"] == "1"
            || environment["LATTICE_UI_FIXTURE"]?
                .lowercased()
                .contains("accessibility") == true
    }

    static func manifest(named rawName: String) -> ProjectManifest {
        let name = rawName.lowercased()
        let isHistoryFixture = HistoryPreviewFixtures.applies(to: name)
        let isHistoryEmpty = isHistoryFixture
            && HistoryPreviewFixtures.variant(named: name) == .empty
        let advanced = name.contains("advanced") || name.contains("stale") || name.contains("history") || name.contains("verification")
        let hasResult = name.contains("success") || name.contains("warning")
        let resultVerification = (name.contains("verification") || hasResult) ? verificationFixture() : nil
        let resultTruth = resultVerification.map(resultTruth(for:)) ?? "none"
        let choice: WorkspaceModeChoice = name.contains("mode-choice") ? .incomplete : .complete(advanced ? .advanced : .autopilot)
        var chat = ChatState(resultTruth: "none", conversationID: "fixture-conversation")
        chat.sequence = 2
        chat.messages = [
            ChatMessage(id: "fixture-user", role: .user, text: "Design a turbocharger compressor wheel: 11 main and 11 splitter blades, 54 mm exducer, 30 degrees backsweep at the tip", sequence: 1, createdAt: fixedDate),
            ChatMessage(id: "fixture-assistant", role: .assistant, text: name.contains("cited") ? "I found two manufacturer references and will verify fit against the supplied dimensions." : "I can help with that. I’ll keep the engineering state visible and truthful.", sequence: 2, createdAt: fixedDate, citations: name.contains("cited") ? [ChatCitation(id: "fixture-citation", title: "Manufacturer specification", domain: "example.org", date: "2026-01-01", url: URL(string: "https://example.org/spec"), claim: "The wheel is specified with 11 main and 11 splitter blades at 54 mm exducer diameter.")] : [])
        ]
        if name.contains("chat-empty") {
            chat.messages = []
            chat.sequence = 0
        }
        if name.contains("slash-commands") {
            chat.draft = "/"
        }
        if name.contains("clarification") {
            chat.activeTurnID = "fixture-turn"
            chat.lastEventSequence = 2
            chat.pendingClarification = ClarificationRequest(id: "fixture-question", prompt: "Which mounting-hole standard should I use?", options: ["M4", "#10"])
            chat.messages.append(ChatMessage(id: "fixture-clarification", role: .clarification, text: "Which mounting-hole standard should I use?", sequence: 2, createdAt: fixedDate, clarification: chat.pendingClarification))
        }
        if hasResult {
            chat.resultTruth = resultTruth
            chat.artifacts = [ChatArtifactLink(
                id: "fixture-artifact",
                name: "compressor-wheel.step",
                kind: "STEP",
                status: resultTruth,
                byteCount: 135,
                resultTruth: resultTruth
            )]
        }
        if name.contains("cited") {
            chat.searchPermission.allowed = true
            chat.searchPermission.state = "results_ready"
            chat.searchPermission.queryDisclosure = "compressor wheel exducer diameter and backsweep angle"
        }
        if name.contains("researching") {
            chat.activeTurnID = "fixture-turn"
            chat.lastEventSequence = 4
            chat.searchPermission.allowed = true
            chat.searchPermission.state = "searching"
            chat.searchPermission.queryDisclosure = "manufacturer M4 mounting specification"
            chat.activities = [ChatActivity(id: "fixture-search", title: "Searching manufacturer sources", detail: "Search was allowed for this turn.", isComplete: false)]
            chat.messages.append(ChatMessage(id: "fixture-search-status", role: .status, text: "Searching manufacturer sources", sequence: 4, createdAt: fixedDate))
        }
        if name.contains("offline") {
            chat.searchPermission.state = "offline"
            chat.searchPermission.queryDisclosure = "No search was sent while offline"
            chat.messages.append(ChatMessage(id: "fixture-offline", role: .status, text: "Assistant is offline. Local project work remains available.", sequence: 3, createdAt: fixedDate))
        }
        if name.contains("reconnect") {
            chat.activeTurnID = "fixture-turn"
            chat.lastEventSequence = 12
            chat.searchPermission.state = "exhausted"
            chat.searchPermission.queryDisclosure = "Reconnect from the last received event"
            chat.messages.append(ChatMessage(id: "fixture-reconnect", role: .status, text: "Connection interrupted after event 12. Reconnect to continue this turn.", sequence: 12, createdAt: fixedDate))
        }
        if name.contains("stale") {
            chat.lastEventSequence = 18
            chat.messages.append(ChatMessage(id: "fixture-stale", role: .status, text: "Ignored a late result from the previous workspace. This project remains current.", sequence: 18, createdAt: fixedDate))
        }
        if name.contains("progress") {
            chat.activeTurnID = "fixture-turn"
            chat.lastEventSequence = 3
            chat.cancellation = .requested
            chat.activities = [ChatActivity(id: "fixture-progress", title: "Checking the attached model", isComplete: false)]
            chat.messages.append(ChatMessage(id: "fixture-status", role: .status, text: "Checking the attached model", sequence: 3, createdAt: fixedDate))
        }
        if name.contains("turn-telemetry") {
            chat.activeTurnID = "fixture-turn"
            chat.lastEventSequence = 4
            chat.activities = [ChatActivity(id: "fixture-telemetry", title: "Building native geometry", isComplete: false)]
            chat.messages.append(ChatMessage(id: "fixture-telemetry-status", role: .status, text: "Building native geometry", sequence: 4, createdAt: fixedDate))
        }
        var attachments: [AttachmentReference] = []
        if name.contains("attachments") {
            attachments = [AttachmentReference(id: "fixture-attachment", displayName: "compressor-wheel.step", contentTypeIdentifier: "public.data", bookmarkData: Data(), byteCount: 1_024, sha256: String(repeating: "a", count: 64), transferState: .uploading, transferProgress: 0.42, addedAt: fixedDate)]
        }
        let scale = name.contains("accessibility")
            || name.contains("large-text")
            || forcesAccessibilityPresentation
            ? LatticeMetrics.maximumTextScale
            : 1
        let paneWidth = name.contains("small") ? 180.0 : (name.contains("large") ? 340.0 : 240.0)
        let history = isHistoryFixture && !isHistoryEmpty ? DesignHistoryRecord(
            status: "recorded",
            branch: HistoryPreviewFixtures.manifestBranch,
            commitOID: HistoryPreviewFixtures.manifestCommitOID,
            objectFormat: "sha256",
            errorCode: nil
        ) : nil
        let verification = resultVerification
        let version = VersionRecord(
            id: "fixture-version",
            displayName: "Compressor wheel",
            runID: isHistoryFixture && !isHistoryEmpty
                ? HistoryPreviewFixtures.runID.rawValue
                : nil,
            generation: isHistoryFixture && !isHistoryEmpty
                ? "fixture-generation-7"
                : nil,
            history: history,
            state: .finished,
            passed: verification?.passed ?? !name.contains("warning"),
            verification: verification,
            partial: name.contains("warning"),
            intent: "fixture",
            createdAt: fixedDate,
            finishedAt: verification == nil ? nil : fixedDate,
            artifacts: verification == nil ? [] : [ArtifactRecord(
                id: "fixture-artifact",
                name: "compressor-wheel.step",
                kind: "STEP",
                generation: nil,
                availability: .cached
            )]
        )
        let panes = PaneRestorationState(sidebarVisible: true, inspectorVisible: true, sidebarWidth: paneWidth, inspectorWidth: paneWidth)
        let versions = (advanced || hasResult) && !isHistoryEmpty ? [version] : []
        let selection: WorkspaceSelection? = name.contains("verification") ? .version(version.id) : (advanced ? .design : nil)
        return ProjectManifest(workspaceID: "fixture-workspace", designName: "Compressor Wheel", designSummary: "\(name) · semantic colors · reduced motion safe", draftBrief: "Design a turbocharger compressor wheel: 11 main and 11 splitter blades, 54 mm exducer, 30 degrees backsweep at the tip", attachments: attachments, versions: versions, selection: selection, panes: panes, textScale: scale, mode: advanced ? .advanced : .autopilot, modeChoice: choice, chat: chat, autopilot: AutopilotRestorationState(transcript: chat.messages, assistantDraft: chat.draft, pendingClarification: chat.pendingClarification, searchPermission: chat.searchPermission, activities: chat.activities, resultTruth: chat.resultTruth, artifacts: chat.artifacts), advanced: AdvancedRestorationState(selection: selection, panes: panes), createdAt: fixedDate, updatedAt: fixedDate)
    }

    static func verdictSummary(for verification: VersionVerificationRecord) -> String {
        let statuses = [verification.geometryIntegrity.verdictStatus]
            + verification.requirements.map(\.status)
        let verified = statuses.count { $0 == .verifiedCorrect }
        let wrong = statuses.count { $0 == .verifiedWrong }
        let unverified = statuses.count { $0 == .notVerifiable }
        let notAttempted = statuses.count { $0 == .notAttempted }
        return "\(verified) verified · \(wrong) wrong · \(unverified) unverified · \(notAttempted) not attempted"
    }

    private static func resultTruth(for verification: VersionVerificationRecord) -> String {
        let statuses = [verification.geometryIntegrity.verdictStatus]
            + verification.requirements.map(\.status)
        return statuses.allSatisfy { $0 == .verifiedCorrect } ? "measured" : "partial"
    }

    private static func verificationFixture() -> VersionVerificationRecord {
        VersionVerificationRecord(
            contractVersion: "lattice.cad-verification/2",
            reportStatus: "fail",
            geometryIntegrity: .verifiedCorrect,
            requirements: [
                RequirementVerificationRecord(
                    requirementID: "exducer_diameter",
                    assertionID: nil,
                    status: .verifiedCorrect,
                    expected: .string("54"),
                    actual: .string("54.02"),
                    units: "mm",
                    tolerance: .string("0.1"),
                    method: "caliper_section",
                    claimFromUserBrief: true
                ),
                RequirementVerificationRecord(
                    requirementID: "minimum_wall",
                    assertionID: nil,
                    status: .verifiedWrong,
                    expected: .string("1.6"),
                    actual: .string("0.14"),
                    units: "mm",
                    tolerance: nil,
                    method: "minimum_thickness",
                    claimFromUserBrief: true
                ),
                RequirementVerificationRecord(
                    requirementID: "splitter_pitch",
                    assertionID: nil,
                    status: .notVerifiable,
                    expected: .string("specified pitch"),
                    actual: .null,
                    units: nil,
                    tolerance: nil,
                    method: "",
                    claimFromUserBrief: true
                ),
                RequirementVerificationRecord(
                    requirementID: "hub_fillet",
                    assertionID: nil,
                    status: .notAttempted,
                    expected: .string("specified radius"),
                    actual: .null,
                    units: nil,
                    tolerance: nil,
                    method: "",
                    claimFromUserBrief: true
                ),
            ],
            briefCoverage: .fullBrief
        )
    }
}

struct Goal9FixtureWorkspaceView: View {
    @StateObject private var store: WorkspaceStore
    @EnvironmentObject private var session: AppSession
    private let fixtureName: String
    private let fixtureAppearance: String

    init(name: String) {
        fixtureName = name
        fixtureAppearance = ProcessInfo.processInfo.environment["LATTICE_UI_APPEARANCE"] ?? ""
        let fixtureStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: Goal9Fixture.manifest(named: name)),
            documentURL: nil
        )
        let normalizedName = name.lowercased()
        let hasTypedSearchEvents = normalizedName.contains("cited")
            || normalizedName.contains("researching")
            || normalizedName.contains("search-capable")
        if normalizedName.contains("verification") {
            fixtureStore.selection = .version("fixture-version")
            fixtureStore.inspectorTab = .evidence
        }
        fixtureStore.runtimeConnection = .ready(appOwned: false)
        if normalizedName.contains("offline") {
            fixtureStore.assistantAvailability = .unavailable(
                "Assistant unavailable · no configured model"
            )
        } else {
            fixtureStore.assistantCapabilities = AssistantCapabilities(
                protocolVersion: AssistantCapabilities.supportedProtocolVersion,
                backendHealthy: true,
                features: [
                    "cancel": true,
                    "clarifications": true,
                    "reconnect": true,
                    "search": hasTypedSearchEvents,
                ],
                model: "Deterministic fixture",
                available: true,
                reasonCode: nil
            )
            fixtureStore.assistantAvailability = .ready(model: "Deterministic fixture")
        }
        if normalizedName.contains("turn-telemetry") {
            fixtureStore.turnTelemetry = TurnTelemetry(
                phase: .building,
                inputTokens: 21_500,
                outputTokens: 6_250,
                additionalCostUSD: nil,
                completedSteps: 2,
                totalSteps: 5,
                beganAt: nil,
                recordedElapsedSeconds: 34,
                outcome: nil,
                reportedCostUSD: 0.051425
            )
        } else if normalizedName.contains("progress") {
            fixtureStore.turnTelemetry = TurnTelemetry(
                phase: normalizedName.contains("research") ? .planning : .verifying,
                inputTokens: 129_000,
                outputTokens: 46_000,
                additionalCostUSD: nil,
                completedSteps: normalizedName.contains("research") ? nil : 2,
                totalSteps: normalizedName.contains("research") ? nil : 4,
                beganAt: nil,
                recordedElapsedSeconds: 48,
                outcome: nil
            )
        } else if normalizedName.contains("success") || normalizedName.contains("warning") {
            fixtureStore.turnTelemetry = TurnTelemetry(
                phase: normalizedName.contains("warning") ? .failed : .done,
                inputTokens: normalizedName.contains("warning") ? 181_000 : 139_000,
                outputTokens: normalizedName.contains("warning") ? 72_000 : 50_000,
                additionalCostUSD: normalizedName.contains("warning") ? 0.01 : nil,
                completedSteps: 4,
                totalSteps: 4,
                beganAt: nil,
                recordedElapsedSeconds: normalizedName.contains("warning") ? 154 : 96,
                outcome: fixtureStore.versions.first?.verification.map(Goal9Fixture.verdictSummary(for:)),
                reportedCostUSD: normalizedName.contains("warning") ? 0.5224 : 0.3718
            )
        } else if fixtureStore.chat.activeTurnID != nil {
            fixtureStore.turnTelemetry = TurnTelemetry(
                phase: .planning,
                inputTokens: nil,
                outputTokens: nil,
                additionalCostUSD: nil,
                completedSteps: nil,
                totalSteps: nil,
                beganAt: nil,
                recordedElapsedSeconds: 18,
                outcome: nil
            )
        }
        HistoryPreviewFixtures.seed(fixtureStore, named: name)
        _store = StateObject(wrappedValue: fixtureStore)
    }

    var body: some View {
        StudioView(store: store)
        .environmentObject(session)
        .preferredColorScheme(fixtureAppearance == "light" ? .light : (fixtureAppearance == "dark" ? .dark : nil))
        .latticeText(.body)
        .environment(\.latticeTextScale, store.textScale)
        .frame(minWidth: 640, minHeight: 480)
        .background {
            Goal9FixtureCaptureProbe(fixtureName: fixtureName)
                .frame(width: 0, height: 0)
                .accessibilityHidden(true)
        }
        .task {
            let name = fixtureName.lowercased()
            // Every packaged proof fixture mounts the same Studio used in
            // production. Reassert its panes after the capture harness applies
            // the requested size, matching normal window restoration.
            try? await Task.sleep(for: .milliseconds(750))
            guard !Task.isCancelled else { return }
            store.navigationVisibility = .all
            store.setInspectorPresented(true, manually: false)
            guard name.contains("success") || name.contains("warning") else { return }
            let STL = Data("""
            solid fixture
              facet normal 0 0 1
                outer loop
                  vertex 0 0 0
                  vertex 1 0 0
                  vertex 0 1 0
                endloop
              endfacet
            endsolid fixture
            """.utf8)
            let source = ViewportMeshSource(stableID: "fixture-mesh", displayName: "fixture.stl", data: STL, selection: .object("fixture-object", versionID: "fixture-version"))
            _ = await store.importSTL([PreparedSTLImport(source: source, bookmarkData: Data())])
        }
        .onDisappear { Task { await store.close() } }
    }
}

@MainActor
struct Goal9FixtureCaptureProbe: NSViewRepresentable {
    let fixtureName: String

    func makeNSView(context _: Context) -> NSView {
        Goal9FixtureCaptureView(fixtureName: fixtureName)
    }

    func updateNSView(_: NSView, context _: Context) {}
}

@MainActor
private final class Goal9FixtureCaptureView: NSView {
    private enum Request {
        case disabled
        case invalid(outputURL: URL, message: String)
        case capture(Configuration)
    }

    private struct Configuration {
        let outputURL: URL
        let requestedWindowSize: NSSize?
        let capturesHistorySheet: Bool
    }

    private enum CaptureFailure: LocalizedError {
        case targetDidNotSettle(String)
        case emptyTarget
        case windowUnavailable
        case shareableWindowUnavailable(Int)
        case pngEncodingFailed

        var errorDescription: String? {
            switch self {
            case let .targetDidNotSettle(target):
                "The native \(target) did not settle before the bounded capture deadline."
            case .emptyTarget:
                "The native capture target has empty bounds."
            case .windowUnavailable:
                "The native capture target is not attached to a window."
            case let .shareableWindowUnavailable(windowNumber):
                "ScreenCaptureKit did not expose app window \(windowNumber) for capture."
            case .pngEncodingFailed:
                "ScreenCaptureKit could not encode the native capture target as PNG."
            }
        }
    }

    private let request: Request
    private var captureTask: Task<Void, Never>?

    init(fixtureName: String) {
        request = Self.request(fixtureName: fixtureName)
        super.init(frame: .zero)
    }

    @available(*, unavailable)
    required init?(coder _: NSCoder) {
        fatalError("init(coder:) is unavailable")
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        guard captureTask == nil, let window else { return }

        switch request {
        case .disabled:
            return
        case let .invalid(outputURL, message):
            writeFailure(message, beside: outputURL)
        case let .capture(configuration):
            if let requestedWindowSize = configuration.requestedWindowSize {
                resize(window, to: requestedWindowSize)
            }
            captureTask = Task { @MainActor [weak self, weak window] in
                guard let self, let window else { return }
                do {
                    let target = try await settledTarget(
                        in: window,
                        configuration: configuration
                    )
                    try await capture(target, to: configuration.outputURL)
                } catch {
                    writeFailure(
                        error.localizedDescription,
                        beside: configuration.outputURL
                    )
                }
            }
        }
    }

    private static func request(fixtureName: String) -> Request {
        let environment = ProcessInfo.processInfo.environment
        guard let activeFixture = environment["LATTICE_UI_FIXTURE"],
              !activeFixture.isEmpty,
              activeFixture == fixtureName,
              let rawOutput = environment["LATTICE_UI_CAPTURE_OUTPUT"],
              !rawOutput.isEmpty
        else {
            return .disabled
        }

        let outputURL = URL(fileURLWithPath: rawOutput)
        guard rawOutput.hasPrefix("/") else {
            return .invalid(
                outputURL: outputURL,
                message: "LATTICE_UI_CAPTURE_OUTPUT must be an absolute path."
            )
        }

        let rawWidth = environment["LATTICE_UI_CAPTURE_WIDTH"]
        let rawHeight = environment["LATTICE_UI_CAPTURE_HEIGHT"]
        let requestedWindowSize: NSSize?
        switch (rawWidth, rawHeight) {
        case (nil, nil):
            requestedWindowSize = nil
        case let (.some(width), .some(height)):
            guard let width = Int(width),
                  let height = Int(height),
                  (1 ... 4_096).contains(width),
                  (1 ... 4_096).contains(height)
            else {
                return .invalid(
                    outputURL: outputURL,
                    message: "Fixture capture width and height must be integers from 1 through 4096."
                )
            }
            requestedWindowSize = NSSize(width: width, height: height)
        default:
            return .invalid(
                outputURL: outputURL,
                message: "Fixture capture width and height must be supplied together."
            )
        }

        return .capture(Configuration(
            outputURL: outputURL,
            requestedWindowSize: requestedWindowSize,
            capturesHistorySheet: HistoryPreviewFixtures.applies(to: fixtureName)
        ))
    }

    private func resize(_ window: NSWindow, to requestedSize: NSSize) {
        let topLeft = NSPoint(x: window.frame.minX, y: window.frame.maxY)
        var frame = window.frame
        frame.size = requestedSize
        window.setFrame(frame, display: true)
        window.setFrameTopLeftPoint(topLeft)
    }

    private func settledTarget(
        in window: NSWindow,
        configuration: Configuration
    ) async throws -> NSView {
        let startedAt = Date()
        let deadline = startedAt.addingTimeInterval(12)
        var stableBounds = NSRect.zero
        var stableSamples = 0

        while Date() < deadline {
            try Task.checkCancellation()

            let targetWindow = configuration.capturesHistorySheet
                ? (NSApp.windows.first(where: {
                    $0.title == "Design History" && $0.isVisible
                }) ?? window.attachedSheet)
                : window
            if configuration.capturesHistorySheet,
               let targetWindow,
               let requestedWindowSize = configuration.requestedWindowSize,
               targetWindow.frame.size != requestedWindowSize
            {
                resize(targetWindow, to: requestedWindowSize)
            }
            if let targetWindow,
               targetWindow.isVisible,
               let contentView = targetWindow.contentView
            {
                // Settle against AppKit's frame root so the requested pixel
                // dimensions match the complete window-server capture target.
                let target = contentView.superview ?? contentView
                target.layoutSubtreeIfNeeded()
                let bounds = target.bounds.integral
                if bounds.width > 1, bounds.height > 1 {
                    if bounds.equalTo(stableBounds) {
                        stableSamples += 1
                    } else {
                        stableBounds = bounds
                        stableSamples = 1
                    }

                    // Give SwiftUI's async fixture restoration and native sheet
                    // presentation time to finish, then require several unchanged
                    // layout samples before capturing the composited window.
                    if Date().timeIntervalSince(startedAt) >= 2,
                       stableSamples >= 5
                    {
                        return target
                    }
                }
            }
            try await Task.sleep(for: .milliseconds(100))
        }

        throw CaptureFailure.targetDidNotSettle(
            configuration.capturesHistorySheet ? "Design History window" : "fixture window"
        )
    }

    private func capture(_ target: NSView, to outputURL: URL) async throws {
        target.layoutSubtreeIfNeeded()
        target.displayIfNeeded()
        let bounds = target.bounds.integral
        guard bounds.width > 1, bounds.height > 1 else {
            throw CaptureFailure.emptyTarget
        }
        guard let targetWindow = target.window else {
            throw CaptureFailure.windowUnavailable
        }

        let captureWindow = targetWindow.sheetParent ?? targetWindow
        let windowNumber = captureWindow.windowNumber
        // Restrict discovery to content this process may capture without TCC
        // consent. Any failure stays loud; never fall back to software drawing.
        let shareableContent = try await SCShareableContent.currentProcess
        guard let shareableWindow = shareableContent.windows.first(where: {
            $0.windowID == CGWindowID(windowNumber)
        }) else {
            throw CaptureFailure.shareableWindowUnavailable(windowNumber)
        }

        // ScreenCaptureKit already returns the custom Design History window at
        // its requested pixel dimensions. Multiplying that window by the Retina
        // backing scale creates a double-sized canvas with the live window in
        // one quadrant; document windows still require their backing scale.
        let scale = captureWindow.title == "Design History"
            ? 1
            : captureWindow.backingScaleFactor
        let configuration = SCStreamConfiguration()
        configuration.width = Int(captureWindow.frame.width * scale)
        configuration.height = Int(captureWindow.frame.height * scale)
        configuration.showsCursor = false
        configuration.ignoreShadowsSingleWindow = true
        configuration.shouldBeOpaque = true
        let filter = SCContentFilter(desktopIndependentWindow: shareableWindow)
        let image = try await SCScreenshotManager.captureImage(
            contentFilter: filter,
            configuration: configuration
        )
        let bitmap = NSBitmapImageRep(cgImage: image)
        guard let PNG = bitmap.representation(using: .png, properties: [:]) else {
            throw CaptureFailure.pngEncodingFailed
        }
        try PNG.write(to: outputURL, options: .atomic)
    }

    private func writeFailure(_ message: String, beside outputURL: URL) {
        let failureURL = URL(fileURLWithPath: outputURL.path + ".error")
        do {
            try Data((message + "\n").utf8).write(to: failureURL, options: .atomic)
        } catch {
            let diagnostic = "Fixture capture failed: \(message) (could not write failure marker: \(error.localizedDescription))\n"
            try? FileHandle.standardError.write(contentsOf: Data(diagnostic.utf8))
        }
    }
}

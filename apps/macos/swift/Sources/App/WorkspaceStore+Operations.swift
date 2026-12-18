import AppKit
import Foundation
import UniformTypeIdentifiers

extension WorkspaceStore {
    private static let maximumAttachmentCount = 8
    private static let maximumAttachmentBytes: UInt64 = 5 * 1024 * 1024
    private static let maximumSubmissionAttachmentBytes: UInt64 = 20 * 1024 * 1024
    nonisolated private static let maximumSTLCount = Int(LATTICE_BRIDGE_PREPARED_MESH_COUNT_LIMIT)
    // Clang does not import the authoritative header's arithmetic-expression
    // macros into Swift. These values mirror ABI v1's 256 MiB input and 512 MiB
    // process-wide prepared-geometry budgets; Agent 3 must keep the versioned
    // header and Swift source in the same build.
    nonisolated private static let maximumSTLBytes: UInt64 = 256 * 1024 * 1024
    nonisolated private static let maximumSTLAggregateBytes: UInt64 = 512 * 1024 * 1024

    private var assistantEngineeringSettings: JSONValue {
        let effort = UserDefaults.standard.string(
            forKey: "lattice.assistant.effort"
        ) ?? "standard"
        let budgets: (repairs: Int64, tokens: Int64) = switch effort {
        case "low": (1, 8_192)
        case "high": (5, 32_768)
        default: (3, 16_384)
        }
        return .object([
            "max_repair_attempts": .integer(budgets.repairs),
            "max_tokens": .integer(budgets.tokens),
        ])
    }

    func chooseAttachments() async {
        let urls = await NativeFilePanels.chooseAttachments()
        guard !closed, !urls.isEmpty else { return }
        addAttachments(urls)
    }

    func addAttachments(_ urls: [URL]) {
        var added: [AttachmentReference] = []
        var knownHashes = Set(attachments.compactMap(\.sha256))
        var duplicateCount = 0
        do {
            for url in urls {
                guard AttachmentPolicy.accepts(url) else {
                    throw NativeFileWorkflowError.unsupportedType(url.lastPathComponent)
                }
                var reference = try SecurityScopedFiles.reference(for: url)
                let data = try SecurityScopedFiles.read(
                    url: url,
                    maximumBytes: Self.maximumAttachmentBytes
                )
                reference.byteCount = UInt64(data.count)
                reference.sha256 = AttachmentPolicy.sha256(data)
                // Hashing is local deduplication only; no bytes are staged
                // or transferred until the person presses Send/Create.
                reference.transferState = .pending
                reference.transferProgress = 0
                if let sha256 = reference.sha256, !knownHashes.insert(sha256).inserted {
                    duplicateCount += 1
                    continue
                }
                added.append(reference)
            }
            guard attachments.count + added.count <= Self.maximumAttachmentCount else {
                inlineError = "Attach no more than \(Self.maximumAttachmentCount) files to one version."
                return
            }
            if let oversized = added.first(where: { ($0.byteCount ?? 0) > Self.maximumAttachmentBytes }) {
                inlineError = "\(oversized.displayName) exceeds the 5 MB attachment limit."
                return
            }
            let total = (attachments + added).compactMap(\.byteCount).reduce(0, +)
            guard total <= Self.maximumSubmissionAttachmentBytes else {
                inlineError = "The attachments exceed the 20 MB total limit for one version."
                return
            }
            attachments.append(contentsOf: added)
            inlineError = nil
            if !added.isEmpty {
                announce(added.count == 1 ? "Attached \(added[0].displayName)" : "Attached \(added.count) files")
            } else if duplicateCount > 0 {
                announce(duplicateCount == 1 ? "That file is already attached" : "Those files are already attached")
            }
        } catch {
            inlineError = Self.scrub(error.localizedDescription)
        }
    }

    func removeAttachment(id: String) {
        guard let index = attachments.firstIndex(where: { $0.id == id }) else { return }
        let removed = attachments.remove(at: index)
        announce("Removed \(removed.displayName)")
    }

    func revealAttachment(id: String) {
        guard let reference = attachments.first(where: { $0.id == id }) else { return }
        do {
            let url = try SecurityScopedFiles.resolve(reference)
            NSWorkspace.shared.activateFileViewerSelecting([url])
        } catch {
            inlineError = Self.scrub(error.localizedDescription)
        }
    }

    func importSTLFromPanel() async {
        let urls = await NativeFilePanels.chooseSTLFiles()
        guard !closed, !urls.isEmpty else { return }
        await importSTL(urls: urls)
    }

    func importDroppedURLs(_ urls: [URL]) async -> Bool {
        let STLURLs = urls.filter { Self.isSTL($0) }
        guard STLURLs.count == urls.count, !STLURLs.isEmpty else {
            inlineError = "Drop STL files on the model stage. Use Attach for other reference files."
            return false
        }
        await importSTL(urls: STLURLs)
        return inlineError == nil
    }

    func importSTL(urls: [URL]) async {
        guard !closed else { return }
        do {
            let imports = try await Self.prepareSTLImports(urls: urls, validateMeshes: false)
            _ = await importSTL(imports)
        } catch {
            _ = finishSTLImportFailure(error)
        }
    }

    func importSTL(_ imports: [PreparedSTLImport]) async -> STLImportCompletion {
        guard !closed else {
            return .failure("The STL import was canceled because the workspace closed.")
        }
        inlineError = nil
        do {
            guard !imports.isEmpty else {
                throw RuntimeServiceError.transferFailed("No STL geometry was supplied.")
            }
            let versionID = UUID().uuidString
            let objects = imports.enumerated().map { index, item in
                DesignObjectRecord(
                    id: "local-\(versionID)-\(index)",
                    name: URL(fileURLWithPath: item.source.displayName)
                        .deletingPathExtension().lastPathComponent,
                    kind: "STL model",
                    disposition: "Imported",
                    quantity: 1,
                    material: nil,
                    vendor: nil,
                    manufacturerPartNumber: nil,
                    specification: nil,
                    CADFiles: [item.source.displayName],
                    metadata: [:],
                    boundsSummary: nil,
                    isVisible: true
                )
            }
            let sources = zip(imports, objects).map { item, object in
                ViewportMeshSource(
                    stableID: item.source.stableID,
                    displayName: item.source.displayName,
                    data: item.source.data,
                    selection: .object(object.id, versionID: versionID)
                )
            }
            try await viewport.replaceMeshes(sources, identity: versionID)
            guard !closed,
                  !Task.isCancelled,
                  viewport.modelIdentity == versionID
            else { throw CancellationError() }

            let artifacts = imports.map { item in
                ArtifactRecord(
                    id: UUID().uuidString,
                    name: item.source.displayName,
                    kind: "stl",
                    generation: nil,
                    availability: .saved,
                    byteCount: UInt64(item.source.data.count),
                    savedBookmarkData: item.bookmarkData,
                    lastError: nil
                )
            }
            let title = sources.count == 1
                ? sources[0].displayName.replacingOccurrences(of: ".stl", with: "", options: .caseInsensitive)
                : "Imported model"
            let localVersion = VersionRecord(
                id: versionID,
                displayName: title,
                state: .finished,
                intent: "Imported local STL",
                objects: objects,
                artifacts: artifacts
            )
            versions.append(localVersion)
            if designName == "Untitled Design" {
                designName = title
            }
            setSelection(.version(versionID), revealInspector: false)
            notice = WorkspaceNotice(
                kind: .information,
                message: sources.count == 1 ? "Loaded \(sources[0].displayName)." : "Loaded \(sources.count) STL files.",
                actionTitle: nil
            )
            announce(notice?.message ?? "Model loaded")
            return .success
        } catch {
            return finishSTLImportFailure(error)
        }
    }

    nonisolated static func prepareSTLImports(
        urls: [URL],
        validateMeshes: Bool
    ) async throws -> [PreparedSTLImport] {
        try await Task.detached(priority: .userInitiated) {
            guard urls.count <= maximumSTLCount else {
                throw NativeFileWorkflowError.limitExceeded(
                    "Import no more than \(maximumSTLCount) STL files at once."
                )
            }
            var aggregateBytes: UInt64 = 0
            var imports: [PreparedSTLImport] = []
            imports.reserveCapacity(urls.count)
            for url in urls {
                guard Self.isSTL(url) else {
                    throw NativeFileWorkflowError.unsupportedType(url.lastPathComponent)
                }
                let fileSize = try SecurityScopedFiles.fileSize(url: url)
                guard fileSize <= maximumSTLBytes else {
                    throw NativeFileWorkflowError.limitExceeded(
                        "\(url.lastPathComponent) exceeds the 256 MB STL input limit."
                    )
                }
                let nextAggregate = aggregateBytes.addingReportingOverflow(fileSize)
                guard !nextAggregate.overflow,
                      nextAggregate.partialValue <= maximumSTLAggregateBytes
                else {
                    throw NativeFileWorkflowError.limitExceeded(
                        "The selected STL files exceed the 512 MB import budget."
                    )
                }
                let remainingBudget = maximumSTLAggregateBytes - aggregateBytes
                let data = try SecurityScopedFiles.read(
                    url: url,
                    maximumBytes: min(maximumSTLBytes, remainingBudget)
                )
                let actualAggregate = aggregateBytes.addingReportingOverflow(UInt64(data.count))
                guard !actualAggregate.overflow,
                      actualAggregate.partialValue <= maximumSTLAggregateBytes
                else {
                    throw NativeFileWorkflowError.limitExceeded(
                        "The selected STL files exceed the 512 MB import budget."
                    )
                }
                aggregateBytes = actualAggregate.partialValue
                imports.append(PreparedSTLImport(
                    source: ViewportMeshSource(
                        stableID: UUID().uuidString,
                        displayName: url.lastPathComponent,
                        data: data
                    ),
                    bookmarkData: try SecurityScopedFiles.bookmark(for: url)
                ))
            }
            if validateMeshes {
                try MetalViewportModel.validateMeshes(imports.map(\.source))
            }
            return imports
        }.value
    }

    private func finishSTLImportFailure(_ error: Error) -> STLImportCompletion {
        let canceled = closed || Task.isCancelled || error is CancellationError
        let message = canceled
            ? "The STL import was canceled before it finished."
            : Self.scrub(error.localizedDescription)
        if !canceled {
            inlineError = message
            notice = WorkspaceNotice(
                kind: .error,
                message: "The STL could not be loaded. The prior valid model remains visible.",
                actionTitle: "Choose Another File…"
            )
            announce("Model import failed")
        }
        return .failure(message)
    }

    func submit(asAssistant: Bool = false, brief capturedBrief: String? = nil) async {
        let brief = (capturedBrief ?? draftBrief)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !brief.isEmpty,
              runtimeConnection.isReady,
              submissionBlockingVersion == nil
        else {
            if brief.isEmpty {
                inlineError = hasVersion
                    ? "Describe the change before creating a version."
                    : "Describe the design before creating it."
            } else if let blockingVersion = submissionBlockingVersion {
                if blockingVersion.state == .watchingStopped {
                    inlineError = "Local monitoring is stopped, but the server may still be running this version. Refresh until it reaches a terminal state before creating again."
                } else {
                    inlineError = "\(blockingVersion.displayName) is still active. You can keep editing this draft and create it after monitoring finishes."
                }
            } else if case let .offline(message) = runtimeConnection {
                inlineError = "Creation is unavailable offline. \(message)"
            } else {
                inlineError = "Wait for the configured runtime to become ready."
            }
            focusForgeShelf()
            return
        }

        inlineError = nil
        // The shipped studio has one explicit Assistant composer. Preserve
        // legacy mode fields for document migration, but do not let them route
        // the same visible action through different server behavior.
        let assistantMode: WorkspaceMode? = asAssistant ? .advanced : nil
        if assistantMode != nil {
            guard assistantAvailability.isInteractive
                || (runtimeConnection.isReady && assistantAvailability == .connecting)
            else {
                inlineError = "\(assistantAvailability.title). Use Settings or Change Server to recover."
                return
            }
            guard pendingAssistantTurnSubmissionID == nil else { return }
        }
        let assistantAllowsSearch = assistantMode != nil
            && assistantCapabilities.canSearch
            && chat.searchPermission.allowed
        let submissionID = UUID().uuidString
        let requestID = UUID().uuidString
        let candidateParent = selectedVersion ?? versions.last
        let parent: VersionRecord?
        if assistantMode != nil {
            // A failed pre-turn placeholder has an ID but no generation. It
            // cannot be valid protocol ancestry: Goal 1 requires generation
            // and version together. Preserve an explicitly selected valid
            // generation, otherwise fall back to the latest valid one.
            parent = candidateParent?.generation == nil
                ? versions.last(where: { $0.generation != nil })
                : candidateParent
        } else {
            parent = candidateParent
        }
        let placeholderID = UUID().uuidString
        let title = Self.versionTitle(from: brief, ordinal: versions.count + 1)
        let placeholder = VersionRecord(
            id: placeholderID,
            displayName: title,
            submissionID: submissionID,
            requestID: requestID,
            parentVersionID: parent?.id,
            parentRunID: parent?.runID,
            state: .submitting,
            intent: brief,
            monitoring: true
        )
        let legacyCapturedSend = assistantMode != nil && capturedBrief != nil && chat.draft.isEmpty
        if assistantMode == nil || legacyCapturedSend {
            versions.append(placeholder)
            setSelection(.version(placeholderID), revealInspector: false)
            resultReveal = ResultRevealState(
                submissionID: submissionID,
                versionID: placeholderID,
                inspectorDismissed: false,
                contextChanged: false,
                revealed: false
            )
        }
        pendingSubmittedDrafts[submissionID] = SubmittedDraft(
            brief: brief,
            startingPoint: startingPoint,
            attachmentIDs: attachments.map(\.id),
            archivedAttachments: attachments,
            placeholderVersionID: placeholderID,
            clearForgeOnAcceptance: true,
            parentRunID: parent?.runID,
            parentGeneration: parent?.generation
        )
        if assistantMode != nil {
            let beganAt = Date.now
            pendingAssistantSubmissionIDs.insert(submissionID)
            pendingAssistantTurnSubmissionID = submissionID
            pendingAssistantTurnBeganAt = beganAt
            turnTelemetry = TurnTelemetry(
                phase: .planning,
                inputTokens: nil,
                outputTokens: nil,
                additionalCostUSD: nil,
                completedSteps: nil,
                totalSteps: nil,
                beganAt: beganAt,
                recordedElapsedSeconds: nil,
                outcome: nil
            )
        }

        var stagedTransferIDs: [UInt64] = []
        do {
            let staged = try await stageAttachments(
                attachments,
                forAssistant: assistantMode != nil
            )
            stagedTransferIDs = staged.transferIDs
            var payload: [String: JSONValue]
            if let assistantMode {
                payload = [
                    "protocol_version": .integer(1),
                    "idempotency_key": .string(submissionID),
                    "workspace_id": .string(document.manifest.workspaceID),
                    "project_id": .string(document.manifest.workspaceID),
                    "conversation_id": .string(chat.conversationID),
                    "message": .string(brief),
                    "mode": .string(assistantMode.rawValue),
                    "attachments": .array(staged.assistantPayload),
                    "allow_web_search": .bool(assistantAllowsSearch),
                    "engineering_settings": assistantEngineeringSettings
                ]
                if let parent, let parentGeneration = parent.generation {
                    payload["parent_generation"] = .string(parentGeneration)
                    payload["parent_version"] = .string(parent.id)
                }
            } else {
                payload = [
                    "submission_id": .string(submissionID),
                    "brief": .string(brief),
                    "params": .object([:]),
                    "attachments": staged.submissionPayload,
                ]
                switch startingPoint {
                case .general:
                    break
                case .electronicsEnclosure, .adapterPlate:
                    payload["starting_point"] = .object([
                        "kind": .string("template"),
                        "family": .string(startingPoint.rawValue),
                    ])
                }
            }
            try await sendCommand(
                type: assistantMode == nil ? "submit" : "assistant_start_turn",
                payload: .object(payload),
                requestID: requestID
            )
            guard !closed, !Task.isCancelled else { return }
            if assistantMode != nil {
                chat.searchPermission.allowed = false
                chat.searchPermission.state = assistantAllowsSearch
                    ? "authorized_for_active_turn"
                    : "off"
                chat.searchPermission.queryDisclosure = nil
            }
            collapseForgeShelf()
            announce("Submitting \(title)")
        } catch {
            for transferID in stagedTransferIDs {
                await runtime.discardTransfer(id: transferID)
            }
            guard !closed, !Task.isCancelled else { return }
            if assistantMode == nil {
                updateVersion(id: placeholderID) { version in
                    version.state = .failed
                    version.lastError = Self.scrub(error.localizedDescription)
                    version.monitoring = false
                }
            }
            if assistantMode == nil {
                pendingSubmittedDrafts.removeValue(forKey: submissionID)
                inlineError = "The version was not submitted. \(Self.scrub(error.localizedDescription))"
            } else {
                pendingAssistantTurnSubmissionID = nil
                pendingAssistantTurnBeganAt = nil
                pendingAssistantSubmissionIDs.remove(submissionID)
                turnTelemetry = nil
                pendingSubmittedDrafts.removeValue(forKey: submissionID)
                if legacyCapturedSend {
                    chat.draft = brief
                    draftBrief = brief
                }
                inlineError = "The assistant did not accept this turn. Your draft and attachments are preserved."
            }
            shelfExpanded = true
            announce("Submission failed")
        }
    }

    func tryAgain() async {
        guard canTryAgain,
              let sourceVersion = selectedVersion,
              let sourceSubmissionID = sourceVersion.submissionID,
              let snapshot = acceptedRequests.last(where: { $0.submissionID == sourceSubmissionID })
        else {
            inlineError = tryAgainDisabledReason
            return
        }

        let submissionID = UUID().uuidString
        let requestID = UUID().uuidString
        let placeholderID = UUID().uuidString
        let title = "Try Again — \(sourceVersion.displayName)"
        versions.append(VersionRecord(
            id: placeholderID,
            displayName: title,
            submissionID: submissionID,
            requestID: requestID,
            parentVersionID: sourceVersion.id,
            parentRunID: sourceVersion.runID,
            state: .submitting,
            intent: snapshot.brief,
            monitoring: true
        ))
        setSelection(.version(placeholderID), revealInspector: false)
        resultReveal = ResultRevealState(
            submissionID: submissionID,
            versionID: placeholderID,
            inspectorDismissed: false,
            contextChanged: false,
            revealed: false
        )
        pendingSubmittedDrafts[submissionID] = SubmittedDraft(
            brief: snapshot.brief,
            startingPoint: snapshot.startingPoint,
            attachmentIDs: snapshot.attachmentIDs,
            archivedAttachments: snapshot.archivedAttachments ?? [],
            placeholderVersionID: placeholderID,
            clearForgeOnAcceptance: false,
            parentRunID: sourceVersion.runID,
            parentGeneration: sourceVersion.generation
        )

        do {
            try await sendCommand(
                type: "retry",
                payload: .object([
                    "submission_id": .string(submissionID),
                    "original_submission_id": .string(sourceSubmissionID),
                ]),
                requestID: requestID
            )
            guard !closed, !Task.isCancelled else { return }
            announce("Trying \(sourceVersion.displayName) again")
        } catch {
            guard !closed, !Task.isCancelled else { return }
            updateVersion(id: placeholderID) { version in
                version.state = .failed
                version.lastError = Self.scrub(error.localizedDescription)
                version.monitoring = false
            }
            pendingSubmittedDrafts.removeValue(forKey: submissionID)
            inlineError = "Try Again was not submitted. \(Self.scrub(error.localizedDescription))"
        }
    }

    func refresh() async {
        if connectionTask != nil {
            await start()
        }
        guard !closed, !Task.isCancelled else { return }
        if subscriberID == nil {
            await reconnect()
            return
        }
        do {
            try await sendCommand(type: "refresh_runs", payload: .object([:]))
        } catch {
            guard !closed, !Task.isCancelled else { return }
            inlineError = Self.scrub(error.localizedDescription)
        }
    }

    func reconnect() async {
        guard !closed else { return }
        if connectionTask != nil {
            await start()
            if subscriberID != nil { return }
        }
        let previousEventTask = eventTask
        previousEventTask?.cancel()
        eventTask = nil
        if let subscriberID {
            await runtime.disconnect(subscriberID: subscriberID)
            self.subscriberID = nil
        }
        await previousEventTask?.value
        guard !closed, !Task.isCancelled else { return }
        started = false
        inlineError = nil
        await start()
    }

    func stopWatching() async {
        if let turnID = chat.activeTurnID {
            do {
                try await sendCommand(type: "assistant_cancel_turn", payload: .object([
                    "turn_id": .string(turnID),
                    "conversation_id": .string(chat.conversationID)
                ]))
            } catch {
                inlineError = Self.scrub(error.localizedDescription)
            }
            return
        }
        if let submissionID = pendingAssistantTurnSubmissionID,
           pendingAssistantSubmissionIDs.contains(submissionID)
        {
            let pending = pendingSubmittedDrafts[submissionID]
            do {
                try await runtime.closeWorkspace(workspaceID: id)
                runtimeWorkspaceOpened = false
                pendingAssistantTurnSubmissionID = nil
                pendingAssistantTurnBeganAt = nil
                pendingAssistantSubmissionIDs.remove(submissionID)
                pendingSubmittedDrafts.removeValue(forKey: submissionID)
                turnTelemetry = nil
                if chat.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                   let pending
                {
                    chat.draft = pending.brief
                    draftBrief = pending.brief
                }
                if attachments.isEmpty, let pending {
                    attachments = pending.archivedAttachments.map { attachment in
                        var restored = attachment
                        restored.transferState = .pending
                        restored.transferProgress = 0
                        restored.transferError = nil
                        return restored
                    }
                }
                chat.cancellation = .serverMayContinue
                cancellationRequested = false
                cancellationConfirmed = false
                notice = WorkspaceNotice(
                    kind: .attention,
                    message: "Stopped local assistant startup. The server may continue if it had already accepted the turn.",
                    actionTitle: "Reconnect"
                )
                await reconnect()
            } catch {
                cancellationRequested = false
                inlineError = Self.scrub(error.localizedDescription)
            }
            return
        }
        if let index = versions.lastIndex(where: {
            guard let submissionID = $0.submissionID else { return false }
            return pendingAssistantSubmissionIDs.contains(submissionID) && $0.runID == nil
        }), let submissionID = versions[index].submissionID {
            do {
                try await runtime.closeWorkspace(workspaceID: id)
                runtimeWorkspaceOpened = false
                if pendingAssistantTurnSubmissionID == submissionID {
                    pendingAssistantTurnSubmissionID = nil
                    pendingAssistantTurnBeganAt = nil
                    turnTelemetry = nil
                }
                pendingAssistantSubmissionIDs.remove(submissionID)
                pendingSubmittedDrafts.removeValue(forKey: submissionID)
                versions[index].state = .watchingStopped
                versions[index].monitoring = false
                versions[index].finishedAt = .now
                versions[index].lastError = "Local assistant startup was canceled. The server may continue if it had already accepted the turn."
                for attachmentIndex in attachments.indices
                    where attachments[attachmentIndex].transferState == .uploading
                {
                    attachments[attachmentIndex].transferState = .canceled
                    attachments[attachmentIndex].transferProgress = 0
                }
                chat.cancellation = .serverMayContinue
                cancellationRequested = false
                cancellationConfirmed = false
                notice = WorkspaceNotice(
                    kind: .attention,
                    message: "Stopped local assistant startup. The server may continue if it had already accepted the turn.",
                    actionTitle: "Reconnect"
                )
                await reconnect()
            } catch {
                cancellationRequested = false
                inlineError = Self.scrub(error.localizedDescription)
            }
            return
        }
        guard let version = selectedVersion ?? activeVersion, let runID = version.runID else {
            inlineError = "Select a monitored version first."
            return
        }
        do {
            try await sendCommand(
                type: "stop_watching",
                payload: .object(["run_id": .string(runID)])
            )
        } catch {
            guard !closed, !Task.isCancelled else { return }
            inlineError = Self.scrub(error.localizedDescription)
        }
    }

    func loadEditTargets() async {
        guard let version = selectedVersion, let runID = version.runID else {
            editTargets = []
            editTargetsRunID = nil
            editTargetsGeneration = nil
            return
        }
        editTargets = []
        editTargetsRunID = nil
        editTargetsGeneration = nil
        do {
            try await sendTrackedRead(
                key: .editTargets(runID),
                type: "load_edit_targets",
                payload: .object(["run_id": .string(runID)])
            )
        } catch {
            if !closed, !Task.isCancelled, selectedVersion?.runID == runID {
                inlineError = Self.scrub(error.localizedDescription)
            }
        }
    }

    func setPendingEdit(target: EditTargetEvent, value: PendingScalarValue) {
        if let index = pendingEdits.firstIndex(where: { $0.id == target.id }) {
            pendingEdits[index].value = value
        } else {
            pendingEdits.append(PendingEdit(target: target, value: value))
        }
    }

    func discardPendingEdits() {
        pendingEdits.removeAll()
    }

    func createIteration() async {
        guard !pendingEdits.isEmpty else {
            inlineError = "Change at least one supported value before creating a version."
            return
        }
        guard let parent = selectedVersion,
              let runID = parent.runID,
              let generation = parent.generation
        else {
            inlineError = "This version does not expose a stable run and generation for refinement."
            return
        }
        guard editTargetsRunID == runID,
              editTargetsGeneration == generation,
              pendingEdits.allSatisfy({ $0.target.runID == runID && $0.target.generation == generation })
        else {
            inlineError = "Editable values are stale for this version. Reload them before creating a child version."
            return
        }
        guard submissionBlockingVersion == nil else {
            inlineError = submitDisabledReason
            return
        }

        let submissionID = UUID().uuidString
        let requestID = UUID().uuidString
        let placeholderID = UUID().uuidString
        let summary = pendingEdits.map { "\($0.target.label)" }.joined(separator: ", ")
        versions.append(VersionRecord(
            id: placeholderID,
            displayName: Self.versionTitle(from: summary, ordinal: versions.count + 1),
            submissionID: submissionID,
            requestID: requestID,
            parentVersionID: parent.id,
            parentRunID: runID,
            state: .submitting,
            intent: summary,
            monitoring: true
        ))
        setSelection(.version(placeholderID), revealInspector: false)
        resultReveal = ResultRevealState(
            submissionID: submissionID,
            versionID: placeholderID,
            inspectorDismissed: false,
            contextChanged: false,
            revealed: false
        )

        let edits: [JSONValue] = pendingEdits.map { edit in
            .object([
                "entity": .string(edit.target.entity),
                "field": .string(edit.target.field),
                "value": edit.value.JSON,
            ])
        }
        pendingSubmittedDrafts[submissionID] = SubmittedDraft(
            brief: summary,
            startingPoint: .general,
            attachmentIDs: [],
            archivedAttachments: [],
            placeholderVersionID: placeholderID,
            clearForgeOnAcceptance: false,
            parentRunID: runID,
            parentGeneration: generation
        )
        do {
            try await sendCommand(
                type: "iterate",
                payload: .object([
                    "submission_id": .string(submissionID),
                    "parent_run_id": .string(runID),
                    "parent_generation": .string(generation),
                    "edits": .array(edits),
                ]),
                requestID: requestID
            )
            guard !closed, !Task.isCancelled else { return }
            announce("Creating a child version")
        } catch {
            guard !closed, !Task.isCancelled else { return }
            updateVersion(id: placeholderID) { version in
                version.state = .failed
                version.lastError = Self.scrub(error.localizedDescription)
                version.monitoring = false
            }
            pendingSubmittedDrafts.removeValue(forKey: submissionID)
            inlineError = "The child version was not submitted. \(Self.scrub(error.localizedDescription))"
        }
    }

    func viewSelectedArtifact() async {
        guard let version = selectedVersion, let artifact = selectedArtifact else {
            inlineError = "Select a renderable export first."
            return
        }
        guard artifact.isSTL else {
            inlineError = "\(artifact.name) is not an STL that the model stage can render."
            return
        }
        let expectedSelection = selection
        let expectedGeneration = selectionGeneration
        if let bookmark = artifact.savedBookmarkData {
            do {
                let url = try SecurityScopedFiles.resolve(bookmark: bookmark, displayName: artifact.name)
                try await loadSTLForViewport(
                    url: url,
                    stableID: artifact.id,
                    identity: version.id,
                    expectedSelection: expectedSelection,
                    generation: expectedGeneration
                )
            } catch {
                guard !closed,
                      !Task.isCancelled,
                      selection == expectedSelection,
                      selectionGeneration == expectedGeneration
                else { return }
                inlineError = Self.scrub(error.localizedDescription)
            }
            return
        }
        await requestArtifact(version: version, artifact: artifact, purpose: .view, destination: nil)
    }

    func saveSelectedArtifact() async {
        guard let version = selectedVersion, let artifact = selectedArtifact else {
            inlineError = "Select an export first."
            return
        }
        await saveArtifact(version: version, artifact: artifact)
    }

    func saveMultipleSelectedArtifacts() async {
        let targets: [(VersionRecord, ArtifactRecord)] = selectedItems.compactMap { item in
            guard item.kind == .export,
                  let versionID = item.versionID,
                  let artifactID = item.resourceID,
                  let version = versions.first(where: { $0.id == versionID || $0.runID == versionID }),
                  let artifact = version.artifacts.first(where: { $0.id == artifactID })
            else { return nil }
            return (version, artifact)
        }
        guard !targets.isEmpty else {
            inlineError = "Select one or more compatible exports first."
            return
        }
        for (version, artifact) in targets {
            await saveArtifact(version: version, artifact: artifact)
        }
    }

    private func saveArtifact(version: VersionRecord, artifact: ArtifactRecord) async {
        let capturedSelection = selection
        let capturedGeneration = selectionGeneration
        let contentType = UTType(filenameExtension: URL(fileURLWithPath: artifact.name).pathExtension)
        guard let destination = await NativeFilePanels.saveDestination(
            suggestedName: artifact.name,
            contentType: contentType
        ), !closed,
           selection == capturedSelection,
           selectionGeneration == capturedGeneration
        else { return }

        if let bookmark = artifact.savedBookmarkData {
            do {
                let source = try SecurityScopedFiles.resolve(bookmark: bookmark, displayName: artifact.name)
                let data = try await Task.detached {
                    try SecurityScopedFiles.read(
                        url: source,
                        maximumBytes: Self.maximumSTLBytes
                    )
                }.value
                guard !closed,
                      !Task.isCancelled,
                      selection == capturedSelection,
                      selectionGeneration == capturedGeneration
                else { return }
                try await AtomicFileWriter.write(data, to: destination)
                lastSavedURL = destination
                do {
                    try recordSavedArtifact(
                        versionID: version.id,
                        artifactID: artifact.id,
                        url: destination
                    )
                    notice = WorkspaceNotice(
                        kind: .information,
                        message: "Saved \(artifact.name).",
                        actionTitle: "Reveal"
                    )
                    announce("Saved \(artifact.name)")
                } catch {
                    let message = "Saved \(artifact.name), but Lattice could not retain its project reference. Reveal opens the committed file."
                    inlineError = message
                    notice = WorkspaceNotice(
                        kind: .attention,
                        message: message,
                        actionTitle: "Reveal"
                    )
                    announce("Saved \(artifact.name) with a reference warning")
                }
            } catch {
                guard !closed,
                      !Task.isCancelled,
                      selection == capturedSelection,
                      selectionGeneration == capturedGeneration
                else { return }
                inlineError = Self.scrub(error.localizedDescription)
            }
            return
        }
        await requestArtifact(version: version, artifact: artifact, purpose: .save, destination: destination)
    }

    func downloadSelectedPackage() async {
        guard let version = selectedVersion, let runID = version.runID else {
            inlineError = "A registered remote version is required to download a package."
            return
        }
        let capturedSelection = selection
        let capturedGeneration = selectionGeneration
        let suggested = "\(Self.safeFilename(designName))-\(versions.firstIndex(where: { $0.id == version.id }).map { $0 + 1 } ?? versions.count).zip"
        guard let destination = await NativeFilePanels.saveDestination(
            suggestedName: suggested,
            contentType: .zip
        ), !closed,
           selection == capturedSelection,
           selectionGeneration == capturedGeneration
        else { return }
        let requestID = UUID().uuidString
        pendingTransferIntents[requestID] = .package(
            versionID: version.id,
            selection: capturedSelection,
            selectionGeneration: capturedGeneration,
            destination: destination
        )
        do {
            try await sendCommand(
                type: "download_package",
                payload: .object(["run_id": .string(runID)]),
                requestID: requestID
            )
        } catch {
            pendingTransferIntents.removeValue(forKey: requestID)
            rememberHandledCorrelatedError(requestID)
            guard !closed,
                  !Task.isCancelled,
                  selection == capturedSelection,
                  selectionGeneration == capturedGeneration
            else { return }
            inlineError = Self.scrub(error.localizedDescription)
        }
    }

    func revealSelectedArtifact() {
        guard let artifact = selectedArtifact, let bookmark = artifact.savedBookmarkData else {
            inlineError = "Reveal becomes available after a successful local save."
            return
        }
        do {
            let url = try SecurityScopedFiles.resolve(bookmark: bookmark, displayName: artifact.name)
            NSWorkspace.shared.activateFileViewerSelecting([url])
        } catch {
            inlineError = Self.scrub(error.localizedDescription)
        }
    }

    func revealLastSavedItem() {
        guard let lastSavedURL else {
            inlineError = "Reveal becomes available after a successful local save."
            return
        }
        NSWorkspace.shared.activateFileViewerSelecting([lastSavedURL])
    }

    func isTryAgainReproducible(versionID: String) -> Bool {
        guard submissionBlockingVersion == nil,
              let version = versions.first(where: { $0.id == versionID || $0.runID == versionID }),
              version.retryAvailable == true,
              versions.last(where: { $0.retryAvailable == true })?.id == version.id,
              let submissionID = version.submissionID,
              let snapshot = acceptedRequests.last(where: { $0.submissionID == submissionID })
        else { return false }
        let archived = snapshot.archivedAttachments ?? []
        return archived.count == snapshot.attachmentIDs.count
            && archived.allSatisfy { (try? SecurityScopedFiles.resolve($0)) != nil }
    }

    func copyDiagnostics() {
        let versionLine = selectedVersion.map {
            "version=\($0.id) run=\($0.runID ?? "unregistered") state=\($0.state.rawValue)"
        } ?? "version=none"
        let diagnosticLines = diagnostics.suffix(20).map {
            "\($0.eventType): \(Self.scrub($0.message))"
        }
        let text = (["Lattice bridge \(bridgeVersion)", versionLine] + diagnosticLines)
            .joined(separator: "\n")
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        announce("Copied diagnostics")
    }

    func requestDetails(for version: VersionRecord) async {
        guard let runID = version.runID else { return }
        do {
            try await sendTrackedRead(
                key: .runDetails(runID),
                type: "load_run_details",
                payload: .object(["run_id": .string(runID)])
            )
        } catch {
            if !closed, !Task.isCancelled, selectedVersion?.runID == runID {
                inlineError = Self.scrub(error.localizedDescription)
            }
        }
    }

    func requestArtifact(
        version: VersionRecord,
        artifact: ArtifactRecord,
        purpose: TransferReadyEvent.Purpose,
        destination: URL?,
        batchArtifactIDs: [String]? = nil
    ) async {
        guard let runID = version.runID else {
            inlineError = "This export is not registered with a remote version."
            return
        }
        let key = "\(runID):\(artifact.name):\(purpose.rawValue)"
        if requestedArtifactKeys.contains(key) {
            if purpose == .view {
                refreshPendingViewIntent(
                    versionID: version.id,
                    artifactID: artifact.id,
                    batchArtifactIDs: batchArtifactIDs ?? [artifact.id]
                )
            }
            return
        }
        requestedArtifactKeys.insert(key)
        let requestID = UUID().uuidString
        switch purpose {
        case .view:
            pendingTransferIntents[requestID] = .view(
                versionID: version.id,
                artifactID: artifact.id,
                batchArtifactIDs: batchArtifactIDs ?? [artifact.id],
                selection: selection,
                selectionGeneration: selectionGeneration,
                priorAvailability: artifact.availability
            )
        case .save:
            guard let destination else {
                requestedArtifactKeys.remove(key)
                return
            }
            pendingTransferIntents[requestID] = .save(
                versionID: version.id,
                artifactID: artifact.id,
                selection: selection,
                selectionGeneration: selectionGeneration,
                priorAvailability: artifact.availability,
                destination: destination
            )
        case .package, .unknown:
            requestedArtifactKeys.remove(key)
            return
        }
        updateArtifact(versionID: version.id, artifactID: artifact.id) { item in
            item.availability = .requested
            item.lastError = nil
        }
        do {
            try await sendCommand(
                type: "download_artifact",
                payload: .object([
                    "run_id": .string(runID),
                    "name": .string(artifact.name),
                    "purpose": .string(purpose.rawValue),
                ]),
                requestID: requestID
            )
        } catch {
            let intent = pendingTransferIntents.removeValue(forKey: requestID)
            requestedArtifactKeys.remove(key)
            rememberHandledCorrelatedError(requestID)
            guard let intent else { return }
            guard !closed, !Task.isCancelled else {
                restoreArtifactRequestState(for: intent)
                return
            }
            let message = Self.scrub(error.localizedDescription)
            if case .save = intent {
                restoreArtifactRequestState(for: intent, errorMessage: message)
            } else {
                updateArtifact(versionID: version.id, artifactID: artifact.id) { item in
                    item.availability = .failed
                    item.lastError = message
                }
            }
            guard intentSelectionIsCurrent(intent)
            else { return }
            inlineError = message
        }
    }

    private func refreshPendingViewIntent(
        versionID: String,
        artifactID: String,
        batchArtifactIDs: [String]
    ) {
        for requestID in Array(pendingTransferIntents.keys) {
            guard let intent = pendingTransferIntents[requestID],
                  case let .view(
                      pendingVersionID,
                      pendingArtifactID,
                      existingBatchArtifactIDs,
                      _,
                      _,
                      priorAvailability
                  ) = intent,
                  pendingVersionID == versionID,
                  pendingArtifactID == artifactID
            else { continue }
            let refreshedBatchIDs = Array(
                Set(existingBatchArtifactIDs).union(batchArtifactIDs)
            ).sorted()
            pendingTransferIntents[requestID] = .view(
                versionID: versionID,
                artifactID: artifactID,
                batchArtifactIDs: refreshedBatchIDs,
                selection: selection,
                selectionGeneration: selectionGeneration,
                priorAvailability: priorAvailability
            )
            return
        }
    }

    func stageAttachments(
        _ references: [AttachmentReference],
        forAssistant: Bool
    ) async throws -> (
        submissionPayload: JSONValue,
        assistantPayload: [JSONValue],
        transferIDs: [UInt64]
    ) {
        guard references.count <= Self.maximumAttachmentCount else {
            throw RuntimeServiceError.transferFailed(
                "Attach no more than \(Self.maximumAttachmentCount) files to one version."
            )
        }
        var values: [JSONValue] = []
        var assistantValues: [JSONValue] = []
        var transferIDs: [UInt64] = []
        var stagedByteCount = 0
        do {
            for reference in references {
                guard !closed else { throw RuntimeServiceError.unavailable }
                if let index = attachments.firstIndex(where: { $0.id == reference.id }) {
                    attachments[index].transferState = .uploading
                    attachments[index].transferProgress = 0
                    attachments[index].transferError = nil
                }
                let data = try await SecurityScopedFiles.read(
                    reference: reference,
                    maximumBytes: Self.maximumAttachmentBytes
                )
                guard !closed else { throw RuntimeServiceError.unavailable }
                guard data.count <= Int(Self.maximumAttachmentBytes) else {
                    throw RuntimeServiceError.transferFailed(
                        "\(reference.displayName) exceeds the 5 MB attachment limit."
                    )
                }
                guard stagedByteCount + data.count <= Int(Self.maximumSubmissionAttachmentBytes) else {
                    throw RuntimeServiceError.transferFailed(
                        "The attachments exceed the 20 MB total limit for one version."
                    )
                }
                let transferID = try await runtime.stageTransfer(
                    data: data,
                    displayName: reference.displayName,
                    workspaceID: id
                )
                transferIDs.append(transferID)
                stagedByteCount += data.count
                let sha256 = AttachmentPolicy.sha256(data)
                if let index = attachments.firstIndex(where: { $0.id == reference.id }) {
                    attachments[index].sha256 = sha256
                    attachments[index].byteCount = UInt64(data.count)
                    attachments[index].transferState = forAssistant ? .uploading : .ready
                    attachments[index].transferProgress = forAssistant ? 0.05 : 1
                }
                values.append(.object([
                    "transfer_id": .unsignedInteger(transferID),
                    "filename": .string(reference.displayName),
                    "kind": .string(reference.contentTypeIdentifier),
                    "provenance": .object([:]),
                ]))
                assistantValues.append(.object([
                    "transfer_id": .unsignedInteger(transferID),
                    "sha256": .string(sha256),
                    "display_filename": .string(reference.displayName),
                    "media_type": .string(Self.assistantMediaType(for: reference)),
                    "size_bytes": .unsignedInteger(UInt64(data.count)),
                    "kind": .string(Self.assistantAttachmentKind(for: reference)),
                ]))
            }
            return (.array(values), assistantValues, transferIDs)
        } catch {
            for transferID in transferIDs {
                await runtime.discardTransfer(id: transferID)
            }
            let message = Self.scrub(error.localizedDescription)
            for index in attachments.indices where attachments[index].transferState == .uploading {
                attachments[index].transferState = .failed
                attachments[index].transferError = message
            }
            throw error
        }
    }

    nonisolated private static func assistantMediaType(for reference: AttachmentReference) -> String {
        UTType(reference.contentTypeIdentifier)?.preferredMIMEType ?? "application/octet-stream"
    }

    nonisolated private static func assistantAttachmentKind(for reference: AttachmentReference) -> String {
        switch URL(fileURLWithPath: reference.displayName).pathExtension.lowercased() {
        case "stl", "step", "stp": "cad"
        case "png", "jpg", "jpeg", "heic": "image"
        case "pdf": "pdf"
        case "txt", "md", "json": "text"
        case "latticeproject": "project"
        default: "reference"
        }
    }

    func selectionDidChange(
        expectedSelection: WorkspaceSelection?,
        generation: UInt64,
        requestRemoteDetails: Bool = true,
        revealInspector: Bool = true
    ) async {
        guard !closed,
              !Task.isCancelled,
              selection == expectedSelection,
              selectionGeneration == generation
        else { return }
        guard let expectedSelection else {
            setInspectorPresented(false, manually: false)
            return
        }
        if revealInspector, expectedSelection.kind != .design {
            setInspectorPresented(true, manually: false)
        }
        let version: VersionRecord?
        if let versionID = expectedSelection.versionID {
            version = versions.first { $0.id == versionID || $0.runID == versionID }
        } else {
            version = versions.last
        }
        guard let version else { return }
        if requestRemoteDetails, version.runID != nil {
            await requestDetails(for: version)
        }
        guard selection == expectedSelection, selectionGeneration == generation else { return }
        await loadOrRequestSTLArtifacts(
            for: version,
            expectedSelection: expectedSelection,
            generation: generation,
            allowRemoteRequests: requestRemoteDetails
        )
    }

    func loadOrRequestSTLArtifacts(
        for version: VersionRecord,
        expectedSelection: WorkspaceSelection?,
        generation: UInt64,
        allowRemoteRequests: Bool = true,
        forceReload: Bool = false
    ) async {
        let artifacts = version.artifacts.filter(\.isSTL)
        guard !closed,
              !Task.isCancelled,
              selection == expectedSelection,
              selectionGeneration == generation
        else { return }
        guard !artifacts.isEmpty else {
            if !viewport.hasGeometry {
                await restorePriorValidGeometry(
                    before: version,
                    expectedSelection: expectedSelection,
                    generation: generation
                )
            }
            return
        }
        if !forceReload, viewport.modelIdentity == version.id {
            return
        }
        let artifactIDs = artifacts.map(\.id)
        do {
            let loaded = try await loadArtifactBatchIfAvailable(
                version: version,
                artifacts: artifacts,
                expectedSelection: expectedSelection,
                generation: generation
            )
            guard !closed,
                  selection == expectedSelection,
                  selectionGeneration == generation
            else { return }
            if loaded {
                return
            }
        } catch {
            guard selection == expectedSelection, selectionGeneration == generation else { return }
            inlineError = Self.scrub(error.localizedDescription)
            return
        }
        guard allowRemoteRequests else { return }
        for artifact in artifacts where artifact.savedBookmarkData == nil && artifact.availability != .failed {
            let key = "\(version.runID ?? version.id):\(artifact.name)"
            if await ArtifactCache.shared.cachedURL(for: key) == nil {
                await requestArtifact(
                    version: version,
                    artifact: artifact,
                    purpose: .view,
                    destination: nil,
                    batchArtifactIDs: artifactIDs
                )
            }
        }
    }

    private func restorePriorValidGeometry(
        before selectedVersion: VersionRecord,
        expectedSelection: WorkspaceSelection?,
        generation: UInt64
    ) async {
        guard let selectedIndex = versions.firstIndex(where: { $0.id == selectedVersion.id }),
              selectedIndex > versions.startIndex
        else { return }

        for candidate in versions[..<selectedIndex].reversed() {
            guard !closed,
                  !Task.isCancelled,
                  selection == expectedSelection,
                  selectionGeneration == generation
            else { return }
            let candidateArtifacts = candidate.artifacts.filter(\.isSTL)
            guard !candidateArtifacts.isEmpty else { continue }
            do {
                let loaded = try await loadArtifactBatchIfAvailable(
                    version: candidate,
                    artifacts: candidateArtifacts,
                    expectedSelection: expectedSelection,
                    generation: generation
                )
                guard loaded else { continue }
                notice = WorkspaceNotice(
                    kind: .attention,
                    message: "\(selectedVersion.displayName) has no viewable STL. Showing the prior valid model from \(candidate.displayName).",
                    actionTitle: "Inspect Evidence"
                )
                return
            } catch {
                diagnostics.append(BridgeDiagnostic(
                    eventType: "camera_restoration_fallback",
                    message: Self.scrub(error.localizedDescription),
                    rawPayload: nil
                ))
            }
        }
    }

    func loadArtifactBatchIfAvailable(
        version: VersionRecord,
        artifacts: [ArtifactRecord],
        expectedSelection: WorkspaceSelection?,
        generation: UInt64
    ) async throws -> Bool {
        var locations: [(ArtifactRecord, URL, WorkspaceSelection)] = []
        for artifact in artifacts {
            let selection = version.objects.first { object in
                object.CADFiles.contains { CADFile in
                    URL(fileURLWithPath: CADFile).lastPathComponent
                        .localizedCaseInsensitiveCompare(artifact.name) == .orderedSame
                }
            }.map { object in
                WorkspaceSelection.object(object.id, versionID: version.id)
            } ?? .export(artifact.id, versionID: version.id)
            if let bookmark = artifact.savedBookmarkData {
                let url = try SecurityScopedFiles.resolve(bookmark: bookmark, displayName: artifact.name)
                locations.append((artifact, url, selection))
            } else {
                let key = "\(version.runID ?? version.id):\(artifact.name)"
                guard let url = await ArtifactCache.shared.cachedURL(for: key) else { return false }
                locations.append((artifact, url, selection))
            }
        }
        let sources = try await Task.detached(priority: .userInitiated) {
            guard locations.count <= Self.maximumSTLCount else {
                throw NativeFileWorkflowError.limitExceeded(
                    "Load no more than \(Self.maximumSTLCount) STL artifacts at once."
                )
            }
            var aggregateBytes: UInt64 = 0
            var sources: [ViewportMeshSource] = []
            sources.reserveCapacity(locations.count)
            for (artifact, url, selection) in locations {
                do {
                    let remainingBudget = Self.maximumSTLAggregateBytes - aggregateBytes
                    let data = try SecurityScopedFiles.read(
                        url: url,
                        maximumBytes: min(Self.maximumSTLBytes, remainingBudget)
                    )
                    aggregateBytes += UInt64(data.count)
                    sources.append(ViewportMeshSource(
                        stableID: artifact.id,
                        displayName: artifact.name,
                        data: data,
                        selection: selection
                    ))
                } catch {
                    throw ViewportMeshSourceFailure(
                        stableID: artifact.id,
                        displayName: artifact.name,
                        reason: Self.scrub(error.localizedDescription)
                    )
                }
            }
            return sources
        }.value
        guard !closed,
              !Task.isCancelled,
              selection == expectedSelection,
              selectionGeneration == generation
        else { return true }
        try await viewport.replaceMeshes(sources, identity: version.id)
        guard !closed,
              !Task.isCancelled,
              selection == expectedSelection,
              selectionGeneration == generation
        else { return true }
        return viewport.modelIdentity == version.id
    }

    func updateVersion(id: String, _ mutation: (inout VersionRecord) -> Void) {
        guard let index = versions.firstIndex(where: { $0.id == id || $0.runID == id }) else { return }
        mutation(&versions[index])
    }

    func updateArtifact(
        versionID: String,
        artifactID: String,
        _ mutation: (inout ArtifactRecord) -> Void
    ) {
        guard let versionIndex = versions.firstIndex(where: { $0.id == versionID }),
              let artifactIndex = versions[versionIndex].artifacts.firstIndex(where: { $0.id == artifactID })
        else { return }
        mutation(&versions[versionIndex].artifacts[artifactIndex])
    }

    func recordSavedArtifact(versionID: String, artifactID: String, url: URL) throws {
        let bookmark = try SecurityScopedFiles.bookmark(for: url)
        updateArtifact(versionID: versionID, artifactID: artifactID) { artifact in
            artifact.savedBookmarkData = bookmark
            artifact.availability = .saved
            artifact.lastError = nil
        }
    }

    private func loadSTLForViewport(
        url: URL,
        stableID: String,
        identity: String,
        expectedSelection: WorkspaceSelection?,
        generation: UInt64
    ) async throws {
        guard !closed else { throw RuntimeServiceError.unavailable }
        guard selection == expectedSelection, selectionGeneration == generation else { return }
        let data = try await Task.detached(priority: .userInitiated) {
            try SecurityScopedFiles.read(
                url: url,
                maximumBytes: Self.maximumSTLBytes
            )
        }.value
        guard !closed, !Task.isCancelled else { throw CancellationError() }
        guard selection == expectedSelection, selectionGeneration == generation else { return }
        try await viewport.replaceMeshes(
            [ViewportMeshSource(
                stableID: stableID,
                displayName: url.lastPathComponent,
                data: data,
                selection: expectedSelection
            )],
            identity: identity
        )
    }

    nonisolated static func isSTL(_ url: URL) -> Bool {
        if url.pathExtension.lowercased() == "stl" { return true }
        return (try? url.resourceValues(forKeys: [.contentTypeKey]).contentType)?.conforms(to: .stereolithography) == true
    }

    nonisolated static func isSupportedAttachment(_ url: URL) -> Bool {
        guard url.isFileURL,
              let values = try? url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey, .contentTypeKey]),
              values.isRegularFile == true,
              values.isSymbolicLink != true
        else { return false }
        let extensionAllowed = AttachmentPolicy.allowedExtensions.contains(url.pathExtension.lowercased())
        guard extensionAllowed else { return false }
        guard let contentType = values.contentType else { return true }
        return [UTType.data, .image, .pdf, .plainText, .stereolithography].contains {
            contentType.conforms(to: $0)
        } || ["step", "stp", "json", "md"].contains(url.pathExtension.lowercased())
    }

    nonisolated static func versionTitle(from brief: String, ordinal: Int) -> String {
        let oneLine = brief
            .split(whereSeparator: \.isNewline)
            .first
            .map(String.init)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard !oneLine.isEmpty else { return "Version \(ordinal)" }
        return oneLine.count > 48 ? "\(oneLine.prefix(47))…" : oneLine
    }

    nonisolated static func safeFilename(_ value: String) -> String {
        let allowed = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "-_"))
        let mapped = value.unicodeScalars.map { allowed.contains($0) ? Character(String($0)) : "-" }
        let result = String(mapped).replacingOccurrences(of: "--", with: "-")
        return result.trimmingCharacters(in: CharacterSet(charactersIn: "-"))
    }
}

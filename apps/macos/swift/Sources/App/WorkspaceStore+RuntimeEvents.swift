import Foundation

struct HistoryRestoreProjectionScope: Equatable, Sendable {
    let historyWorkspaceID: HistoryWorkspaceID
    let historyRunID: HistoryRunID
    let historySelectionGeneration: UInt64
    let workspaceSelection: WorkspaceSelection?
    let workspaceSelectionGeneration: UInt64

    init?(
        history: HistoryState,
        workspaceSelection: WorkspaceSelection?,
        workspaceSelectionGeneration: UInt64
    ) {
        guard history.lifecycle == .open, let runID = history.runID else {
            return nil
        }
        historyWorkspaceID = history.workspaceID
        historyRunID = runID
        historySelectionGeneration = history.selectionGeneration
        self.workspaceSelection = workspaceSelection
        self.workspaceSelectionGeneration = workspaceSelectionGeneration
    }

    func matches(
        history: HistoryState,
        workspaceSelection: WorkspaceSelection?,
        workspaceSelectionGeneration: UInt64
    ) -> Bool {
        history.lifecycle == .open
            && history.workspaceID == historyWorkspaceID
            && history.runID == historyRunID
            && history.selectionGeneration == historySelectionGeneration
            && workspaceSelection == self.workspaceSelection
            && workspaceSelectionGeneration == self.workspaceSelectionGeneration
    }
}

extension WorkspaceStore {
    func apply(_ routed: RoutedBridgeEvent) async {
        guard !closed else { return }
        guard routed.workspaceID.isEmpty || routed.workspaceID == id else { return }
        switch routed.event {
        case let .backendStatus(status):
            runtimeConnection = status.isReady
                ? .ready(appOwned: status.appOwnsBackend)
                : .offline(status.message ?? "The configured server is unavailable.")
            if status.isReady {
                if assistantCapabilities.available,
                   assistantCapabilities.isProtocolSupported
                {
                    assistantAvailability = .ready(model: assistantCapabilities.model)
                } else {
                    assistantAvailability = .connecting
                    if !assistantCapabilitiesRequested {
                        assistantCapabilitiesRequested = true
                        do {
                            try await sendCommand(
                                type: "assistant_get_capabilities",
                                payload: .object([:])
                            )
                        } catch {
                            assistantCapabilitiesRequested = false
                            assistantAvailability = .unavailable(
                                "Assistant capabilities are unavailable. Open Settings or Change Server."
                            )
                        }
                    }
                }
            } else {
                assistantCapabilities = AssistantCapabilities()
                assistantCapabilitiesRequested = false
                assistantAvailability = .offline(status.message ?? "The configured server is unavailable.")
            }
            if status.isReady {
                if inlineError?.contains("runtime") == true || inlineError?.contains("Offline") == true {
                    inlineError = nil
                }
                announce("Lattice is ready")
            }

        case let .runsLoaded(runs):
            await mergeRunSummaries(runs)

        case let .submission(status):
            await applySubmissionStatus(status)

        case let .assistant(assistantEvent):
            await applyAssistantEvent(assistantEvent)

        case let .runDetails(details):
            let allowVisibleEffects: Bool
            switch details.source {
            case .terminalEvent:
                invalidatePendingRead(.runDetails(details.runID))
                invalidatePendingRead(.editTargets(details.runID))
                // A terminal event can arrive after the user selected another
                // run. Retain its per-version data, but never let it replace
                // the current run's server-verified authority in the inspector.
                allowVisibleEffects = selectedVersion?.runID == details.runID
            case .requestedProjection:
                guard let context = claimLatestRead(
                    requestID: routed.requestID,
                    key: .runDetails(details.runID)
                ) else {
                    diagnostics.append(BridgeDiagnostic(
                        eventType: "stale_run_details",
                        message: "An older run-details reply was cached by the runtime but ignored by this project.",
                        rawPayload: nil
                    ))
                    return
                }
                allowVisibleEffects = readContextIsCurrent(context)
                    && selectedVersion?.runID == details.runID
            }
            await applyRunDetails(details, allowVisibleEffects: allowVisibleEffects)

        case let .transferReady(transfer):
            await applyTransfer(transfer, requestID: routed.requestID)

        case let .editTargets(runID, generation, targets):
            guard let context = claimLatestRead(
                requestID: routed.requestID,
                key: .editTargets(runID)
            ), readContextIsCurrent(context) else {
                diagnostics.append(BridgeDiagnostic(
                    eventType: "stale_edit_targets",
                    message: "An older editable-values reply arrived after the request context changed and was ignored.",
                    rawPayload: nil
                ))
                return
            }
            mergeEditTargets(targets, runID: runID, generation: generation)

        case let .stoppedWatching(runID, serverMayContinue):
            chat.cancellation = serverMayContinue ? .serverMayContinue : .confirmed
            cancellationRequested = false
            cancellationConfirmed = !serverMayContinue
            var alreadyTerminal = false
            if let runID, let index = versions.firstIndex(where: { $0.runID == runID }) {
                alreadyTerminal = versions[index].state.isTerminal
                if !alreadyTerminal {
                    versions[index].state = .watchingStopped
                    versions[index].monitoring = false
                }
            }
            let message: String
            if alreadyTerminal {
                message = "This version reached a terminal state before local monitoring stopped."
            } else {
                message = serverMayContinue
                    ? "Stopped watching locally. The server may continue this version."
                    : "Stopped watching locally."
            }
            notice = WorkspaceNotice(kind: .information, message: message, actionTitle: "Refresh")
            announce(message)

        case let .staleEditConflict(submissionID, runID, reloadEditTargets, message):
            inlineError = Self.scrub(message)
            notice = WorkspaceNotice(
                kind: .attention,
                message: "The parent version changed. Your edits are preserved; reload supported values before trying again.",
                actionTitle: "Reload Values"
            )
            if let submissionID,
               let index = versions.firstIndex(where: { $0.submissionID == submissionID })
            {
                let placeholderID = versions[index].id
                let parentVersionID = versions[index].parentVersionID
                versions[index].state = .failed
                versions[index].monitoring = false
                versions[index].retryAvailable = false
                versions[index].lastError = Self.scrub(message)
                versions[index].finishedAt = .now
                pendingSubmittedDrafts.removeValue(forKey: submissionID)
                if selection?.versionID == placeholderID,
                   let parentVersionID,
                   versions.contains(where: { $0.id == parentVersionID })
                {
                    setSelection(.version(parentVersionID), revealInspector: false)
                }
            }
            if reloadEditTargets, selectedVersion?.runID == runID {
                await loadEditTargets()
            }

        case let .operationFailed(operation, submissionID, runID, retryAvailable, message):
            if pendingHistoryRequests[routed.requestID] != nil,
               let context = takeHistoryRequest(routed.requestID)
            {
                let error = runtimeHistoryFailure(
                    code: runID == nil || runID == context.runID.rawValue
                        ? .requestUnavailable
                        : .malformedResponse,
                    message: message,
                    isRetryable: retryAvailable ?? true
                )
                HistoryReducer.reduce(&history, .requestFailed(context, error))
                await refreshHistoryRemoteConfigurationProjection(after: context)
                return
            }
            await applyOperationFailure(
                operation: operation,
                submissionID: submissionID,
                runID: runID,
                retryAvailable: retryAvailable,
                requestID: routed.requestID,
                message: message
            )

        case let .historyResult(runID, result):
            guard let context = takeHistoryRequest(routed.requestID) else { return }
            guard context.runID.rawValue == runID else {
                HistoryReducer.reduce(
                    &history,
                    .requestFailed(
                        context,
                        runtimeHistoryFailure(
                            code: .malformedResponse,
                            message: "The history response returned the wrong run.",
                            isRetryable: true
                        )
                    )
                )
                return
            }
            let shouldProjectRestoredRun: Bool = {
                guard history.lifecycle == .open,
                      history.workspaceID == context.workspaceID,
                      history.runID == context.runID,
                      history.latestRequests[context.target] == context.requestID,
                      case let .restore(_, branch) = context.target,
                      case let .mutation(.restoreAccepted(receipt)) = result
                else { return false }
                return receipt.branch == branch
            }()
            HistoryReducer.reduce(&history, .requestSucceeded(context, result))
            await refreshHistoryRemoteConfigurationProjection(after: context)
            if shouldProjectRestoredRun,
               case let .mutation(.restoreAccepted(receipt)) = result
            {
                await startRestoredRunProjection(receipt, context: context)
            }

        case let .historyFailed(runID, error):
            guard let context = takeHistoryRequest(routed.requestID) else { return }
            let effectiveError: HistoryErrorState
            if let runID, runID != context.runID.rawValue {
                effectiveError = runtimeHistoryFailure(
                    code: .malformedResponse,
                    message: "The history response returned the wrong run.",
                    isRetryable: true
                )
            } else {
                effectiveError = error
            }
            HistoryReducer.reduce(&history, .requestFailed(context, effectiveError))
            await refreshHistoryRemoteConfigurationProjection(after: context)

        case let .historyObservationFailed(runID, operationID, error):
            let operationLabel = operationID ?? "unknown"
            diagnostics.append(BridgeDiagnostic(
                eventType: "history_operation_observation_malformed",
                message: Self.scrub("The history operation update \(operationLabel) was malformed: \(error.message)"),
                rawPayload: nil
            ))
            guard !closed,
                  history.lifecycle == .open,
                  runID == nil || runID == history.runID?.rawValue
            else { return }
            await refreshHistoryAfterObservation()

        case let .historyOperationObserved(runID, operationID, terminal, operation):
            guard runID == history.runID?.rawValue,
                  operationID == operation.id.rawValue,
                  operation.identity.runID.rawValue == runID,
                  operation.state.isTerminal == terminal
            else { return }
            let terminalRefreshScope = terminal
                ? HistoryTerminalRemoteRefreshScope(
                    history: history,
                    remote: operation.remote
                )
                : nil
            HistoryReducer.reduce(
                &history,
                .operationObserved(
                    workspaceID: history.workspaceID,
                    runID: HistoryRunID(runID)!,
                    operation: operation
                )
            )
            if let terminalRefreshScope {
                await refreshHistoryAfterTerminalRemoteOperation(
                    terminalRefreshScope
                )
            }

        case let .diagnostic(diagnostic):
            diagnostics.append(diagnostic)
            if diagnostics.count > 50 {
                diagnostics.removeFirst(diagnostics.count - 50)
            }
        }
    }

    private func runtimeHistoryFailure(
        code: HistoryErrorCode,
        message: String,
        isRetryable: Bool
    ) -> HistoryErrorState {
        let bounded = String(Self.scrub(message).prefix(HistoryLimits.maximumPublicMessageBytes))
        return HistoryErrorState(
            code: code,
            message: bounded.isEmpty ? "The history request failed." : bounded,
            isRetryable: isRetryable
        )!
    }

    private func refreshHistoryAfterObservation() async {
        guard !closed, history.lifecycle == .open, history.runID != nil else { return }
        await refreshHistory()
    }

    private func startRestoredRunProjection(
        _ receipt: HistoryRestoreAcceptance,
        context: HistoryRequestContext
    ) async {
        guard !closed,
              history.lifecycle == .open,
              history.workspaceID == context.workspaceID,
              history.runID == context.runID,
              history.selectionGeneration == context.selectionGeneration,
              receipt.restoredRunID != context.runID
        else { return }
        guard let scope = HistoryRestoreProjectionScope(
            history: history,
            workspaceSelection: selection,
            workspaceSelectionGeneration: selectionGeneration
        ) else { return }
        await refresh()
        guard !closed,
              scope.matches(
                  history: history,
                  workspaceSelection: selection,
                  workspaceSelectionGeneration: selectionGeneration
              )
        else { return }
    }

    private func applyAssistantEvent(_ event: AssistantBridgeEvent) async {
        switch event {
        case let .capabilities(
            protocolVersion,
            backendHealthy,
            available,
            model,
            reasonCode,
            generatedCad,
            features
        ):
            assistantCapabilities = AssistantCapabilities(
                protocolVersion: protocolVersion,
                backendHealthy: backendHealthy,
                features: features,
                model: model ?? "",
                available: available,
                reasonCode: reasonCode,
                generatedCad: generatedCad
            )
            if !assistantCapabilities.canSearch {
                chat.searchPermission.allowed = false
                chat.searchPermission.queryDisclosure = nil
                if !Self.isAssistantRecoveryState(chat.searchPermission.state) {
                    chat.searchPermission.state = assistantCapabilities.isProtocolSupported && available
                        ? "unavailable"
                        : "off"
                }
            }
            if backendHealthy, available {
                if assistantCapabilities.isProtocolSupported {
                    assistantAvailability = .ready(model: assistantCapabilities.model)
                } else {
                    assistantAvailability = .unavailable(
                        "Assistant protocol v\(protocolVersion) is unsupported; this app requires v\(AssistantCapabilities.supportedProtocolVersion). Change Server or update Lattice."
                    )
                }
            } else if runtimeConnection.isReady {
                assistantAvailability = reasonCode.map { code in
                    AssistantAvailability.unavailable("Assistant unavailable (\(code)). Open Settings or Change Server.")
                } ?? .localOnly
            }
        case let .turnAdmitted(submissionID, conversationID, turnID, runID):
            guard pendingAssistantSubmissionIDs.contains(submissionID),
                  let pending = pendingSubmittedDrafts[submissionID]
            else { return }
            let beganAt = pendingAssistantTurnBeganAt ?? Date.now
            pendingAssistantTurnSubmissionID = nil
            pendingAssistantTurnBeganAt = nil
            pendingAssistantSubmissionIDs.remove(submissionID)
            activeAssistantSubmissionID = submissionID
            let admission = AssistantAdmissionBinding(
                submissionID: submissionID,
                brief: pending.brief,
                startingPoint: pending.startingPoint,
                attachmentIDs: pending.attachmentIDs,
                archivedAttachments: pending.archivedAttachments,
                placeholderVersionID: pending.placeholderVersionID,
                clearForgeOnAcceptance: pending.clearForgeOnAcceptance,
                parentRunID: pending.parentRunID,
                parentGeneration: pending.parentGeneration
            )
            var admittedChat = chat
            admittedChat.assistantAdmission = admission
            admittedChat.conversationID = conversationID.isEmpty
                ? admittedChat.conversationID
                : conversationID
            admittedChat.activeTurnID = turnID
            admittedChat.lastEventSequence = 0
            chat = admittedChat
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
            reduceChat(.appendUser(pending.brief))
            reduceChat(.setDraft(""))
            attachments.removeAll()
            let parent = versions.last(where: {
                pending.parentRunID != nil && $0.runID == pending.parentRunID
                    || pending.parentGeneration != nil && $0.generation == pending.parentGeneration
            })
            guard let runID else {
                return
            }
            let placeholder = VersionRecord(
                id: pending.placeholderVersionID,
                displayName: Self.versionTitle(from: pending.brief, ordinal: versions.count + 1),
                runID: runID,
                submissionID: submissionID,
                requestID: submissionID,
                parentVersionID: parent?.id,
                parentRunID: pending.parentRunID,
                state: .submitting,
                intent: pending.brief,
                monitoring: true
            )
            versions.append(placeholder)
            setSelection(.version(placeholder.id), revealInspector: false)
            resultReveal = ResultRevealState(submissionID: submissionID, versionID: placeholder.id, inspectorDismissed: false, contextChanged: false, revealed: false)
        case let .streamState(turnID, state, afterSequence, attempt, recoveryRequired, error):
            guard chat.activeTurnID == turnID else { return }
            if let afterSequence, afterSequence > chat.lastEventSequence { chat.lastEventSequence = afterSequence }
            if state == "exhausted" || recoveryRequired || Self.isAssistantRecoveryState(state) {
                captureAssistantRecoveryBaseline()
            }
            chat.searchPermission.state = state
            if state == "resume_rejected", pendingClarificationSubmissionID != nil {
                pendingClarificationSubmissionID = nil
                let detail = error.map(Self.scrub)
                inlineError = detail.map {
                    "The clarification could not be resumed. Your answer is preserved. \($0)"
                } ?? "The clarification could not be resumed. Your answer is preserved."
                notice = WorkspaceNotice(
                    kind: .error,
                    message: inlineError ?? "The clarification could not be resumed. Your answer is preserved.",
                    actionTitle: nil
                )
                return
            }
            if state == "exhausted" {
                let cursor = afterSequence.flatMap { $0 > 0 ? $0 : nil }
                    ?? (chat.lastEventSequence > 0 ? chat.lastEventSequence : nil)
                let recoveryPosition = cursor.map { "stalled at event \($0)" }
                    ?? "no events received"
                let recoveryInstruction = cursor == nil
                    ? "Reconnect to restart the stream from the beginning."
                    : "Reconnect to replay from the last received event."
                let recoveryDetail = error
                    .map(Self.scrub)
                    .map { " Details: \($0)" }
                    ?? ""
                let recoveryNotice = WorkspaceNotice(
                    kind: .attention,
                    message: "Assistant stream recovery stopped after \(attempt) attempts: \(recoveryPosition). \(recoveryInstruction)\(recoveryDetail)",
                    actionTitle: "Reconnect"
                )
                notice = recoveryNotice
                assistantRecoveryNoticeID = recoveryNotice.id
                return
            }
            if recoveryRequired {
                let recoveryNotice = WorkspaceNotice(kind: .attention, message: error.map(Self.scrub) ?? "Assistant stream recovery is in progress (attempt \(attempt)).", actionTitle: nil)
                notice = recoveryNotice
                assistantRecoveryNoticeID = recoveryNotice.id
            }
        case let .cancelUncertain(turnID, error):
            guard chat.activeTurnID == turnID else { return }
            chat.cancellation = .serverMayContinue
            cancellationRequested = false
            cancellationConfirmed = false
            notice = WorkspaceNotice(kind: .attention, message: error.map(Self.scrub) ?? "Cancellation is uncertain; the server may still be running.", actionTitle: "Refresh")
        case let .turnStarted(turnID, sequence):
            guard acceptAssistantFrame(turnID: turnID, sequence: sequence) else { return }
            chat.cancellation = .idle
            chat.searchPermission.queryDisclosure = nil
            reduceChat(.beginAssistant)
            acceptAssistantPlaceholder()
        case let .textDelta(turnID, sequence, text):
            guard acceptAssistantFrame(turnID: turnID, sequence: sequence) else { return }
            reduceChat(.appendAssistant(text, sequence: sequence))
        case let .status(turnID, sequence, text):
            guard acceptAssistantFrame(turnID: turnID, sequence: sequence) else { return }
            reduceChat(.status(text))
        case let .validation(turnID, sequence, text, verificationReport):
            guard acceptAssistantFrame(turnID: turnID, sequence: sequence) else { return }
            reduceChat(.status(text))
            guard let verificationReport,
                  let submissionID = activeAssistantSubmissionID,
                  let admission = chat.assistantAdmission,
                  admission.submissionID == submissionID
            else { return }
            let candidates = versions.indices.filter {
                versions[$0].id == admission.placeholderVersionID
                    && versions[$0].submissionID == submissionID
                    && versions[$0].state.isActive
            }
            guard candidates.count == 1, let index = candidates.first else { return }
            versions[index].verification = verificationReport.versionRecord
        case let .turnStatus(
            turnID,
            sequence,
            phase,
            completedSteps,
            totalSteps,
            costUSD,
            modelUsage
        ):
            guard acceptAssistantFrame(turnID: turnID, sequence: sequence) else { return }
            applyAssistantTurnStatus(
                phase: phase,
                completedSteps: completedSteps,
                totalSteps: totalSteps,
                costUSD: costUSD,
                modelUsage: modelUsage
            )
        case let .search(turnID, sequence, state, query):
            guard acceptAssistantFrame(turnID: turnID, sequence: sequence) else { return }
            chat.searchPermission.state = state
            if let query { chat.searchPermission.queryDisclosure = query }
        case let .clarification(turnID, sequence, clarificationID, prompt, options):
            guard acceptAssistantFrame(turnID: turnID, sequence: sequence) else { return }
            reduceChat(.clarification(ClarificationRequest(
                id: clarificationID.isEmpty ? UUID().uuidString : clarificationID,
                prompt: prompt,
                options: options
            )))
        case let .clarificationSubmitted(turnID, sequence, clarificationID, answer):
            guard let clarification = chat.pendingClarification,
                  clarification.id == clarificationID
            else { return }
            let effectiveAnswer = answer.isEmpty ? clarification.answer : answer
            guard let effectiveAnswer,
                  !effectiveAnswer.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                  acceptAssistantFrame(turnID: turnID, sequence: sequence)
            else { return }
            pendingClarificationSubmissionID = nil
            reduceChat(.resolveClarification(effectiveAnswer, clarificationID: clarificationID))
            reduceChat(.appendUser(effectiveAnswer))
            if chat.draft.trimmingCharacters(in: .whitespacesAndNewlines) == effectiveAnswer
                || chat.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            {
                reduceChat(.setDraft(""))
            }
        case let .citation(
            turnID,
            sequence,
            title,
            domain,
            date,
            claim,
            url,
            verificationState,
            hasConflict
        ):
            guard acceptAssistantFrame(turnID: turnID, sequence: sequence),
                  let index = chat.messages.lastIndex(where: { $0.role == .assistant })
            else { return }
            let citation = ChatCitation(
                title: title,
                domain: domain,
                date: date,
                url: url,
                claim: claim,
                verificationState: verificationState,
                hasConflict: hasConflict
            )
            if !chat.messages[index].citations.contains(where: {
                $0.url == citation.url && $0.title == citation.title
            }) {
                chat.messages[index].citations.append(citation)
            }
        case let .artifact(
            turnID,
            sequence,
            artifactID,
            name,
            kind,
            status,
            truth,
            byteCount,
            sha256,
            generation,
            transferID
        ):
            guard acceptAssistantFrame(turnID: turnID, sequence: sequence) else { return }
            await applyAssistantArtifact(
                turnID: turnID,
                artifactID: artifactID,
                name: name,
                kind: kind,
                status: status,
                truth: truth,
                byteCount: byteCount,
                sha256: sha256,
                generation: generation,
                transferID: transferID
            )
        case let .finished(turnID, sequence, finalText):
            guard acceptAssistantFrame(turnID: turnID, sequence: sequence) else { return }
            if let finalText, !finalText.isEmpty {
                reduceChat(.appendAssistant(finalText, sequence: sequence))
            }
            reduceChat(.finishAssistant)
            finishAssistantPlaceholder(with: nil, canceled: false)
            finalizeTurnTelemetry(phase: .done, outcome: "Turn completed")
            chat.activeTurnID = nil
            cancellationRequested = false
        case let .canceled(turnID, sequence, serverMayContinue):
            guard acceptAssistantFrame(turnID: turnID, sequence: sequence) else { return }
            reduceChat(.finishAssistant)
            chat.cancellation = serverMayContinue ? .serverMayContinue : .confirmed
            cancellationRequested = false
            cancellationConfirmed = !serverMayContinue
            finishAssistantPlaceholder(with: nil, canceled: true)
            turnTelemetry = nil
            chat.activeTurnID = nil
        case let .failed(turnID, sequence, message, submissionID):
            if sequence == nil {
                // assistant_unavailable is pre-admission. It must be tied to
                // the exact idempotency key or it is stale/unrelated.
                guard let submissionID,
                      chat.activeTurnID == nil,
                      pendingAssistantTurnSubmissionID == submissionID,
                      pendingAssistantSubmissionIDs.contains(submissionID)
                else { return }
                let submitted = pendingSubmittedDrafts[submissionID]
                pendingAssistantTurnSubmissionID = nil
                pendingAssistantTurnBeganAt = nil
                pendingAssistantSubmissionIDs.remove(submissionID)
                pendingSubmittedDrafts.removeValue(forKey: submissionID)
                turnTelemetry = nil
                if let submitted,
                   chat.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                {
                    chat.draft = submitted.brief
                    draftBrief = submitted.brief
                    if attachments.isEmpty {
                        attachments = submitted.archivedAttachments
                    }
                }
                inlineError = message
                return
            } else if let sequence {
                guard acceptAssistantFrame(turnID: turnID, sequence: sequence) else { return }
            }
            if chat.messages.last(where: { $0.role == .assistant && $0.isStreaming }) != nil {
                reduceChat(.appendAssistant(message, sequence: sequence ?? chat.lastEventSequence &+ 1))
                reduceChat(.finishAssistant)
            } else {
                reduceChat(.status(message))
            }
            finishAssistantPlaceholder(with: message, canceled: false)
            finalizeTurnTelemetry(phase: .failed, outcome: Self.scrub(message))
            chat.activeTurnID = nil
            cancellationRequested = false
            inlineError = message
        case let .attachmentState(attachmentID, displayName, state, progress, message):
            guard let index = attachments.firstIndex(where: {
                $0.sha256 == attachmentID || $0.displayName == displayName
            }) else { return }
            attachments[index].transferState = state
            attachments[index].transferProgress = min(max(progress, 0), 1)
            attachments[index].transferError = message
        }
    }

    private func applyAssistantArtifact(
        turnID: String,
        artifactID: String,
        name: String,
        kind: String,
        status: String,
        truth: String,
        byteCount: UInt64?,
        sha256: String?,
        generation: String?,
        transferID: UInt64?
    ) async {
        let maximumBytes: UInt64 = 64 * 1024 * 1024
        guard transferID != nil, sha256 != nil, byteCount != nil else {
            // Older bridge events carried metadata only. Preserve that
            // compatibility for the transcript, but do not turn it into a
            // cached project artifact or a geometry-ready claim.
            reduceChat(.attachArtifact(ChatArtifactLink(
                id: artifactID,
                name: name,
                kind: kind,
                status: "unavailable",
                byteCount: byteCount,
                resultTruth: "unverified"
            )))
            return
        }
        guard let transferID,
              let sha256,
              sha256.utf8.count == 64,
              sha256.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }),
              let byteCount,
              byteCount > 0,
              byteCount <= maximumBytes,
              ["step", "stl"].contains(kind)
        else { return }
        var versionID = versions.last(where: {
            $0.runID == nil && $0.state.isActive
                && (activeAssistantSubmissionID == nil || $0.submissionID == activeAssistantSubmissionID)
        })?.id
        var expectedSelection = selection
        var expectedSelectionGeneration = selectionGeneration
        do {
            let data = try await runtime.takeTransfer(id: transferID)
            guard !closed,
                  !Task.isCancelled,
                  chat.activeTurnID == turnID,
                  selection == expectedSelection,
                  selectionGeneration == expectedSelectionGeneration
            else { return }
            guard UInt64(data.count) == byteCount,
                  AttachmentPolicy.sha256(data) == sha256
            else {
                diagnostics.append(BridgeDiagnostic(
                    eventType: "assistant_artifact_integrity",
                    message: "An assistant artifact failed its native integrity check and was discarded.",
                    rawPayload: nil
                ))
                return
            }
            if versionID == nil {
                guard let submissionID = activeAssistantSubmissionID,
                      let submitted = pendingSubmittedDrafts[submissionID]
                else { return }
                let parent = versions.last(where: {
                    submitted.parentRunID != nil && $0.runID == submitted.parentRunID
                        || submitted.parentGeneration != nil && $0.generation == submitted.parentGeneration
                })
                let created = VersionRecord(
                    id: submitted.placeholderVersionID,
                    displayName: Self.versionTitle(from: submitted.brief, ordinal: versions.count + 1),
                    submissionID: submissionID,
                    requestID: submissionID,
                    parentVersionID: parent?.id,
                    parentRunID: submitted.parentRunID,
                    state: .submitting,
                    intent: submitted.brief,
                    monitoring: true
                )
                versions.append(created)
                versionID = created.id
                setSelection(.version(created.id), revealInspector: false)
                expectedSelection = selection
                expectedSelectionGeneration = selectionGeneration
            }
            guard let versionID,
                  let currentVersionIndex = versions.firstIndex(where: {
                      $0.id == versionID && $0.runID == nil && $0.state.isActive
                  })
            else { return }
            acceptAssistantPlaceholder()
            let cacheKey = "\(versionID):\(name)"
            _ = try await ArtifactCache.shared.store(data, key: cacheKey, suggestedName: name)
            guard !closed,
                  !Task.isCancelled,
                  chat.activeTurnID == turnID,
                  selection == expectedSelection,
                  selectionGeneration == expectedSelectionGeneration,
                  selection?.versionID == versionID,
                  versions.indices.contains(currentVersionIndex),
                  versions[currentVersionIndex].id == versionID,
                  versions[currentVersionIndex].state.isActive
            else { return }
            let artifact = ArtifactRecord(
                id: artifactID,
                name: name,
                kind: kind,
                generation: generation,
                availability: .cached,
                byteCount: byteCount,
                sha256: sha256,
                savedBookmarkData: nil,
                lastError: nil
            )
            versions[currentVersionIndex].generation = generation
                ?? versions[currentVersionIndex].generation
            versions[currentVersionIndex].artifacts.removeAll { $0.id == artifactID }
            versions[currentVersionIndex].artifacts.append(artifact)
            reduceChat(.attachArtifact(ChatArtifactLink(
                id: artifactID,
                name: name,
                kind: kind,
                status: status,
                byteCount: byteCount,
                resultTruth: truth
            )))

            guard artifact.isSTL else { return }
            let loaded = try await loadArtifactBatchIfAvailable(
                version: versions[currentVersionIndex],
                artifacts: versions[currentVersionIndex].artifacts.filter(\.isSTL),
                expectedSelection: expectedSelection,
                generation: expectedSelectionGeneration
            )
            guard loaded,
                  !closed,
                  chat.activeTurnID == turnID,
                  selection == expectedSelection,
                  selectionGeneration == expectedSelectionGeneration,
                  viewport.hasGeometry,
                  viewport.modelIdentity == versionID,
                  let loadedVersionIndex = versions.firstIndex(where: {
                      $0.id == versionID && $0.runID == nil && $0.state.isActive
                  })
            else { return }
            versions[loadedVersionIndex].lastError = nil
        } catch {
            guard !closed, chat.activeTurnID == turnID else { return }
            diagnostics.append(BridgeDiagnostic(
                eventType: "assistant_artifact_transfer",
                message: Self.scrub(error.localizedDescription),
                rawPayload: nil
            ))
        }
    }

    private func acceptAssistantFrame(turnID: String, sequence: UInt64) -> Bool {
        guard chat.activeTurnID == turnID, sequence > chat.lastEventSequence else { return false }
        chat.lastEventSequence = sequence
        finishAssistantRecoveryAfterFrame()
        return true
    }

    private func applyAssistantTurnStatus(
        phase rawPhase: String,
        completedSteps: UInt64,
        totalSteps: UInt64,
        costUSD: Double?,
        modelUsage: JSONValue?
    ) {
        let existing = turnTelemetry
        guard let phase = Self.assistantTurnPhase(rawPhase) ?? existing?.phase else { return }
        let usage = Self.assistantUsageTotals(modelUsage)
        let reportedCost = costUSD.flatMap { value in
            value.isFinite && value >= 0 ? value : nil
        } ?? usage.reportedCostUSD
        let reportedCompletedSteps = Int(exactly: completedSteps)
        let monotonicCompletedSteps = [existing?.completedSteps, reportedCompletedSteps]
            .compactMap { $0 }
            .max()
        turnTelemetry = TurnTelemetry(
            phase: phase,
            inputTokens: usage.inputTokens ?? existing?.inputTokens,
            outputTokens: usage.outputTokens ?? existing?.outputTokens,
            additionalCostUSD: existing?.additionalCostUSD,
            completedSteps: monotonicCompletedSteps,
            totalSteps: Int(exactly: totalSteps) ?? existing?.totalSteps,
            beganAt: existing?.beganAt ?? .now,
            recordedElapsedSeconds: existing?.recordedElapsedSeconds,
            outcome: phase == .done || phase == .failed ? existing?.outcome : nil,
            reportedCostUSD: reportedCost ?? existing?.reportedCostUSD
        )
    }

    private func finalizeTurnTelemetry(phase: TurnPhase, outcome: String) {
        var telemetry = turnTelemetry ?? TurnTelemetry(
            phase: phase,
            inputTokens: nil,
            outputTokens: nil,
            additionalCostUSD: nil,
            completedSteps: nil,
            totalSteps: nil,
            beganAt: nil,
            recordedElapsedSeconds: nil,
            outcome: nil
        )
        telemetry.recordedElapsedSeconds = telemetry.elapsed(at: .now)
        telemetry.beganAt = nil
        telemetry.phase = phase
        telemetry.outcome = outcome
        turnTelemetry = telemetry
    }

    nonisolated private static func assistantTurnPhase(_ rawPhase: String) -> TurnPhase? {
        let normalized = rawPhase
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
            .replacingOccurrences(of: "-", with: "_")
        if let exact = TurnPhase(rawValue: normalized) { return exact }
        switch normalized {
        case "accepted", "queued", "preparing":
            return .planning
        case "generating", "generation", "executing", "tool_running":
            return .building
        case "validating", "validation", "checking":
            return .verifying
        case "complete", "completed", "finished", "success", "succeeded":
            return .done
        case "error", "failure":
            return .failed
        default:
            return nil
        }
    }

    nonisolated private static func assistantUsageTotals(
        _ modelUsage: JSONValue?
    ) -> (inputTokens: UInt64?, outputTokens: UInt64?, reportedCostUSD: Double?) {
        let entries: [JSONValue]
        if let values = modelUsage?.arrayValue {
            entries = values
        } else if modelUsage?.objectValue != nil, let modelUsage {
            entries = [modelUsage]
        } else {
            return (nil, nil, nil)
        }
        return (
            assistantTokenTotal(entries, key: "input_tokens"),
            assistantTokenTotal(entries, key: "output_tokens"),
            assistantReportedUsageCost(entries)
        )
    }

    nonisolated private static func assistantReportedUsageCost(
        _ entries: [JSONValue]
    ) -> Double? {
        guard !entries.isEmpty else { return nil }
        var total = 0.0
        for entry in entries {
            guard let value = entry["usd"]?.doubleValue,
                  value.isFinite,
                  value >= 0
            else { return nil }
            total += value
            guard total.isFinite else { return nil }
        }
        return total
    }

    nonisolated private static func assistantTokenTotal(
        _ entries: [JSONValue],
        key: String
    ) -> UInt64? {
        var total: UInt64 = 0
        var receivedValue = false
        for entry in entries {
            guard let value = entry[key]?.integerValue else { continue }
            let sum = total.addingReportingOverflow(value)
            guard !sum.overflow else { return nil }
            total = sum.partialValue
            receivedValue = true
        }
        return receivedValue ? total : nil
    }

    private func clearAssistantAdmission(for submissionID: String?) {
        guard let submissionID,
              chat.assistantAdmission?.submissionID == submissionID
        else { return }
        chat.assistantAdmission = nil
    }

    private func acceptAssistantPlaceholder() {
        guard let index = versions.lastIndex(where: {
            $0.state.isActive
                && $0.submissionID != nil
                && (activeAssistantSubmissionID == nil || $0.submissionID == activeAssistantSubmissionID)
        }) else { return }
        versions[index].state = .accepted
        versions[index].acceptedAt = versions[index].acceptedAt ?? .now
        if let submissionID = versions[index].submissionID {
            pendingAssistantSubmissionIDs.remove(submissionID)
        }
        archiveAcceptedRequest(for: versions[index])
        clearSubmittedDraftIfUnchanged(for: versions[index])
    }

    private func finishAssistantPlaceholder(with error: String?, canceled: Bool) {
        let activeSubmissionID = activeAssistantSubmissionID
        guard let index = versions.lastIndex(where: {
            $0.state.isActive
                && $0.submissionID != nil
                && (activeSubmissionID == nil || $0.submissionID == activeSubmissionID)
        }) else {
            if let activeSubmissionID {
                let retrySnapshot = pendingSubmittedDrafts[activeSubmissionID].map {
                    ($0.brief, $0.archivedAttachments)
                }
                pendingSubmittedDrafts.removeValue(forKey: activeSubmissionID)
                pendingAssistantSubmissionIDs.remove(activeSubmissionID)
                if error != nil,
                   chat.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                   let retrySnapshot
                {
                    chat.draft = retrySnapshot.0
                    draftBrief = retrySnapshot.0
                    if attachments.isEmpty {
                        attachments = retrySnapshot.1.map { attachment in
                            var restored = attachment
                            restored.transferState = .pending
                            restored.transferProgress = 0
                            restored.transferError = nil
                            return restored
                        }
                    }
                }
                self.activeAssistantSubmissionID = nil
                clearAssistantAdmission(for: activeSubmissionID)
            }
            return
        }
        let submissionID = versions[index].submissionID
        let retrySnapshot = submissionID.flatMap { id in
            pendingSubmittedDrafts[id].map { ($0.brief, $0.archivedAttachments) }
                ?? acceptedRequests.last(where: { $0.submissionID == id }).map {
                    ($0.brief, $0.archivedAttachments ?? [])
                }
        }
        versions[index].monitoring = false
        versions[index].finishedAt = .now
        if let error {
            versions[index].state = .failed
            versions[index].lastError = error
        } else if canceled {
            versions[index].state = .watchingStopped
        } else if viewport.hasGeometry,
                  viewport.modelIdentity == versions[index].id,
                  versions[index].artifacts.contains(where: {
                      $0.isSTL && ($0.availability == .cached || $0.availability == .saved)
                  })
        {
            versions[index].state = .finished
            versions[index].lastError = nil
        } else {
            versions[index].state = .missingGeometry
            versions[index].lastError = "The assistant finished without a native geometry artifact."
        }
        if let submissionID = versions[index].submissionID {
            pendingSubmittedDrafts.removeValue(forKey: submissionID)
            pendingAssistantSubmissionIDs.remove(submissionID)
        }
        activeAssistantSubmissionID = nil
        clearAssistantAdmission(for: submissionID ?? activeSubmissionID)
        if error != nil,
           chat.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
           let retrySnapshot
        {
            chat.draft = retrySnapshot.0
            draftBrief = retrySnapshot.0
            if attachments.isEmpty {
                attachments = retrySnapshot.1.map { attachment in
                    var restored = attachment
                    restored.transferState = .pending
                    restored.transferProgress = 0
                    restored.transferError = nil
                    return restored
                }
            }
        }
    }

    private func mergeRunSummaries(_ summaries: [RunSummaryEvent]) async {
        for summary in summaries {
            if let index = versions.firstIndex(where: { $0.runID == summary.id }) {
                if !versions[index].state.isTerminal {
                    let priorState = versions[index].state
                    let refreshedState = Self.versionState(for: summary.status)
                    versions[index].state = refreshedState
                    versions[index].generation = summary.generation ?? versions[index].generation
                    if !priorState.isTerminal, refreshedState.isTerminal {
                        try? await sendTrackedRead(
                            key: .runDetails(summary.id),
                            type: "load_run_details",
                            payload: .object(["run_id": .string(summary.id)])
                        )
                    }
                }
                continue
            }
            let state = Self.versionState(for: summary.status)
            let version = VersionRecord(
                displayName: summary.name.isEmpty ? "Remote version" : summary.name,
                runID: summary.id,
                parentRunID: summary.parentID,
                generation: summary.generation,
                state: state,
                intent: "The accepted brief is not available from this server projection.",
                monitoring: state.isActive
            )
            versions.append(version)
            if state.isActive {
                do {
                    try await sendCommand(
                        type: "watch_run",
                        payload: .object(["run_id": .string(summary.id)])
                    )
                } catch {
                    updateVersion(id: version.id) { item in
                        item.lastError = Self.scrub(error.localizedDescription)
                    }
                }
            }
        }
    }

    private func applySubmissionStatus(_ status: SubmissionStatusEvent) async {
        guard let index = versionIndex(submissionID: status.submissionID, runID: status.runID) else {
            diagnostics.append(BridgeDiagnostic(
                eventType: "unmatched_submission",
                message: "A submission event did not match an open project version.",
                rawPayload: nil
            ))
            return
        }
        let oldState = versions[index].state
        let projectedState = Self.terminalAwareState(for: status)
        if oldState.isTerminal, !projectedState.isTerminal {
            diagnostics.append(BridgeDiagnostic(
                eventType: "stale_submission_status",
                message: "A nonterminal status arrived after terminal truth and was ignored.",
                rawPayload: nil
            ))
            return
        }
        if let runID = status.runID {
            versions[index].runID = runID
        }
        if let generation = status.generation {
            versions[index].generation = generation
        }
        if let history = status.history {
            versions[index].history = Self.historyRecord(from: history)
        }
        if let parentID = status.parentID {
            versions[index].parentRunID = parentID
        }
        versions[index].passed = status.passed
        versions[index].partial = status.partial
        versions[index].refusal = status.refusal
        versions[index].assumptions = status.assumptions
        if let tier = status.tier {
            versions[index].tier = tier
        }
        versions[index].lastError = Self.presentableStatusMessage(for: status)
        versions[index].state = projectedState
        versions[index].monitoring = versions[index].state.isActive

        if ["accepted", "submitted", "running", "generating"].contains(status.status.lowercased()) {
            if versions[index].acceptedAt == nil {
                versions[index].acceptedAt = .now
            }
            archiveAcceptedRequest(for: versions[index])
            clearSubmittedDraftIfUnchanged(for: versions[index])
        }

        let version = versions[index]
        if version.state.isTerminal {
            versions[index].finishedAt = versions[index].finishedAt ?? .now
            versions[index].monitoring = false
            if let runID = version.runID {
                do {
                    try await sendTrackedRead(
                        key: .runDetails(runID),
                        type: "load_run_details",
                        payload: .object(["run_id": .string(runID)])
                    )
                } catch {
                    versions[index].projectionIssues.append(ProjectionIssueRecord(
                        resource: "details",
                        message: Self.scrub(error.localizedDescription)
                    ))
                    revealCompletion(for: version.id)
                }
            } else {
                revealCompletion(for: version.id)
            }
        } else if oldState != versions[index].state {
            announce(StatusPresentation.version(versions[index]).title)
        }
    }

    private func applyRunDetails(
        _ details: RunDetailsEvent,
        allowVisibleEffects: Bool
    ) async {
        guard !details.runID.isEmpty else {
            diagnostics.append(BridgeDiagnostic(
                eventType: "unmatched_run_details",
                message: "Run details arrived without a valid run identity.",
                rawPayload: nil
            ))
            return
        }
        guard let index = versionIndex(
            submissionID: details.status.submissionID,
            runID: details.runID
        ) else {
            diagnostics.append(BridgeDiagnostic(
                eventType: "unmatched_run_details",
                message: "Run details arrived for a version that is not in this project.",
                rawPayload: nil
            ))
            return
        }
        if versions[index].runID == nil {
            versions[index].runID = details.runID
        }
        // A delayed details response may still be retained for this run, but
        // it must not replace the visible server-verified authority projection
        // after the user selected a different version.
        if allowVisibleEffects {
            switch details.source {
            case .requestedProjection:
                // A claimed latest read is the current server view, including
                // an unavailable authority resource that must fail closed.
                universalProject = details.universalProject
            case .terminalEvent:
                // The terminal fetch races later explicit reads of the same
                // run. Keep a newer server result unless terminal provenance
                // demonstrates that it really supersedes it.
                if Self.terminalAuthorityCanReplace(
                    current: universalProject?.releaseAuthority,
                    incoming: details.universalProject?.releaseAuthority
                ) && Self.terminalCompetencyCanReplace(
                    current: universalProject?.competencyAuthority,
                    incoming: details.universalProject?.competencyAuthority
                ) {
                    universalProject = details.universalProject
                }
            }
        }

        let existingArtifacts = Dictionary(
            uniqueKeysWithValues: versions[index].artifacts.map { ($0.name, $0) }
        )
        let priorSTLIdentity = versions[index].artifacts.filter(\.isSTL).map {
            "\($0.id)|\($0.name)|\($0.generation ?? "")|\($0.byteCount ?? 0)"
        }.sorted()
        let objects = details.parts.map { part in
            DesignObjectRecord(
                id: part.id,
                name: part.name,
                kind: part.kind,
                disposition: part.disposition,
                quantity: part.quantity,
                material: part.material,
                vendor: part.vendor,
                manufacturerPartNumber: part.manufacturerPartNumber,
                specification: part.specification,
                CADFiles: part.CADFiles,
                metadata: part.metadata,
                boundsSummary: nil,
                isVisible: true
            )
        }
        let evidence = details.evidence.map { item in
            EvidenceRecord(
                id: item.id,
                requirement: item.requirement,
                severity: item.severity,
                status: item.status,
                measured: item.measured,
                expected: item.expected,
                tolerance: item.tolerance,
                source: item.source,
                message: item.message,
                suggestedFix: item.suggestedFix
            )
        }
        let artifacts = details.artifacts.map { item -> ArtifactRecord in
            let prior = existingArtifacts[item.name]
            return ArtifactRecord(
                id: item.id,
                name: item.name,
                kind: item.kind,
                generation: item.generation,
                availability: prior?.availability ?? Self.resourceAvailability(item.state),
                byteCount: item.byteCount,
                savedBookmarkData: prior?.savedBookmarkData,
                lastError: prior?.lastError
            )
        }

        let failedResources = Set(details.projectionErrors.map(\.resource))
        if !failedResources.contains("run"), details.status.status != "unknown" {
            versions[index].passed = details.status.passed
            versions[index].partial = details.status.partial
            versions[index].refusal = details.status.refusal
            versions[index].assumptions = details.status.assumptions
            if let tier = details.status.tier {
                versions[index].tier = tier
            }
            versions[index].generation = details.status.generation ?? versions[index].generation
            versions[index].lastError = Self.presentableStatusMessage(for: details.status)
            if let history = details.status.history {
                versions[index].history = Self.historyRecord(from: history)
            }
        }
        if !failedResources.contains("parts") {
            versions[index].objects = objects
        }
        if !failedResources.contains("checks") {
            versions[index].evidence = evidence
        }
        if !failedResources.contains("artifacts") {
            versions[index].artifacts = artifacts
        }
        if !failedResources.contains("report") {
            versions[index].report = details.report
        }
        if let retryAvailable = details.retryAvailable {
            if retryAvailable {
                for otherIndex in versions.indices where otherIndex != index {
                    versions[otherIndex].retryAvailable = false
                }
            }
            versions[index].retryAvailable = retryAvailable
        }
        versions[index].projectionIssues = details.projectionErrors.map {
            ProjectionIssueRecord(resource: $0.resource, message: $0.errorMessage)
        }
        let projectedState = Self.terminalAwareState(for: details.status)
        guard projectedState.isTerminal else {
            if projectedState != .unknown {
                versions[index].state = projectedState
                versions[index].monitoring = projectedState.isActive
            }
            return
        }

        if details.status.submissionID != nil {
            versions[index].acceptedAt = versions[index].acceptedAt ?? .now
            archiveAcceptedRequest(for: versions[index])
            clearSubmittedDraftIfUnchanged(for: versions[index])
        }

        versions[index].state = Self.completedState(
            status: details.status,
            evidence: versions[index].evidence,
            artifacts: versions[index].artifacts,
            missingSTL: details.missingSTL,
            artifactProjectionFailed: failedResources.contains("artifacts")
        )
        versions[index].finishedAt = versions[index].finishedAt ?? .now
        versions[index].monitoring = false

        let versionID = versions[index].id
        if allowVisibleEffects {
            revealCompletion(for: versionID)
        }

        guard allowVisibleEffects,
              selection?.versionID == versionID,
              !resultReveal.contextChanged,
              versions[index].artifacts.contains(where: \.isSTL)
        else { return }
        let currentSTLIdentity = versions[index].artifacts.filter(\.isSTL).map {
            "\($0.id)|\($0.name)|\($0.generation ?? "")|\($0.byteCount ?? 0)"
        }.sorted()
        await loadOrRequestSTLArtifacts(
            for: versions[index],
            expectedSelection: selection,
            generation: selectionGeneration,
            forceReload: priorSTLIdentity != currentSTLIdentity
        )
    }

    /// Terminal event payloads are produced by an earlier parallel fetch than
    /// an explicit run-details refresh. They may replace the visible authority
    /// only when their server provenance is at least as new, and a status
    /// transition needs strictly newer provenance.
    private static func terminalAuthorityCanReplace(
        current: VerifiedReleaseAuthorityProjection?,
        incoming: VerifiedReleaseAuthorityProjection?
    ) -> Bool {
        guard let current else { return true }
        guard let incoming else { return false }
        switch (current.status, incoming.status) {
        case (.reviewing, _):
            return true
        case (_, .reviewing):
            return false
        case (.authorized, _), (.withdrawn, _):
            guard let currentGeneration = authorityEffectiveGeneration(current),
                  let incomingGeneration = authorityEffectiveGeneration(incoming)
            else { return false }
            if currentGeneration != incomingGeneration {
                return incomingGeneration > currentGeneration
            }
            guard current.status == incoming.status,
                  let currentDate = authorityEffectiveDate(current),
                  let incomingDate = authorityEffectiveDate(incoming)
            else { return false }
            return incomingDate >= currentDate
        }
    }

    private static func authorityEffectiveGeneration(
        _ authority: VerifiedReleaseAuthorityProjection
    ) -> UInt64? {
        switch authority.status {
        case .reviewing:
            return nil
        case .authorized:
            return generationSequence(
                authority.authorizationOrigin?.generation
            )
        case .withdrawn:
            return generationSequence(
                authority.withdrawalOrigin?.generation
            )
        }
    }

    private static func authorityEffectiveDate(
        _ authority: VerifiedReleaseAuthorityProjection
    ) -> Date? {
        let timestamp: String?
        switch authority.status {
        case .reviewing:
            timestamp = nil
        case .authorized:
            timestamp = authority.authorizationOrigin?.createdAt
        case .withdrawn:
            timestamp = authority.withdrawalOrigin?.createdAt
        }
        guard let timestamp else { return nil }
        let wholeSeconds = ISO8601DateFormatter()
        wholeSeconds.formatOptions = [.withInternetDateTime]
        if let date = wholeSeconds.date(from: timestamp) {
            return date
        }
        let fractionalSeconds = ISO8601DateFormatter()
        fractionalSeconds.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return fractionalSeconds.date(from: timestamp)
    }

    private static func terminalCompetencyCanReplace(
        current: VerifiedCompetencyAuthorityProjection?,
        incoming: VerifiedCompetencyAuthorityProjection?
    ) -> Bool {
        guard let current else { return true }
        guard let incoming else { return false }
        let incomingBySubject = Dictionary(uniqueKeysWithValues: incoming.subjects.map { ($0.subjectID, $0) })
        for currentSubject in current.subjects {
            guard let incomingSubject = incomingBySubject[currentSubject.subjectID] else { return false }
            guard let currentGeneration = generationSequence(currentSubject.authorityGeneration),
                  let incomingGeneration = generationSequence(incomingSubject.authorityGeneration)
            else { return false }
            if incomingGeneration < currentGeneration { return false }
        }
        return true
    }

    private static func generationSequence(_ generation: String?) -> UInt64? {
        guard let generation, generation.hasPrefix("ver-"), let value = UInt64(generation.dropFirst(4)) else { return nil }
        return value
    }

    private func applyTransfer(_ transfer: TransferReadyEvent, requestID: String) async {
        guard let intent = pendingTransferIntents.removeValue(forKey: requestID) else {
            if transfer.transferID != 0 {
                await runtime.discardTransfer(id: transfer.transferID)
            }
            diagnostics.append(BridgeDiagnostic(
                eventType: "unclaimed_transfer",
                message: "An unclaimed transfer was discarded.",
                rawPayload: nil
            ))
            return
        }
        clearRequestedArtifactKey(for: intent)
        guard transfer.transferID != 0 else {
            restoreArtifactRequestState(for: intent)
            if intentSelectionIsCurrent(intent) {
                inlineError = "The runtime returned an invalid transfer identifier."
            }
            return
        }
        guard transferMatches(transfer, intent: intent) else {
            await runtime.discardTransfer(id: transfer.transferID)
            restoreArtifactRequestState(for: intent)
            if intentSelectionIsCurrent(intent) {
                inlineError = "The completed download did not match the requested version or export and was discarded."
            }
            return
        }

        switch intent {
        case let .save(_, _, capturedSelection, capturedGeneration, _, _)
            where selection != capturedSelection || selectionGeneration != capturedGeneration:
            await runtime.discardTransfer(id: transfer.transferID)
            restoreArtifactRequestState(for: intent)
            notice = WorkspaceNotice(
                kind: .information,
                message: "The download was discarded because the selection changed before it completed.",
                actionTitle: nil
            )
            return
        case let .package(_, capturedSelection, capturedGeneration, _)
            where selection != capturedSelection || selectionGeneration != capturedGeneration:
            await runtime.discardTransfer(id: transfer.transferID)
            notice = WorkspaceNotice(
                kind: .information,
                message: "The download was discarded because the selection changed before it completed.",
                actionTitle: nil
            )
            return
        default:
            break
        }

        do {
            let data = try await runtime.takeTransfer(id: transfer.transferID)
            guard !closed, !Task.isCancelled else {
                restoreArtifactRequestState(for: intent)
                return
            }
            guard transferSelectionIsCurrent(intent) else {
                restoreArtifactRequestState(for: intent)
                notice = WorkspaceNotice(
                    kind: .information,
                    message: "The download was discarded because the selection changed before it completed.",
                    actionTitle: nil
                )
                return
            }
            if transfer.byteCount != 0, UInt64(data.count) != transfer.byteCount {
                throw RuntimeServiceError.transferFailed(
                    "Expected \(transfer.byteCount) bytes but received \(data.count)."
                )
            }
            switch intent {
            case let .view(
                versionID,
                artifactID,
                batchArtifactIDs,
                capturedSelection,
                capturedGeneration,
                _
            ):
                guard let versionIndex = versions.firstIndex(where: { $0.id == versionID }),
                      let artifactIndex = versions[versionIndex].artifacts.firstIndex(where: { $0.id == artifactID })
                else { return }
                let artifact = versions[versionIndex].artifacts[artifactIndex]
                let runKey = "\(versions[versionIndex].runID ?? versionID):\(artifact.name)"
                _ = try await ArtifactCache.shared.store(data, key: runKey, suggestedName: artifact.name)
                guard !closed, !Task.isCancelled else {
                    restoreArtifactRequestState(for: intent)
                    return
                }
                versions[versionIndex].artifacts[artifactIndex].availability = .cached
                versions[versionIndex].artifacts[artifactIndex].lastError = nil

                if selection == capturedSelection,
                   selectionGeneration == capturedGeneration,
                   selection?.versionID == versionID
                {
                    do {
                        let batchArtifacts = versions[versionIndex].artifacts.filter {
                            batchArtifactIDs.contains($0.id)
                        }
                        _ = try await loadArtifactBatchIfAvailable(
                            version: versions[versionIndex],
                            artifacts: batchArtifacts,
                            expectedSelection: capturedSelection,
                            generation: capturedGeneration
                        )
                    } catch {
                        if let sourceFailure = error as? ViewportMeshSourceFailure,
                           let failedIndex = versions[versionIndex].artifacts.firstIndex(where: {
                               $0.id == sourceFailure.stableID
                           })
                        {
                            versions[versionIndex].artifacts[failedIndex].availability = .failed
                            versions[versionIndex].artifacts[failedIndex].lastError = Self.scrub(
                                sourceFailure.localizedDescription
                            )
                        }
                        inlineError = "The downloaded STL is not viewable. The prior model remains visible."
                    }
                } else {
                    notice = WorkspaceNotice(
                        kind: .information,
                        message: "\(artifact.name) finished downloading and was cached without changing the current model.",
                        actionTitle: nil
                    )
                }

            case let .save(
                versionID,
                artifactID,
                _,
                _,
                priorAvailability,
                destination
            ):
                try await AtomicFileWriter.write(data, to: destination)
                lastSavedURL = destination
                do {
                    try recordSavedArtifact(
                        versionID: versionID,
                        artifactID: artifactID,
                        url: destination
                    )
                    notice = WorkspaceNotice(
                        kind: .information,
                        message: "Saved \(destination.lastPathComponent).",
                        actionTitle: "Reveal"
                    )
                    announce("Saved \(destination.lastPathComponent)")
                } catch {
                    let message = "Saved \(destination.lastPathComponent), but Lattice could not retain its project reference. Reveal opens the committed file."
                    updateArtifact(versionID: versionID, artifactID: artifactID) { artifact in
                        artifact.availability = priorAvailability
                        artifact.lastError = message
                    }
                    inlineError = message
                    notice = WorkspaceNotice(
                        kind: .attention,
                        message: message,
                        actionTitle: "Reveal"
                    )
                    announce("Saved \(destination.lastPathComponent) with a reference warning")
                }

            case let .package(_, _, _, destination):
                try await AtomicFileWriter.write(data, to: destination)
                lastSavedURL = destination
                notice = WorkspaceNotice(
                    kind: .information,
                    message: "Saved \(destination.lastPathComponent).",
                    actionTitle: "Reveal"
                )
                announce("Saved \(destination.lastPathComponent)")
            }
        } catch {
            guard !closed, !Task.isCancelled else {
                restoreArtifactRequestState(for: intent)
                return
            }
            let message = Self.scrub(error.localizedDescription)
            if case let .view(
                versionID,
                artifactID,
                _,
                capturedSelection,
                capturedGeneration,
                _
            ) = intent {
                if selection == capturedSelection, selectionGeneration == capturedGeneration {
                    updateArtifact(versionID: versionID, artifactID: artifactID) { item in
                        item.availability = .failed
                        item.lastError = message
                    }
                    inlineError = message
                } else {
                    restoreArtifactRequestState(for: intent)
                }
            } else if transferSelectionIsCurrent(intent) {
                restoreArtifactRequestState(for: intent, errorMessage: message)
                inlineError = message
            } else {
                restoreArtifactRequestState(for: intent)
            }
        }
    }

    private func mergeEditTargets(
        _ targets: [EditTargetEvent],
        runID: String,
        generation: String
    ) {
        guard selectedVersion?.runID == runID else {
            diagnostics.append(BridgeDiagnostic(
                eventType: "stale_edit_targets",
                message: "Editable values arrived after the selection changed and were ignored.",
                rawPayload: nil
            ))
            return
        }
        let prior = pendingEdits.reduce(into: [String: PendingScalarValue]()) { values, edit in
            guard edit.target.runID == runID else { return }
            values["\(edit.target.entity):\(edit.target.field)"] = edit.value
        }
        if let index = versions.firstIndex(where: { $0.runID == runID }) {
            versions[index].generation = generation
        }
        editTargetsRunID = runID
        editTargetsGeneration = generation
        editTargets = targets
        pendingEdits = targets.compactMap { target in
            guard let value = prior["\(target.entity):\(target.field)"] else { return nil }
            return PendingEdit(target: target, value: value)
        }
    }

    private func applyOperationFailure(
        operation: String,
        submissionID: String?,
        runID: String?,
        retryAvailable: Bool?,
        requestID: String,
        message: String
    ) async {
        let safeMessage = Self.scrub(message)
        if pendingClarificationSubmissionID == requestID {
            pendingClarificationSubmissionID = nil
            inlineError = "The clarification could not be resumed. Your answer is preserved."
            return
        }
        if consumeObsoleteRead(requestID) {
            diagnostics.append(BridgeDiagnostic(
                eventType: "stale_read_error",
                message: "An older read error arrived after a newer request and was ignored.",
                rawPayload: nil
            ))
            return
        }
        if consumeHandledCorrelatedError(requestID) {
            diagnostics.append(BridgeDiagnostic(
                eventType: "duplicate_command_error",
                message: "A correlated command error arrived after its synchronous failure was already handled.",
                rawPayload: nil
            ))
            return
        }
        if let pending = pendingReadRequests[requestID] {
            guard let context = claimLatestRead(requestID: requestID, key: pending.key) else {
                diagnostics.append(BridgeDiagnostic(
                    eventType: "stale_read_error",
                    message: "An older read error arrived after a newer request and was ignored.",
                    rawPayload: nil
                ))
                return
            }
            switch context.key {
            case let .runDetails(requestedRunID):
                if let index = versions.firstIndex(where: { $0.runID == requestedRunID }) {
                    versions[index].projectionIssues.removeAll { $0.resource == "details" }
                    versions[index].projectionIssues.append(ProjectionIssueRecord(
                        resource: "details",
                        message: safeMessage
                    ))
                    if readContextIsCurrent(context), selectedVersion?.runID == requestedRunID {
                        inlineError = safeMessage
                        if versions[index].state.isTerminal {
                            revealCompletion(for: versions[index].id)
                        }
                    }
                }
            case let .editTargets(requestedRunID):
                if readContextIsCurrent(context), selectedVersion?.runID == requestedRunID {
                    inlineError = safeMessage
                }
            }
            return
        }
        if operation == "load run details" || operation == "load editable values" {
            diagnostics.append(BridgeDiagnostic(
                eventType: "stale_read_error",
                message: "An older read error arrived after a newer request and was ignored.",
                rawPayload: nil
            ))
            return
        }
        if let intent = pendingTransferIntents.removeValue(forKey: requestID) {
            clearRequestedArtifactKey(for: intent)
            if case let .view(versionID, artifactID, _, _, _, _) = intent {
                updateArtifact(versionID: versionID, artifactID: artifactID) { artifact in
                    artifact.availability = .failed
                    artifact.lastError = safeMessage
                }
            } else {
                restoreArtifactRequestState(for: intent, errorMessage: safeMessage)
            }
            if intentSelectionIsCurrent(intent) {
                inlineError = safeMessage
            }
            return
        }

        if retryAvailable != true,
           operation == "watch run" || (operation == "submission" && runID != nil)
        {
            let index = submissionID.flatMap { value in
                versions.firstIndex(where: { $0.submissionID == value })
            } ?? runID.flatMap { value in
                versions.firstIndex(where: { $0.runID == value })
            }
            if let index, !versions[index].state.isTerminal {
                versions[index].lastError = safeMessage
                if let retryAvailable {
                    versions[index].retryAvailable = retryAvailable
                }
                versions[index].state = .watchingStopped
                versions[index].monitoring = false
                notice = WorkspaceNotice(
                    kind: .attention,
                    message: "Monitoring stopped after an error. The server may continue this version.",
                    actionTitle: "Refresh"
                )
                if selection?.versionID == versions[index].id {
                    inlineError = safeMessage
                }
            }
            return
        }

        if let submissionID,
           let index = versions.firstIndex(where: { $0.submissionID == submissionID })
        {
            versions[index].state = .failed
            versions[index].lastError = safeMessage
            versions[index].monitoring = false
            versions[index].finishedAt = .now
            if retryAvailable == true {
                for otherIndex in versions.indices where otherIndex != index {
                    versions[otherIndex].retryAvailable = false
                }
            }
            versions[index].retryAvailable = retryAvailable
            if retryAvailable == true {
                archiveAcceptedRequest(for: versions[index])
            }
            pendingSubmittedDrafts.removeValue(forKey: submissionID)
            revealCompletion(for: versions[index].id)
            return
        }

        if let runID,
           let index = versions.firstIndex(where: { $0.runID == runID })
        {
            versions[index].lastError = safeMessage
            if let retryAvailable {
                versions[index].retryAvailable = retryAvailable
            }
        }

        if operation.contains("artifact") || operation.contains("report") || operation.contains("check") {
            if let index = selectedVersion.flatMap({ selected in versions.firstIndex { $0.id == selected.id } }) {
                versions[index].projectionIssues.append(ProjectionIssueRecord(
                    resource: operation,
                    message: safeMessage
                ))
            }
        }
        inlineError = safeMessage
    }

    private func archiveAcceptedRequest(for version: VersionRecord) {
        guard let submissionID = version.submissionID,
              !acceptedRequests.contains(where: { $0.submissionID == submissionID }),
              let submitted = pendingSubmittedDrafts[submissionID]
        else { return }
        acceptedRequests.append(AcceptedRequestSnapshot(
            submissionID: submissionID,
            requestID: version.requestID ?? "",
            brief: submitted.brief,
            startingPoint: submitted.startingPoint,
            attachmentIDs: submitted.attachmentIDs,
            archivedAttachments: submitted.archivedAttachments,
            parentRunID: submitted.parentRunID,
            parentGeneration: submitted.parentGeneration,
            acceptedRunID: version.runID
        ))
    }

    private func clearSubmittedDraftIfUnchanged(for version: VersionRecord) {
        guard let submissionID = version.submissionID,
              let submitted = pendingSubmittedDrafts.removeValue(forKey: submissionID)
        else { return }
        let currentAttachmentIDs = attachments.map(\.id)
        if submitted.clearForgeOnAcceptance,
           draftBrief == submitted.brief,
           currentAttachmentIDs == submitted.attachmentIDs
        {
            isClearingAcceptedDraft = true
            draftBrief = ""
            attachments = []
            isClearingAcceptedDraft = false
        }
    }

    private func revealCompletion(for versionID: String) {
        let version = versions.first { $0.id == versionID }
        let title = version.map { StatusPresentation.version($0).title } ?? "Version finished"
        if resultReveal.versionID == versionID,
           selection?.versionID == versionID,
           !resultReveal.inspectorDismissed,
           !resultReveal.contextChanged,
           !resultReveal.revealed
        {
            setInspectorPresented(true, manually: false)
            resultReveal.revealed = true
            announce(title)
        } else {
            notice = WorkspaceNotice(
                kind: .information,
                message: "\(version?.displayName ?? "Version") finished. \(title).",
                actionTitle: "Inspect Evidence"
            )
            announce("Version finished")
        }
    }

    private func versionIndex(submissionID: String?, runID: String?) -> Int? {
        if let submissionID,
           let index = versions.firstIndex(where: { $0.submissionID == submissionID })
        {
            if let runID {
                if let boundRunID = versions[index].runID, boundRunID != runID {
                    return nil
                }
                if versions.indices.contains(where: {
                    $0 != index && versions[$0].runID == runID
                }) {
                    return nil
                }
            }
            return index
        }
        if let runID {
            return versions.firstIndex(where: { $0.runID == runID })
        }
        return nil
    }

    nonisolated private static func versionState(for raw: String) -> VersionState {
        switch raw.lowercased() {
        case "connecting": .connecting
        case "submitting": .submitting
        case "submitted", "accepted": .accepted
        case "running", "generating": .generating
        case "recovering": .recovering
        case "finished": .finished
        case "error", "failed": .failed
        case "partial": .partial
        case "refused": .refused
        case "watching_stopped", "polling_cancelled": .watchingStopped
        default: .unknown
        }
    }

    nonisolated private static func terminalAwareState(for status: SubmissionStatusEvent) -> VersionState {
        if status.refusal != nil { return .refused }
        if status.partial { return .partial }
        let state = versionState(for: status.status)
        if state == .finished, status.passed == false { return .needsAttention }
        return state
    }

    nonisolated private static func presentableStatusMessage(
        for status: SubmissionStatusEvent
    ) -> String? {
        switch terminalAwareState(for: status) {
        case .failed, .recovering, .needsAttention, .watchingStopped:
            status.message
        default:
            nil
        }
    }

    nonisolated private static func completedState(
        status: SubmissionStatusEvent,
        evidence: [EvidenceRecord],
        artifacts: [ArtifactRecord],
        missingSTL: Bool?,
        artifactProjectionFailed: Bool
    ) -> VersionState {
        if status.refusal != nil { return .refused }
        if status.partial { return .partial }
        if terminalAwareState(for: status) == .failed { return .failed }
        if !artifactProjectionFailed,
           missingSTL == true || (missingSTL == nil && !artifacts.contains(where: \.isSTL))
        {
            return .missingGeometry
        }
        let failedCheck = evidence.contains { item in
            ["failed", "fail", "error"].contains(item.status.lowercased())
        }
        if status.passed == false || failedCheck { return .needsAttention }
        return .finished
    }

    nonisolated private static func resourceAvailability(_ raw: String) -> ResourceAvailability {
        ResourceAvailability(rawValue: raw) ?? .remote
    }

    private func clearRequestedArtifactKey(for intent: PendingTransferIntent) {
        let identity: (versionID: String, artifactID: String, purpose: String)?
        switch intent {
        case let .view(versionID, artifactID, _, _, _, _):
            identity = (versionID, artifactID, TransferReadyEvent.Purpose.view.rawValue)
        case let .save(versionID, artifactID, _, _, _, _):
            identity = (versionID, artifactID, TransferReadyEvent.Purpose.save.rawValue)
        case .package:
            identity = nil
        }
        guard let identity,
              let version = versions.first(where: { $0.id == identity.versionID }),
              let artifact = version.artifacts.first(where: { $0.id == identity.artifactID })
        else { return }
        requestedArtifactKeys.remove("\(version.runID ?? version.id):\(artifact.name):\(identity.purpose)")
    }

    private func transferMatches(_ transfer: TransferReadyEvent, intent: PendingTransferIntent) -> Bool {
        switch intent {
        case let .view(versionID, artifactID, _, _, _, _):
            guard transfer.purpose == .view else { return false }
            return matchesTransferIdentity(transfer, versionID: versionID, artifactID: artifactID)
        case let .save(versionID, artifactID, _, _, _, _):
            guard transfer.purpose == .save else { return false }
            return matchesTransferIdentity(transfer, versionID: versionID, artifactID: artifactID)
        case let .package(versionID, _, _, _):
            guard transfer.purpose == .package,
                  let version = versions.first(where: { $0.id == versionID })
            else { return false }
            return transfer.runID == nil || transfer.runID == version.runID
        }
    }

    private func transferSelectionIsCurrent(_ intent: PendingTransferIntent) -> Bool {
        switch intent {
        case .view:
            true
        case let .save(_, _, capturedSelection, capturedGeneration, _, _),
             let .package(_, capturedSelection, capturedGeneration, _):
            selection == capturedSelection && selectionGeneration == capturedGeneration
        }
    }

    private static func historyRecord(
        from projection: HistoryProjectionEvent
    ) -> DesignHistoryRecord {
        DesignHistoryRecord(
            status: projection.status,
            branch: projection.branch,
            commitOID: projection.commitOID,
            objectFormat: projection.objectFormat,
            errorCode: projection.errorCode
        ) ?? .invalidProjection
    }

    func intentSelectionIsCurrent(_ intent: PendingTransferIntent) -> Bool {
        switch intent {
        case let .view(_, _, _, capturedSelection, capturedGeneration, _),
             let .save(_, _, capturedSelection, capturedGeneration, _, _),
             let .package(_, capturedSelection, capturedGeneration, _):
            selection == capturedSelection && selectionGeneration == capturedGeneration
        }
    }

    func restoreArtifactRequestState(
        for intent: PendingTransferIntent,
        errorMessage: String? = nil
    ) {
        let identity: (versionID: String, artifactID: String, availability: ResourceAvailability)?
        switch intent {
        case let .view(versionID, artifactID, _, _, _, priorAvailability):
            identity = (versionID, artifactID, priorAvailability)
        case let .save(versionID, artifactID, _, _, priorAvailability, _):
            identity = (versionID, artifactID, priorAvailability)
        case .package:
            identity = nil
        }
        guard let identity else { return }
        updateArtifact(versionID: identity.versionID, artifactID: identity.artifactID) { artifact in
            artifact.availability = identity.availability
            artifact.lastError = errorMessage
        }
    }

    private func matchesTransferIdentity(
        _ transfer: TransferReadyEvent,
        versionID: String,
        artifactID: String
    ) -> Bool {
        guard let version = versions.first(where: { $0.id == versionID }),
              let artifact = version.artifacts.first(where: { $0.id == artifactID })
        else { return false }
        let runMatches = transfer.runID == nil || transfer.runID == version.runID
        return runMatches && transfer.filename == artifact.name
    }
}

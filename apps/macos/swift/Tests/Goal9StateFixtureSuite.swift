import Foundation

/// Deterministic, state-only proof for the fourteen Goal 9 UX categories. It
/// deliberately does not contact the runtime or depend on provider keys.
enum Goal9StateFixtureSuite {
    @MainActor
    static func run() async {
        precondition(DesignMapSearch.matches(
            "Compressor wheel STL model",
            queries: ["wheel compressor"]
        ))
        precondition(DesignMapSearch.matches(
            "Compressor wheel STL model",
            queries: ["comp whe"]
        ))
        precondition(!DesignMapSearch.matches(
            "Compressor wheel STL model",
            queries: ["wheel turbine"]
        ))

        let universalSource = Data(
            """
            {
              "contract_id":"lattice.universal-mechanical-engineering-project",
              "contract_version":"1.0.0",
              "spec":{"original_user_request":"Design an unfamiliar mechanism"},
              "graph":{"nodes":[{"node_type":"project"}]},
              "future_solver_state":{"kind":"extension","value":42}
            }
            """.utf8
        )
        let universal = try! JSONDecoder().decode(
            UniversalProjectDocument.self,
            from: universalSource
        )
        precondition(universal.originalRequest == "Design an unfamiliar mechanism")
        precondition(universal.hierarchy.count == 1)
        let universalRoundTrip = try! JSONDecoder().decode(
            UniversalProjectDocument.self,
            from: JSONEncoder().encode(universal)
        )
        precondition(
            universalRoundTrip.root["future_solver_state"]?["value"]?.integerValue == 42
        )
        precondition(universal.engineeringProgram == nil)

        let engineeringDocument = try! JSONDecoder().decode(
            UniversalProjectDocument.self,
            from: engineeringProgramFixture()
        )
        let program = engineeringDocument.engineeringProgram!
        precondition(program.programID == "program-fixture")
        precondition(program.lifecycle.count == 15)
        precondition(program.checkpointCounts.completed == 1)
        precondition(program.checkpointCounts.notApplicable == 1)
        precondition(program.checkpointCounts.completedPartial == 0)
        precondition(program.checkpointCounts.blocked == 1)
        precondition(program.checkpointCounts.refused == 0)
        precondition(program.checkpointCounts.executed == 0)
        precondition(program.checkpointCounts.reused == 0)
        precondition(program.checkpointCounts.pending == 12)
        precondition(program.checkpointCounts.unknown == 0)
        precondition(program.workPackageTotal == 1)
        precondition(program.graphs.requirementCount == 1)
        precondition(program.graphs.analysisClaimCount == 1)
        precondition(program.graphs.interfaceCount == 2)
        precondition(program.graphs.passedClaimCount == 1)
        precondition(program.graphs.truthStateCounts["solver"] == 1)
        precondition(program.competency.requirementTotal == 1)
        precondition(program.competency.requirements[0].requiredLevel == 3)
        precondition(
            program.competency.requirements[0].programDeclaredAssessedLevel == 2
        )
        precondition(program.competency.gapTotal == 1)
        precondition(program.capabilities.recordTotal == 1)
        precondition(program.capabilities.availableCount == 1)
        precondition(program.capabilities.acquisitionRequestCount == 1)
        precondition(program.capabilities.records[0].limitationTotal == 10)
        precondition(program.capabilities.records[0].limitations.count == 8)
        precondition(program.notebookActions[0].sequence == 2)
        precondition(
            program.releaseBoundaries[0].programDeclaredStatus == "draft"
        )
        precondition(program.invalidationTotal == 1)

        let authorizedAuthority = try! VerifiedReleaseAuthorityProjection(
            releaseAuthorityFixture(status: "authorized")
        )
        precondition(authorizedAuthority.status == .authorized)
        precondition(authorizedAuthority.authorizationOrigin?.generation == "ver-0002")
        let withdrawnAuthority = try! VerifiedReleaseAuthorityProjection(
            releaseAuthorityFixture(status: "withdrawn")
        )
        precondition(withdrawnAuthority.status == .withdrawn)
        precondition(withdrawnAuthority.authorization == nil)
        precondition(withdrawnAuthority.withdrawalOrigin?.generation == "ver-0003")
        var forgedAuthority = try! JSONSerialization.jsonObject(
            with: try! JSONEncoder().encode(releaseAuthorityFixture(status: "authorized"))
        ) as! [String: Any]
        var forgedReceipt = forgedAuthority["authorization"] as! [String: Any]
        forgedReceipt["verified_state_hash"] = String(repeating: "f", count: 64)
        forgedAuthority["authorization"] = forgedReceipt
        let forgedData = try! JSONSerialization.data(withJSONObject: forgedAuthority)
        precondition(
            (try? JSONDecoder().decode(JSONValue.self, from: forgedData))
                .flatMap { try? VerifiedReleaseAuthorityProjection($0) } == nil
        )
        var malformedTimestampAuthority = try! JSONSerialization.jsonObject(
            with: try! JSONEncoder().encode(releaseAuthorityFixture(status: "authorized"))
        ) as! [String: Any]
        var malformedOrigin = malformedTimestampAuthority["authorization_origin"] as! [String: Any]
        malformedOrigin["created_at"] = "not-a-time"
        malformedTimestampAuthority["authorization_origin"] = malformedOrigin
        let malformedTimestampData = try! JSONSerialization.data(withJSONObject: malformedTimestampAuthority)
        precondition(
            (try? JSONDecoder().decode(JSONValue.self, from: malformedTimestampData))
                .flatMap { try? VerifiedReleaseAuthorityProjection($0) } == nil
        )
        let v3Project = try! UniversalProjectDocument(root: engineeringDocument.root)
        precondition(v3Project.releaseAuthority == nil)
        let v4Project = try! UniversalProjectDocument(
            root: engineeringDocument.root,
            releaseAuthority: authorizedAuthority
        )
        precondition(v4Project.releaseAuthority?.status == .authorized)
        let staleAuthorityStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                versions: [
                    VersionRecord(
                        id: "old-version", displayName: "Old run", runID: "old-run",
                        submissionID: "old-submission", state: .finished, intent: "Old run"
                    ),
                    VersionRecord(
                        id: "current-version", displayName: "Current run", runID: "current-run",
                        submissionID: "current-submission", state: .finished, intent: "Current run"
                    ),
                ]
            )),
            documentURL: nil
        )
        staleAuthorityStore.setSelection(.version("current-version"), revealInspector: false)
        staleAuthorityStore.universalProject = v4Project
        await staleAuthorityStore.apply(RoutedBridgeEvent(
            workspaceID: staleAuthorityStore.id,
            requestID: "stale-terminal",
            event: .runDetails(RunDetailsEvent(
                runID: "old-run",
                status: SubmissionStatusEvent(
                    submissionID: "old-submission", runID: "old-run", status: "finished",
                    passed: true, partial: false, refusal: nil, assumptions: [], parentID: nil,
                    generation: nil, history: nil, message: nil
                ),
                parts: [], evidence: [], artifacts: [], report: nil, projectionErrors: [],
                missingSTL: nil, retryAvailable: nil,
                universalProject: try! UniversalProjectDocument(
                    root: engineeringDocument.root,
                    releaseAuthority: withdrawnAuthority
                ),
                source: .terminalEvent
            ))
        ))
        precondition(staleAuthorityStore.universalProject?.releaseAuthority?.status == .authorized)
        await staleAuthorityStore.close()

        // StateStore origins are stamped to whole seconds, so immutable
        // generation order must admit a descendant withdrawal even when its
        // timestamp equals the authorization timestamp.
        let equalTimeAuthorityStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                versions: [VersionRecord(
                    id: "equal-time-version", displayName: "Equal-time run",
                    runID: "equal-time-run", submissionID: "equal-time-submission",
                    state: .finished, intent: "Equal-time run"
                )]
            )),
            documentURL: nil
        )
        equalTimeAuthorityStore.setSelection(
            .version("equal-time-version"),
            revealInspector: false
        )
        equalTimeAuthorityStore.universalProject = v4Project
        await equalTimeAuthorityStore.apply(RoutedBridgeEvent(
            workspaceID: equalTimeAuthorityStore.id,
            requestID: "equal-time-newer-withdrawal",
            event: .runDetails(RunDetailsEvent(
                runID: "equal-time-run",
                status: SubmissionStatusEvent(
                    submissionID: "equal-time-submission", runID: "equal-time-run",
                    status: "finished", passed: true, partial: false, refusal: nil,
                    assumptions: [], parentID: nil, generation: nil, history: nil,
                    message: nil
                ),
                parts: [], evidence: [], artifacts: [], report: nil,
                projectionErrors: [], missingSTL: nil, retryAvailable: nil,
                universalProject: try! UniversalProjectDocument(
                    root: engineeringDocument.root,
                    releaseAuthority: withdrawnAuthority
                ),
                source: .terminalEvent
            ))
        ))
        precondition(
            equalTimeAuthorityStore.universalProject?.releaseAuthority?.status
                == .withdrawn
        )
        await equalTimeAuthorityStore.close()

        // A fresh requested v4 read may report a withdrawal before the
        // coordinator's older terminal authorization arrives. The latter must
        // not regress the selected run, while a genuinely newer generation
        // remains admissible.
        let sameRunAuthorityStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                versions: [VersionRecord(
                    id: "same-run-version", displayName: "Same run", runID: "same-run",
                    submissionID: "same-run-submission", state: .finished, intent: "Same run"
                )]
            )),
            documentURL: nil
        )
        sameRunAuthorityStore.setSelection(.version("same-run-version"), revealInspector: false)
        sameRunAuthorityStore.universalProject = v4Project
        let requestedWithdrawalID = "requested-withdrawal"
        let requestedWithdrawalContext = ReadRequestContext(
            key: .runDetails("same-run"),
            selection: sameRunAuthorityStore.selection,
            selectionGeneration: sameRunAuthorityStore.selectionGeneration
        )
        sameRunAuthorityStore.pendingReadRequests[requestedWithdrawalID] = requestedWithdrawalContext
        sameRunAuthorityStore.latestReadRequestIDs[.runDetails("same-run")] = requestedWithdrawalID
        let sameRunStatus = SubmissionStatusEvent(
            submissionID: "same-run-submission", runID: "same-run", status: "finished",
            passed: true, partial: false, refusal: nil, assumptions: [], parentID: nil,
            generation: nil, history: nil, message: nil
        )
        await sameRunAuthorityStore.apply(RoutedBridgeEvent(
            workspaceID: sameRunAuthorityStore.id,
            requestID: requestedWithdrawalID,
            event: .runDetails(RunDetailsEvent(
                runID: "same-run", status: sameRunStatus, parts: [], evidence: [], artifacts: [],
                report: nil, projectionErrors: [], missingSTL: nil, retryAvailable: nil,
                universalProject: try! UniversalProjectDocument(
                    root: engineeringDocument.root,
                    releaseAuthority: withdrawnAuthority
                ),
                source: .requestedProjection
            ))
        ))
        precondition(sameRunAuthorityStore.universalProject?.releaseAuthority?.status == .withdrawn)
        await sameRunAuthorityStore.apply(RoutedBridgeEvent(
            workspaceID: sameRunAuthorityStore.id,
            requestID: "delayed-authorized-terminal",
            event: .runDetails(RunDetailsEvent(
                runID: "same-run", status: sameRunStatus, parts: [], evidence: [], artifacts: [],
                report: nil, projectionErrors: [], missingSTL: nil, retryAvailable: nil,
                universalProject: v4Project,
                source: .terminalEvent
            ))
        ))
        precondition(sameRunAuthorityStore.universalProject?.releaseAuthority?.status == .withdrawn)
        var newerAuthorization = try! JSONSerialization.jsonObject(
            with: try! JSONEncoder().encode(releaseAuthorityFixture(status: "authorized"))
        ) as! [String: Any]
        var newerAuthorizationOrigin = newerAuthorization["authorization_origin"] as! [String: Any]
        newerAuthorizationOrigin["generation"] = "ver-0004"
        newerAuthorizationOrigin["parent_generation"] = "ver-0003"
        newerAuthorizationOrigin["created_at"] = "2026-07-26T14:00:00Z"
        newerAuthorization["authorization_origin"] = newerAuthorizationOrigin
        var newerAuthorizationProjection = newerAuthorization["projection"] as! [String: Any]
        newerAuthorizationProjection["authorization_generation"] = "ver-0004"
        newerAuthorization["projection"] = newerAuthorizationProjection
        let newerAuthorizationData = try! JSONSerialization.data(withJSONObject: newerAuthorization)
        let newerAuthority = try! VerifiedReleaseAuthorityProjection(
            JSONDecoder().decode(JSONValue.self, from: newerAuthorizationData)
        )
        await sameRunAuthorityStore.apply(RoutedBridgeEvent(
            workspaceID: sameRunAuthorityStore.id,
            requestID: "newer-authorized-terminal",
            event: .runDetails(RunDetailsEvent(
                runID: "same-run", status: sameRunStatus, parts: [], evidence: [], artifacts: [],
                report: nil, projectionErrors: [], missingSTL: nil, retryAvailable: nil,
                universalProject: try! UniversalProjectDocument(
                    root: engineeringDocument.root,
                    releaseAuthority: newerAuthority
                ),
                source: .terminalEvent
            ))
        ))
        precondition(sameRunAuthorityStore.universalProject?.releaseAuthority?.status == .authorized)
        await sameRunAuthorityStore.close()
        let engineeringRoundTrip = try! JSONDecoder().decode(
            UniversalProjectDocument.self,
            from: JSONEncoder().encode(engineeringDocument)
        )
        precondition(
            engineeringRoundTrip.root["engineering_program"]?["future_program_extension"]?[
                "solver_queue_depth"
            ]?.integerValue == 3
        )

        var malformedProgram = try! JSONSerialization.jsonObject(
            with: engineeringProgramFixture()
        ) as! [String: Any]
        var malformedRoot = malformedProgram["engineering_program"] as! [String: Any]
        var malformedCompetency = malformedRoot["competency_graph"] as! [String: Any]
        var malformedRequirements = malformedCompetency["requirements"] as! [[String: Any]]
        malformedRequirements[0]["gap"] = "1"
        malformedCompetency["requirements"] = malformedRequirements
        malformedRoot["competency_graph"] = malformedCompetency
        malformedProgram["engineering_program"] = malformedRoot
        let malformedData = try! JSONSerialization.data(withJSONObject: malformedProgram)
        precondition(
            (try? JSONDecoder().decode(
                UniversalProjectDocument.self,
                from: malformedData
            )) == nil
        )

        let categories = [
            "mode-choice", "chat-empty", "attachments", "cited-research",
            "clarification", "progress-cancel", "success", "warning",
            "advanced", "sizes", "appearance", "accessibility", "offline", "stale-switch"
        ]
        precondition(categories.count == 14)
        let chooser = Goal9Fixture.manifest(named: "mode-choice")
        precondition(chooser.modeChoice == .incomplete && chooser.mode == .autopilot)
        precondition(Goal9Fixture.manifest(named: "chat-empty").chat.messages.isEmpty)
        let attachmentFixture = Goal9Fixture.manifest(named: "attachments")
        precondition(attachmentFixture.attachments.count == 1 && attachmentFixture.attachments[0].sha256?.count == 64)
        precondition(Goal9Fixture.manifest(named: "cited-research").chat.messages.contains { !$0.citations.isEmpty })
        precondition(Goal9Fixture.manifest(named: "researching").chat.searchPermission.state == "searching")
        let clarificationFixture = Goal9Fixture.manifest(named: "clarification")
        precondition(clarificationFixture.chat.pendingClarification != nil)
        precondition(clarificationFixture.chat.pendingClarification?.answer == nil)
        precondition(clarificationFixture.chat.activeTurnID == "fixture-turn")
        precondition(clarificationFixture.chat.draft.isEmpty)
        precondition(Goal9Fixture.manifest(named: "progress-cancel").chat.activities.isEmpty == false)
        let successFixture = Goal9Fixture.manifest(named: "success")
        precondition(successFixture.chat.resultTruth == "partial")
        precondition(successFixture.versions.first?.verification != nil)
        precondition(
            successFixture.versions.first?.verification.map(Goal9Fixture.verdictSummary(for:))
                == "2 verified · 1 wrong · 1 unverified · 1 not attempted"
        )
        precondition(Goal9Fixture.manifest(named: "warning").chat.resultTruth == "partial")
        precondition(Goal9Fixture.manifest(named: "advanced").mode == .advanced)
        precondition(Goal9Fixture.manifest(named: "offline").chat.searchPermission.state == "offline")
        let reconnectFixture = Goal9Fixture.manifest(named: "reconnect")
        precondition(reconnectFixture.chat.lastEventSequence == 12)
        precondition(reconnectFixture.chat.searchPermission.state == "exhausted")
        precondition(Goal9Fixture.manifest(named: "stale-switch").mode == .advanced)
        precondition(Goal9Fixture.manifest(named: "stale-switch").chat.messages.contains { $0.text.contains("previous workspace") })
        precondition(Goal9Fixture.manifest(named: "accessibility").textScale > 1)
        precondition(
            Goal9Fixture.manifest(named: "history-large-text").textScale
                == LatticeMetrics.maximumTextScale
        )
        precondition(Goal9Fixture.manifest(named: "small").panes.sidebarWidth < Goal9Fixture.manifest(named: "large").panes.sidebarWidth)
        let telemetry = TurnTelemetry(
            phase: .verifying,
            inputTokens: 139_000,
            outputTokens: 50_000,
            additionalCostUSD: nil,
            completedSteps: 2,
            totalSteps: 4,
            beganAt: nil,
            recordedElapsedSeconds: 96,
            outcome: nil,
            reportedCostUSD: 0.3718
        )
        precondition(abs((telemetry.costUSD ?? 0) - 0.3718) < 0.000_001)
        precondition(telemetry.progress == 0.5)
        precondition(telemetry.consumedTokens == 189_000)
        precondition(telemetry.operationCount == 2)
        var unpricedTelemetry = telemetry
        unpricedTelemetry.reportedCostUSD = nil
        precondition(unpricedTelemetry.costUSD == nil)
        var unknownTelemetry = telemetry
        unknownTelemetry.inputTokens = nil
        unknownTelemetry.outputTokens = nil
        unknownTelemetry.completedSteps = nil
        unknownTelemetry.totalSteps = nil
        unknownTelemetry.reportedCostUSD = nil
        precondition(unknownTelemetry.costUSD == nil)
        precondition(unknownTelemetry.progress == nil)
        precondition(unknownTelemetry.consumedTokens == nil)
        precondition(unknownTelemetry.operationCount == nil)
        precondition(
            AssistantDraftIntent.parse("Design a bracket")
                == .message("Design a bracket")
        )
        precondition(
            AssistantDraftIntent.parse("/search M6 mounting guidance")
                == .search("M6 mounting guidance")
        )
        precondition(AssistantDraftIntent.parse("/attach") == .attach)
        precondition(AssistantDraftIntent.parse("/help") == .help)
        precondition(AssistantDraftIntent.parse("/unknown") == .unknown("/unknown"))
        await exerciseHistoryPreviewFixtures()
        exerciseAssistantProtocolV3Fixtures()
        await exerciseAssistantContractFixtures()
        await exerciseAssistantVerificationProjection()
        let layoutStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: Goal9Fixture.manifest(named: "advanced")),
            documentURL: nil
        )
        let sharedConversation = layoutStore.chat
        precondition(layoutStore.isInspectorPresented && layoutStore.navigationVisibility == .all)
        layoutStore.adapt(to: 760)
        precondition(!layoutStore.isInspectorPresented && layoutStore.navigationVisibility == .detailOnly)
        layoutStore.adapt(to: 1_440)
        precondition(layoutStore.isInspectorPresented && layoutStore.navigationVisibility == .all)
        layoutStore.chooseMode(.autopilot)
        layoutStore.chooseMode(.advanced)
        precondition(layoutStore.chat == sharedConversation)
        layoutStore.setInspectorPresented(false, manually: false)
        layoutStore.inspectorTab = .details
        let focusGeneration = layoutStore.forgeFocusGeneration
        layoutStore.focusAssistantComposer()
        precondition(layoutStore.isInspectorPresented)
        precondition(layoutStore.inspectorTab == .assistant)
        precondition(layoutStore.forgeFocusGeneration == focusGeneration + 1)
        await layoutStore.close()
        var state = ChatState()
        ChatReducer.reduce(&state, .appendUser("fixture request"))
        ChatReducer.reduce(&state, .beginAssistant)
        let sequence = state.messages.last?.sequence ?? 0
        ChatReducer.reduce(&state, .appendAssistant("working", sequence: sequence))
        ChatReducer.reduce(&state, .finishAssistant)
        precondition(state.messages.count == 2 && state.messages.last?.isStreaming == false)
        ChatReducer.reduce(&state, .setSearchPermission(true))
        precondition(state.searchPermission.allowed)
        ChatReducer.reduce(&state, .clarification(ClarificationRequest(prompt: "Choose", options: ["A", "B"])))
        precondition(state.pendingClarification != nil)
        ChatReducer.reduce(&state, .answerClarification("A"))
        precondition(state.pendingClarification?.answer == "A")
        precondition(state.pendingClarification?.isResolved == false)
        ChatReducer.reduce(&state, .resolveClarification("A", clarificationID: state.pendingClarification!.id))
        precondition(state.messages.last?.clarification?.isResolved == true)
        ChatReducer.reduce(&state, .attachArtifact(ChatArtifactLink(name: "part.step", kind: "STEP", resultTruth: "measured")))
        precondition(state.hasUsableArtifact)
        for index in 0..<2_050 {
            ChatReducer.reduce(&state, .appendUser("bounded \(index)"))
        }
        precondition(state.messages.count == 2_000)
        precondition(!ChatStreamContext(workspaceID: "w", conversationID: "c", turnID: "t", sequence: 2)
            .accepts(workspaceID: "w", conversationID: "c", turnID: "old", sequence: 3))
        let legacy = #"{"schemaVersion":1,"workspaceID":"legacy","designName":"Legacy","designSummary":"","draftBrief":"","attachments":[],"acceptedRequests":[],"versions":[],"selection":{"kind":"design"},"panes":{"sidebarVisible":true,"inspectorVisible":false,"sidebarWidth":240,"inspectorWidth":340},"camera":{"orientation":0,"wireframe":false},"forge":{"isExpanded":false,"startingPoint":"general"},"textScale":1,"resultReveal":{"submissionID":null,"versionID":null,"inspectorDismissed":false,"contextChanged":false,"revealed":false},"createdAt":"2025-01-01T00:00:00Z","updatedAt":"2025-01-01T00:00:00Z"}"#
        let decoder = JSONDecoder(); decoder.dateDecodingStrategy = .iso8601
        let v1 = try! decoder.decode(ProjectManifest.self, from: Data(legacy.utf8))
        precondition(v1.schemaVersion == ProjectManifest.currentSchemaVersion && v1.modeChoice == .complete(.advanced))
        precondition(v1.history == HistoryRestorationState())
        let prior = Data("{\"schemaVersion\":2}".utf8)
        let v2 = try! decoder.decode(ProjectManifest.self, from: prior)
        precondition(v2.schemaVersion == 3)
        precondition(v2.history == HistoryRestorationState())
        let future = Data("{\"schemaVersion\":4}".utf8)
        let v4 = try! decoder.decode(ProjectManifest.self, from: future)
        precondition(v4.schemaVersion == 4)
        precondition(v4.history == HistoryRestorationState())
        let historyOID = "dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd"
        let recordedHistory = DesignHistoryRecord(
            status: "recorded",
            branch: "restore/original",
            commitOID: historyOID,
            objectFormat: "sha256",
            errorCode: nil
        )!
        let historyData = try! JSONEncoder().encode(recordedHistory)
        let historyRoundTrip = try! JSONDecoder().decode(
            DesignHistoryRecord.self,
            from: historyData
        )
        precondition(historyRoundTrip == recordedHistory)
        precondition(historyRoundTrip.summary == "restore/original · \(historyOID.prefix(12))")
        let legacyVersion = VersionRecord(
            displayName: "Legacy version",
            state: .finished,
            intent: "Legacy version without Git projection."
        )
        let legacyVersionData = try! JSONEncoder().encode(legacyVersion)
        precondition(
            try! JSONDecoder().decode(VersionRecord.self, from: legacyVersionData).history == nil
        )
        let malformedHistory = Data(
            #"{"status":"recorded","branch":"main","commitOID":"attempted","objectFormat":"sha256"}"#.utf8
        )
        let rejectedHistory = try! JSONDecoder().decode(
            DesignHistoryRecord.self,
            from: malformedHistory
        )
        precondition(rejectedHistory.status == "unavailable")
        precondition(rejectedHistory.commitOID == nil)
        let malformedHistoryShapes: [Any] = [
            "not-an-object",
            7,
            ["unexpected": "object"],
            ["status": NSNull()],
            ["status": "recorded", "branch": 4, "commitOID": historyOID, "objectFormat": "sha256"],
            ["status": "recorded", "branch": "main", "commitOID": [historyOID], "objectFormat": "sha256"],
            ["status": "recorded", "branch": "main", "commitOID": historyOID, "objectFormat": false],
            ["status": "unavailable", "errorCode": ["nested": "value"]],
            ["status": "future_recorded", "branch": "main", "commitOID": historyOID, "objectFormat": "sha256"],
            ["array-shaped-history"],
        ]
        let manifestWithHistorySlots = ProjectManifest(
            versions: (0 ... malformedHistoryShapes.count).map { index in
                VersionRecord(
                    displayName: "History fixture \(index)",
                    state: .finished,
                    intent: "Manifest history decoding fixture."
                )
            }
        )
        let encodedManifest = try! JSONEncoder().encode(manifestWithHistorySlots)
        var manifestObject = try! JSONSerialization.jsonObject(with: encodedManifest) as! [String: Any]
        var manifestVersions = manifestObject["versions"] as! [[String: Any]]
        for (index, shape) in malformedHistoryShapes.enumerated() {
            manifestVersions[index]["history"] = shape
        }
        manifestVersions[malformedHistoryShapes.count]["history"] = NSNull()
        manifestObject["versions"] = manifestVersions
        let malformedManifest = try! JSONSerialization.data(withJSONObject: manifestObject)
        let toleratedManifest = try! JSONDecoder().decode(
            ProjectManifest.self,
            from: malformedManifest
        )
        precondition(toleratedManifest.versions.count == manifestVersions.count)
        precondition(toleratedManifest.versions.dropLast().allSatisfy {
            $0.history?.status == "unavailable" && $0.history?.commitOID == nil
        })
        precondition(toleratedManifest.versions.last?.history == nil)

        let liveHistory = RawBridgeEventEnvelope(
            version: 2,
            workspaceID: "history-workspace",
            requestID: "history-status",
            type: "submission_status",
            payload: .object([
                "submission_id": .string("submission-1"),
                "run_id": .string("run-1"),
                "status": .object([
                    "id": .string("run-1"),
                    "status": .string("finished"),
                    "history_status": .string("recorded"),
                    "history_branch": .string("main"),
                    "history_commit": .string(historyOID),
                    "history_object_format": .string("sha256"),
                ]),
            ])
        ).typed()
        guard case let .submission(liveStatus) = liveHistory.event else {
            preconditionFailure("history status fixture decoded to the wrong event")
        }
        precondition(liveStatus.history?.commitOID == historyOID)

        let mismatchedWireIdentity = RawBridgeEventEnvelope(
            version: 2,
            workspaceID: "history-workspace",
            requestID: "history-wire-mismatch",
            type: "submission_status",
            payload: .object([
                "submission_id": .string("submission-1"),
                "run_id": .string("run-1"),
                "status": .object([
                    "id": .string("run-2"),
                    "status": .string("finished"),
                    "history_status": .string("recorded"),
                    "history_branch": .string("main"),
                    "history_commit": .string(historyOID),
                    "history_object_format": .string("sha256"),
                ]),
            ])
        ).typed()
        guard case let .diagnostic(identityDiagnostic) = mismatchedWireIdentity.event else {
            preconditionFailure("mismatched wire identities escaped protocol diagnostics")
        }
        precondition(identityDiagnostic.eventType == "run_identity_mismatch")

        let reopenedHistory = RawBridgeEventEnvelope(
            version: 2,
            workspaceID: "history-workspace",
            requestID: "history-details",
            type: "run_details_loaded",
            payload: .object([
                "run_id": .string("run-1"),
                "run": .object([
                    "state": .string("ready"),
                    "value": .object([
                        "id": .string("run-1"),
                        "status": .string("finished"),
                        "history_status": .string("conflict"),
                        "history_branch": .string("mounting/right"),
                        "history_attempted_commit": .string(String(repeating: "e", count: 64)),
                    ]),
                ]),
            ])
        ).typed()
        guard case let .runDetails(reopenedDetails) = reopenedHistory.event else {
            preconditionFailure("history details fixture decoded to the wrong event")
        }
        precondition(reopenedDetails.status.history?.status == "conflict")
        precondition(reopenedDetails.status.history?.commitOID == nil)

        let terminalHistoryOID = String(repeating: "f", count: 64)
        let terminalHistory = RawBridgeEventEnvelope(
            version: 2,
            workspaceID: "history-workspace",
            requestID: "history-terminal",
            type: "submission_finished",
            payload: .object([
                "submission_id": .string("submission-1"),
                "run_id": .string("run-1"),
                "status": .object([
                    "id": .string("run-1"),
                    "status": .string("finished"),
                    "history_status": .string("unavailable"),
                    "history_error_code": .string("stale_status"),
                ]),
                "run": .object([
                    "id": .string("run-1"),
                    "status": .string("finished"),
                    "history_status": .string("recorded"),
                    "history_branch": .string("main"),
                    "history_commit": .string(terminalHistoryOID),
                    "history_object_format": .string("sha256"),
                ]),
            ])
        ).typed()
        guard case let .runDetails(terminalDetails) = terminalHistory.event else {
            preconditionFailure("terminal history fixture decoded to the wrong event")
        }
        precondition(terminalDetails.status.history?.status == "recorded")
        precondition(terminalDetails.status.history?.commitOID == terminalHistoryOID)

        let mismatchedTerminalWireIdentity = RawBridgeEventEnvelope(
            version: 2,
            workspaceID: "history-workspace",
            requestID: "history-terminal-wire-mismatch",
            type: "submission_finished",
            payload: .object([
                "submission_id": .string("submission-1"),
                "run_id": .string("run-1"),
                "status": .object([
                    "id": .string("run-1"),
                    "status": .string("finished"),
                ]),
                "run": .object([
                    "id": .string("run-2"),
                    "status": .string("finished"),
                    "state": .null,
                    "history_status": .string("recorded"),
                    "history_branch": .string("main"),
                    "history_commit": .string(terminalHistoryOID),
                    "history_object_format": .string("sha256"),
                ]),
            ])
        ).typed()
        guard case let .diagnostic(terminalIdentityDiagnostic) =
            mismatchedTerminalWireIdentity.event
        else {
            preconditionFailure("mismatched terminal identities escaped diagnostics")
        }
        precondition(terminalIdentityDiagnostic.eventType == "run_identity_mismatch")

        let identityStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                workspaceID: "history-identity-workspace",
                versions: [VersionRecord(
                    displayName: "Bound history version",
                    runID: "run-1",
                    submissionID: "submission-1",
                    history: recordedHistory,
                    state: .finished,
                    intent: "Reject cross-run history attribution."
                )]
            )),
            documentURL: nil
        )
        precondition(identityStore.history.runID == HistoryRunID("run-1"))
        let persistedHistoryBranch = HistoryBranchName("main")!
        identityStore.selectHistory(.localBranch(persistedHistoryBranch))
        precondition(
            identityStore.document.manifest.history.selection
                == .localBranch(persistedHistoryBranch)
        )
        let mismatchedStatus = RawBridgeEventEnvelope(
            version: 2,
            workspaceID: identityStore.id,
            requestID: "history-mismatched-status",
            type: "submission_status",
            payload: .object([
                "submission_id": .string("submission-1"),
                "run_id": .string("run-2"),
                "status": .object([
                    "id": .string("run-2"),
                    "status": .string("finished"),
                    "history_status": .string("recorded"),
                    "history_branch": .string("main"),
                    "history_commit": .string(terminalHistoryOID),
                    "history_object_format": .string("sha256"),
                ]),
            ])
        ).typed()
        await identityStore.apply(mismatchedStatus)
        precondition(identityStore.versions[0].runID == "run-1")
        precondition(identityStore.versions[0].history == recordedHistory)

        let mismatchedTerminal = RawBridgeEventEnvelope(
            version: 2,
            workspaceID: identityStore.id,
            requestID: "history-mismatched-terminal",
            type: "submission_finished",
            payload: .object([
                "submission_id": .string("submission-1"),
                "run_id": .string("run-2"),
                "status": .object([
                    "id": .string("run-2"),
                    "status": .string("finished"),
                ]),
                "run": .object([
                    "id": .string("run-2"),
                    "status": .string("finished"),
                    "history_status": .string("recorded"),
                    "history_branch": .string("main"),
                    "history_commit": .string(terminalHistoryOID),
                    "history_object_format": .string("sha256"),
                ]),
            ])
        ).typed()
        await identityStore.apply(mismatchedTerminal)
        precondition(identityStore.versions[0].runID == "run-1")
        precondition(identityStore.versions[0].history == recordedHistory)
        await identityStore.close()
        precondition(identityStore.history.lifecycle == .closed)

        await exerciseCapturedBriefAssistantSend()
        await exerciseRunlessAdmissionReopen()
        await exerciseAssistantFrames()
        await exerciseAssistantSearchEvents()
        await exerciseAssistantArtifactReveal()
        await exerciseAssistantTurnStatusArtifactFlow()
    }

    private static func releaseAuthorityFixture(status: String) -> JSONValue {
        let digest = String(repeating: "a", count: 64)
        let origin: [String: Any] = [
            "generation": "ver-0002",
            "parent_generation": "ver-0001",
            "state_hash": String(repeating: "b", count: 64),
            "created_at": "2026-07-26T12:00:00Z",
        ]
        let withdrawalOrigin: [String: Any] = [
            "generation": "ver-0003",
            "parent_generation": "ver-0002",
            "state_hash": String(repeating: "c", count: 64),
            "created_at": "2026-07-26T12:00:00Z",
        ]
        let authorized = status == "authorized"
        let projection: [String: Any] = if authorized {
            [
                "status": "authorized", "authorization_id": "rel-1",
                "authorization_hash": String(repeating: "d", count: 64),
                "authorization_generation": "ver-0002", "withdrawal_id": NSNull(),
                "withdrawal_hash": NSNull(), "withdrawal_generation": NSNull(), "in_sync": true,
            ]
        } else if status == "withdrawn" {
            [
                "status": "withdrawn", "authorization_id": "rel-1",
                "authorization_hash": String(repeating: "d", count: 64),
                "authorization_generation": "ver-0002", "withdrawal_id": "rwd-1",
                "withdrawal_hash": String(repeating: "e", count: 64),
                "withdrawal_generation": "ver-0003", "in_sync": true,
            ]
        } else {
            [
                "status": "reviewing", "authorization_id": NSNull(), "authorization_hash": NSNull(),
                "authorization_generation": NSNull(), "withdrawal_id": NSNull(),
                "withdrawal_hash": NSNull(), "withdrawal_generation": NSNull(), "in_sync": true,
            ]
        }
        let authorization: [String: Any]? = authorized ? [
            "id": "rel-1", "authorization_hash": String(repeating: "d", count: 64),
            "project_id": "project-1", "revision_id": "revision-1",
            "reviewed_generation_id": "ver-0001",
            "reviewed_generation_state_hash": digest,
            "verified_state_id": "state-1", "verified_state_hash": digest,
        ] : nil
        let root: [String: Any] = [
            "baseline": [
                "project_id": "project-1", "state_id": "state-1", "generation": "ver-0001",
                "revision_id": "revision-1", "state_hash": digest,
                "reviewed_generation_state_hash": digest,
            ],
            "decision_status": [:],
            "authority_status": status,
            "authorization": authorization ?? NSNull(),
            "projection": projection,
            "authorization_origin": status == "reviewing" ? NSNull() : origin,
            "withdrawal_origin": status == "withdrawn" ? withdrawalOrigin : NSNull(),
        ]
        let data = try! JSONSerialization.data(withJSONObject: root)
        return try! JSONDecoder().decode(JSONValue.self, from: data)
    }

    private static func engineeringProgramFixture() -> Data {
        let stages = [
            "need",
            "stakeholder_requirements",
            "concept_of_operations",
            "system_requirements",
            "architecture_definition",
            "concept_design",
            "preliminary_design",
            "detailed_design",
            "analysis_and_simulation",
            "prototype_realization",
            "verification",
            "validation",
            "production_release",
            "operation_and_sustainment",
            "retirement_and_disposal",
        ]
        let lifecycle: [[String: Any]] = stages.enumerated().map { index, stage in
            let status: String = switch index {
            case 0: "completed"
            case 1: "not_applicable"
            case 14: "blocked"
            default: "pending"
            }
            return [
                "id": "checkpoint-\(index + 1)",
                "stage": stage,
                "sequence": index + 1,
                "status": status,
                "entry_criteria": [],
                "exit_criteria": [],
                "required_evidence_ids": [],
                "authority_record_ids": stage == "production_release"
                    ? ["authority-release"]
                    : [],
            ]
        }
        let program: [String: Any] = [
            "contract_id": "lattice.engineering-program",
            "contract_version": "1.0.0",
            "program_id": "program-fixture",
            "project_id": "project-fixture",
            "revision_id": "revision-two",
            "lifecycle_checkpoints": lifecycle,
            "work_packages": [[
                "id": "work-analysis",
                "title": "Load-path analysis",
                "stage": "analysis_and_simulation",
                "status": "pending",
                "task_ids": ["task-analysis"],
                "dependency_work_package_ids": [],
                "required_competency_ids": ["competency-analysis"],
                "risk_ids": ["risk-load"],
            ]],
            "requirement_graph": [
                "id": "requirement-graph",
                "requirement_ids": ["requirement-load"],
                "requirement_node_ids": ["node-requirement"],
                "dependency_link_ids": [],
            ],
            "analysis_graph": [
                "id": "analysis-graph",
                "task_ids": ["task-analysis"],
                "task_node_ids": ["node-analysis"],
                "claim_ids": ["claim-load"],
                "dependency_link_ids": [],
            ],
            "product_definition_graph": [
                "id": "product-graph",
                "node_ids": ["node-a", "node-b"],
                "edge_ids": ["edge-a-b"],
                "interface_ids": ["interface-a", "interface-b"],
                "parameter_ids": ["parameter-a"],
                "artifact_ids": ["artifact-a"],
                "configuration_ids": ["configuration-main"],
                "dependency_link_ids": [],
            ],
            "claim_evidence_graph": [
                "id": "claim-evidence-graph",
                "claims": [[
                    "id": "claim-load",
                    "status": "passed",
                    "truth_state": "solver",
                    "stale": false,
                    "evidence_binding_ids": ["binding-load"],
                    "limitations": [],
                ]],
                "evidence_bindings": [[
                    "id": "binding-load",
                    "evidence_id": "evidence-load",
                    "claim_id": "claim-load",
                    "revision_id": "revision-two",
                    "validity": "current",
                ]],
                "dependency_link_ids": [],
            ],
            "competency_graph": [
                "id": "competency-graph",
                "taxonomy_id": "lattice.mechanical-engineering-competencies",
                "taxonomy_version": "1.0.0",
                "requirements": [[
                    "id": "competency-requirement-analysis",
                    "task_id": "task-analysis",
                    "competency_id": "competency-analysis",
                    "required_level": 3,
                    "rationale": "High-consequence analysis",
                    "risk_drivers": ["risk-load"],
                    "matched_signals": ["combined load"],
                    "gap": 1,
                ]],
                "assessments": [[
                    "id": "competency-assessment-analysis",
                    "competency_id": "competency-analysis",
                    "level": 2,
                    "evidence_ids": ["evidence-competency"],
                    "independent_evidence_ids": [],
                ]],
                "dependency_link_ids": [],
            ],
            "capability_registry": [
                "id": "capability-registry",
                "registry_version": "registry-7",
                "captured_at": "2026-07-26T00:15:00Z",
                "records": [[
                    "id": "capability-nonlinear",
                    "capability_key": "analysis.nonlinear",
                    "version": "2.1.0",
                    "availability": "installed",
                    "limits": [
                        "No contact model",
                        "No plasticity",
                        "Mesh size capped",
                        "No thermal coupling",
                        "No fatigue coupling",
                        "No optimization",
                        "No remote execution",
                        "No physical validation",
                        "Specialist review required",
                        "License approval pending",
                    ],
                    "acquisition": [
                        "mode": "requested",
                        "source": "approved registry",
                        "acquired_at": "pending",
                        "approval_required": true,
                        "license_or_terms": "commercial approval required",
                    ],
                    "future_capability_extension": ["value": 42],
                ]],
            ],
            "notebook": [
                "id": "notebook-main",
                "entries": [
                    [
                        "id": "notebook-entry-one",
                        "sequence": 1,
                        "created_at": "2026-07-26T00:20:00Z",
                        "author": "Lead",
                        "entry_type": "decision",
                        "text": "Selected the governing load case",
                        "limitations": [],
                    ],
                    [
                        "id": "notebook-entry-two",
                        "sequence": 2,
                        "created_at": "2026-07-26T00:40:00Z",
                        "author": "Lead",
                        "entry_type": "verification",
                        "text": "Reviewed evidence and remaining limitations",
                        "limitations": ["Physical validation remains pending"],
                    ],
                ],
            ],
            "risks": [[
                "id": "risk-load",
                "description": "Load may exceed the verified envelope",
                "cause": "Input uncertainty",
                "consequence": "Loss of function",
                "likelihood": "possible",
                "severity": "high",
                "owner": "Lead engineer",
                "status": "open",
                "mitigation_ids": ["mitigation-test"],
                "dependency_ids": ["claim-load"],
            ]],
            "configurations": [[
                "id": "configuration-main",
                "name": "Main baseline",
                "baseline": "design",
                "status": "current",
                "parent_configuration_id": NSNull(),
                "fingerprint": String(repeating: "a", count: 64),
                "node_ids": ["node-a"],
                "parameter_ids": ["parameter-a"],
            ]],
            "authority_records": [[
                "id": "authority-release",
                "actor_id": "engineer-one",
                "actor_name": "Engineer One",
                "human": true,
                "scope": "final_release",
                "decision": "approved",
                "signed_at": "2026-07-26T01:00:00Z",
                "evidence_ids": ["evidence-load"],
                "limitations": [],
            ]],
            "release_boundaries": [[
                "id": "release-final",
                "kind": "final_release",
                "status": "draft",
                "configuration_ids": ["configuration-main"],
                "mandatory_requirement_ids": ["requirement-load"],
                "claim_ids": ["claim-load"],
                "authority_record_ids": ["authority-release"],
                "limitations": [],
            ]],
            "invalidations": [[
                "id": "invalidation-load",
                "reason": "Load changed",
                "prior_revision_id": "revision-one",
                "new_revision_id": "revision-two",
                "created_at": "2026-07-26T00:45:00Z",
                "changed_ids": ["parameter-load"],
                "stale_descendant_ids": ["claim-old"],
                "carried_forward_evidence_binding_ids": ["binding-load"],
            ]],
            "stale_record_ids": ["claim-old"],
            "future_program_extension": ["solver_queue_depth": 3],
        ]
        return try! JSONSerialization.data(withJSONObject: [
            "contract_id": "lattice.universal-mechanical-engineering-project",
            "contract_version": "1.0.0",
            "spec": ["original_user_request": "Develop a load path"],
            "graph": ["nodes": []],
            "engineering_program": program,
        ])
    }

    private static func exerciseAssistantProtocolV3Fixtures() {
        let capabilities = RawBridgeEventEnvelope(
            version: 3,
            workspaceID: "fixture-workspace",
            requestID: "capabilities",
            type: "assistant_capabilities",
            payload: .object([
                "backend_healthy": .bool(true),
                "capabilities": .object([
                    "protocol_version": .unsignedInteger(1),
                    "assistant": .object([
                        "available": .bool(true),
                        "model_label": .string("Fixture model"),
                        "clarification_resume": .bool(true),
                        "replayable_events": .bool(true),
                        "cancellation": .bool(true),
                        "generated_cad": .object([
                            "available": .bool(true),
                            "configured": .bool(true),
                            "containment_available": .bool(true),
                            "reason_code": .null,
                            "scope": .string("project_local_generated_engineering_code"),
                            "standard_fallback": .bool(true),
                            "experimental": .bool(false),
                            "opt_in_prefix": .null,
                            "future_execution_class": .string("isolated-v2"),
                        ]),
                    ]),
                ]),
            ])
        ).typed()
        guard case let .assistant(.capabilities(
            protocolVersion,
            healthy,
            available,
            model,
            _,
            generatedCad,
            features
        )) = capabilities.event else {
            preconditionFailure("capabilities fixture decoded to the wrong event")
        }
        precondition(protocolVersion == 1 && healthy && available && model == "Fixture model")
        precondition(features["clarifications"] == true && features["reconnect"] == true)
        precondition(
            generatedCad?.available == true
                && generatedCad?.configured == true
                && generatedCad?.containmentAvailable == true
                && generatedCad?.scope == "project_local_generated_engineering_code"
                && generatedCad?.standardFallback == true
                && generatedCad?.extra["future_execution_class"] == .string("isolated-v2")
        )

        let malformedGeneratedCad = RawBridgeEventEnvelope(
            version: 3,
            workspaceID: "fixture-workspace",
            requestID: "malformed-generated-cad",
            type: "assistant_capabilities",
            payload: .object([
                "capabilities": .object([
                    "protocol_version": .unsignedInteger(1),
                    "assistant": .object([
                        "available": .bool(true),
                        "generated_cad": .object([
                            "available": .bool(true),
                            "configured": .bool(false),
                            "containment_available": .bool(true),
                            "scope": .string("project_local_generated_engineering_code"),
                            "standard_fallback": .bool(true),
                        ]),
                    ]),
                ]),
            ])
        ).typed()
        guard case .diagnostic = malformedGeneratedCad.event else {
            preconditionFailure("malformed generated CAD capability did not fail closed")
        }

        let recovery = RawBridgeEventEnvelope(
            version: 3,
            workspaceID: "fixture-workspace",
            requestID: "recovery",
            type: "assistant_stream_state",
            payload: .object([
                "turn_id": .string("turn-1"),
                "state": .string("gap_detected"),
                "after_sequence": .unsignedInteger(12),
                "attempt": .unsignedInteger(2),
                "recovery_required": .bool(true),
            ])
        ).typed()
        guard case let .assistant(.streamState(turnID, state, after, attempt, required, _)) = recovery.event else {
            preconditionFailure("stream recovery fixture decoded to the wrong event")
        }
        precondition(turnID == "turn-1" && state == "gap_detected" && after == 12 && attempt == 2 && required)
    }

    @MainActor
    private static func exerciseAssistantContractFixtures() async {
        let capability = RawBridgeEventEnvelope(
            version: 3,
            workspaceID: "contract-workspace",
            requestID: "capability-v1",
            type: "assistant_capabilities",
            payload: .object([
                "backend_healthy": .bool(true),
                "capabilities": .object([
                    "protocol_version": .unsignedInteger(1),
                    "assistant": .object(["available": .bool(true)]),
                ]),
            ])
        ).typed()
        guard case let .assistant(.capabilities(version, healthy, available, _, _, _, _)) = capability.event else {
            preconditionFailure("v1 capability fixture did not decode")
        }
        precondition(version == 1 && healthy && available)

        let unsupportedStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest()),
            documentURL: nil,
            runtime: CapturedBriefRuntime()
        )
        unsupportedStore.runtimeConnection = .ready(appOwned: false)
        await unsupportedStore.apply(RawBridgeEventEnvelope(
            version: 3,
            workspaceID: unsupportedStore.id,
            requestID: "capability-v2",
            type: "assistant_capabilities",
            payload: .object([
                "backend_healthy": .bool(true),
                "capabilities": .object([
                    "protocol_version": .unsignedInteger(2),
                    "assistant": .object([
                        "available": .bool(true),
                        "clarification_resume": .bool(true),
                        "replayable_events": .bool(true),
                    ]),
                ]),
            ])
        ).typed())
        guard case let .unavailable(message) = unsupportedStore.assistantAvailability else {
            preconditionFailure("unsupported assistant protocol was advertised as ready")
        }
        precondition(message.contains("protocol v2 is unsupported"))
        precondition(!unsupportedStore.assistantCapabilities.canClarify)
        precondition(!unsupportedStore.assistantCapabilities.canReconnect)
        precondition(!unsupportedStore.assistantCapabilities.canSearch)
        await unsupportedStore.close()

        var staleSearch = SearchPermission()
        staleSearch.allowed = true
        staleSearch.queryDisclosure = "restored private query"
        staleSearch.state = "searching"
        let searchDisabledRuntime = CapturedBriefRuntime()
        let searchDisabledStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                draftBrief: "Answer without web search",
                chat: ChatState(
                    draft: "Answer without web search",
                    searchPermission: staleSearch,
                    conversationID: "search-disabled-conversation"
                )
            )),
            documentURL: nil,
            runtime: searchDisabledRuntime
        )
        searchDisabledStore.runtimeConnection = .ready(appOwned: false)
        await searchDisabledStore.apply(RawBridgeEventEnvelope(
            version: 3,
            workspaceID: searchDisabledStore.id,
            requestID: "search-disabled-capability",
            type: "assistant_capabilities",
            payload: .object([
                "backend_healthy": .bool(true),
                "capabilities": .object([
                    "protocol_version": .unsignedInteger(1),
                    "features": .object(["search": .bool(false)]),
                    "assistant": .object([
                        "available": .bool(true),
                        "generated_cad": .object([
                            "available": .bool(false),
                            "configured": .bool(true),
                            "containment_available": .bool(false),
                            "reason_code": .string("containment_unavailable"),
                            "scope": .string("project_local_generated_engineering_code"),
                            "standard_fallback": .bool(true),
                        ]),
                    ]),
                ]),
            ])
        ).typed())
        precondition(!searchDisabledStore.assistantCapabilities.canSearch)
        precondition(
            searchDisabledStore.assistantCapabilities.generatedCad?.configured == true
                && searchDisabledStore.assistantCapabilities.generatedCad?
                    .containmentAvailable == false
                && searchDisabledStore.assistantCapabilities.generatedCad?
                    .reasonCode == "containment_unavailable"
        )
        precondition(!searchDisabledStore.chat.searchPermission.allowed)
        precondition(searchDisabledStore.chat.searchPermission.queryDisclosure == nil)
        precondition(searchDisabledStore.chat.searchPermission.state == "unavailable")
        // Even a stale post-capability toggle must fail closed at submission.
        searchDisabledStore.chat.searchPermission.allowed = true
        await searchDisabledStore.submitAssistantTurn()
        let searchDisabledCommands = await searchDisabledRuntime.assistantCommands()
        precondition(searchDisabledCommands.count == 1)
        precondition(searchDisabledCommands[0].payload["allow_web_search"]?.boolValue == false)
        await searchDisabledStore.close()

        let clarificationFrame = RawBridgeEventEnvelope(
            version: 2,
            workspaceID: "contract-workspace",
            requestID: "clarification-frame",
            type: "assistant_frame",
            payload: .object([
                "frame": .object([
                    "protocol_version": .integer(1),
                    "turn_id": .string("clarify-turn"),
                    "sequence": .unsignedInteger(4),
                    "type": .string("clarification_required"),
                    "data": .object([
                        "clarifications": .array([.object([
                            "clarification_id": .string("server-clarification"),
                            "prompt": .string("Choose a material"),
                            "options": .array([.object(["label": .string("Aluminum")])]),
                        ])]),
                    ]),
                ]),
            ])
        ).typed()
        guard case let .assistant(.clarification(_, _, clarificationID, prompt, options)) = clarificationFrame.event else {
            preconditionFailure("nested clarification fixture did not decode")
        }
        precondition(clarificationID == "server-clarification" && prompt == "Choose a material" && options == ["Aluminum"])

        let runtime = CapturedBriefRuntime()
        let store = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                draftBrief: "Aluminum bracket",
                chat: ChatState(
                    draft: "Aluminum",
                    pendingClarification: ClarificationRequest(
                        id: "server-clarification",
                        prompt: "Choose a material"
                    ),
                    conversationID: "contract-conversation",
                    activeTurnID: "clarify-turn",
                    lastEventSequence: 4
                )
            )),
            documentURL: nil,
            runtime: runtime
        )
        store.runtimeConnection = .ready(appOwned: false)
        store.assistantAvailability = .ready(model: "fixture")
        store.assistantCapabilities = AssistantCapabilities(
            protocolVersion: 1,
            backendHealthy: true,
            features: ["clarifications": true],
            available: true
        )
        await store.submitAssistantTurn()
        precondition(store.pendingClarificationSubmissionID != nil)
        var clarificationCommands = await runtime.assistantCommands()
        precondition(clarificationCommands.count == 1)
        precondition(clarificationCommands[0].payload["answer"]?.stringValue == "Aluminum")
        precondition(store.chat.pendingClarification?.answer == "Aluminum")
        await store.apply(RawBridgeEventEnvelope(
            version: 3,
            workspaceID: store.id,
            requestID: "clarification-rejected",
            type: "assistant_stream_state",
            payload: .object([
                "turn_id": .string("clarify-turn"),
                "state": .string("resume_rejected"),
                "attempt": .unsignedInteger(0),
                "recovery_required": .bool(false),
                "error": .object(["message": .string("fixture rejection")]),
            ])
        ).typed())
        precondition(store.pendingClarificationSubmissionID == nil)
        precondition(store.chat.pendingClarification?.id == "server-clarification")
        precondition(store.chat.draft == "Aluminum")
        precondition(store.inlineError?.contains("answer is preserved") == true)
        store.reduceChat(.setDraft("Titanium"))
        await store.submitAssistantTurn()
        precondition(store.pendingClarificationSubmissionID != nil)
        clarificationCommands = await runtime.assistantCommands()
        precondition(clarificationCommands.count == 2)
        precondition(clarificationCommands[1].payload["answer"]?.stringValue == "Titanium")
        precondition(store.chat.pendingClarification?.answer == "Titanium")
        store.reduceChat(.setDraft("Copper for the next message"))

        let savedClarification = try! JSONDecoder().decode(
            ProjectManifest.self,
            from: JSONEncoder().encode(store.document.manifest)
        )
        await store.close()
        let reopenedStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: savedClarification),
            documentURL: nil,
            runtime: CapturedBriefRuntime()
        )
        precondition(reopenedStore.pendingClarificationSubmissionID == nil)
        precondition(reopenedStore.chat.pendingClarification?.answer == "Titanium")
        precondition(reopenedStore.chat.draft == "Copper for the next message")

        await reopenedStore.apply(RawBridgeEventEnvelope(
            version: 3,
            workspaceID: reopenedStore.id,
            requestID: "unrelated-clarification-submitted",
            type: "clarification_submitted",
            payload: .object([
                "turn_id": .string("clarify-turn"),
                "sequence": .unsignedInteger(5),
                "clarification_id": .string("another-clarification"),
                "answer": .string("Unrelated"),
            ])
        ).typed())
        precondition(reopenedStore.chat.lastEventSequence == 4)
        precondition(reopenedStore.chat.pendingClarification?.id == "server-clarification")

        await reopenedStore.apply(RawBridgeEventEnvelope(
            version: 3,
            workspaceID: reopenedStore.id,
            requestID: "clarification-submitted",
            type: "clarification_submitted",
            payload: .object([
                "turn_id": .string("clarify-turn"),
                "sequence": .unsignedInteger(5),
                "clarification_id": .string("server-clarification"),
            ])
        ).typed())
        precondition(reopenedStore.pendingClarificationSubmissionID == nil)
        precondition(reopenedStore.chat.pendingClarification == nil)
        precondition(reopenedStore.chat.messages.last?.role == .user)
        precondition(reopenedStore.chat.messages.last?.text == "Titanium")
        precondition(reopenedStore.chat.draft == "Copper for the next message")
        await reopenedStore.close()

        let reconnectRuntime = CapturedBriefRuntime()
        let reconnectStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                chat: ChatState(
                    conversationID: "reconnect-conversation",
                    activeTurnID: "reconnect-turn",
                    lastEventSequence: 12
                )
            )),
            documentURL: nil,
            runtime: reconnectRuntime
        )
        reconnectStore.runtimeConnection = .ready(appOwned: false)
        reconnectStore.assistantAvailability = .ready(model: "fixture")
        reconnectStore.assistantCapabilities = AssistantCapabilities(
            protocolVersion: 1,
            backendHealthy: true,
            features: ["reconnect": true],
            available: true
        )
        await reconnectStore.apply(RawBridgeEventEnvelope(
            version: 3,
            workspaceID: reconnectStore.id,
            requestID: "stream-exhausted",
            type: "assistant_stream_state",
            payload: .object([
                "turn_id": .string("reconnect-turn"),
                "state": .string("exhausted"),
                "after_sequence": .unsignedInteger(12),
                "attempt": .unsignedInteger(4),
                "recovery_required": .bool(true),
                "error": .object(["message": .string("fixture transport loss")]),
            ])
        ).typed())
        precondition(reconnectStore.notice?.actionTitle == "Reconnect")
        precondition(reconnectStore.notice?.message.contains("recovery stopped") == true)
        precondition(reconnectStore.notice?.message.contains("stalled at event 12") == true)
        precondition(reconnectStore.notice?.message.contains("fixture transport loss") == true)
        await reconnectStore.reconnectAssistantTurn()
        let reconnectCommands = await reconnectRuntime.assistantCommands()
        precondition(reconnectCommands.count == 1)
        precondition(reconnectCommands[0].type == "assistant_reconnect_turn")
        precondition(reconnectCommands[0].payload["turn_id"]?.stringValue == "reconnect-turn")
        precondition(reconnectCommands[0].payload["after_sequence"]?.integerValue == 12)
        precondition(reconnectStore.chat.searchPermission.state == "reconnecting")
        precondition(reconnectStore.notice?.actionTitle == "Reconnect")
        await reconnectStore.apply(RawBridgeEventEnvelope(
            version: 3,
            workspaceID: reconnectStore.id,
            requestID: "reconnect-terminal-frame",
            type: "assistant_frame",
            payload: .object([
                "frame": .object([
                    "protocol_version": .integer(1),
                    "turn_id": .string("reconnect-turn"),
                    "sequence": .unsignedInteger(13),
                    "type": .string("completed"),
                    "data": .object([:]),
                ]),
            ])
        ).typed())
        precondition(reconnectStore.chat.searchPermission.state == "off")
        precondition(reconnectStore.notice == nil)
        precondition(reconnectStore.chat.activeTurnID == nil)
        await reconnectStore.close()

        let noEventStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                chat: ChatState(
                    conversationID: "no-event-conversation",
                    activeTurnID: "no-event-turn"
                )
            )),
            documentURL: nil,
            runtime: CapturedBriefRuntime()
        )
        await noEventStore.apply(RawBridgeEventEnvelope(
            version: 3,
            workspaceID: noEventStore.id,
            requestID: "stream-exhausted-before-first-event",
            type: "assistant_stream_state",
            payload: .object([
                "turn_id": .string("no-event-turn"),
                "state": .string("exhausted"),
                "after_sequence": .unsignedInteger(0),
                "attempt": .unsignedInteger(6),
                "recovery_required": .bool(true),
            ])
        ).typed())
        precondition(noEventStore.notice?.message.contains("no events received") == true)
        precondition(noEventStore.notice?.message.contains("event 0") == false)
        precondition(noEventStore.notice?.message.contains("last received event") == false)
        await noEventStore.close()

        let unrelatedNoticeStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                chat: ChatState(
                    conversationID: "notice-conversation",
                    activeTurnID: "notice-turn",
                    lastEventSequence: 5
                )
            )),
            documentURL: nil,
            runtime: CapturedBriefRuntime()
        )
        await unrelatedNoticeStore.apply(RawBridgeEventEnvelope(
            version: 3,
            workspaceID: unrelatedNoticeStore.id,
            requestID: "notice-recovery",
            type: "assistant_stream_state",
            payload: .object([
                "turn_id": .string("notice-turn"),
                "state": .string("retrying"),
                "after_sequence": .unsignedInteger(5),
                "attempt": .unsignedInteger(1),
                "recovery_required": .bool(true),
            ])
        ).typed())
        let unrelatedNotice = WorkspaceNotice(
            kind: .information,
            message: "A saved export is ready.",
            actionTitle: nil
        )
        unrelatedNoticeStore.notice = unrelatedNotice
        await unrelatedNoticeStore.apply(RawBridgeEventEnvelope(
            version: 3,
            workspaceID: unrelatedNoticeStore.id,
            requestID: "notice-terminal-frame",
            type: "assistant_frame",
            payload: .object([
                "frame": .object([
                    "protocol_version": .integer(1),
                    "turn_id": .string("notice-turn"),
                    "sequence": .unsignedInteger(6),
                    "type": .string("completed"),
                    "data": .object([:]),
                ]),
            ])
        ).typed())
        precondition(unrelatedNoticeStore.chat.searchPermission.state == "off")
        precondition(unrelatedNoticeStore.notice?.id == unrelatedNotice.id)
        await unrelatedNoticeStore.close()

        let failureStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                draftBrief: "Preserve this",
                chat: ChatState(draft: "Preserve this")
            )),
            documentURL: nil,
            runtime: CapturedBriefRuntime()
        )
        failureStore.runtimeConnection = .ready(appOwned: false)
        let submissionID = "pending-contract-submission"
        failureStore.pendingAssistantTurnSubmissionID = submissionID
        failureStore.pendingAssistantSubmissionIDs = [submissionID]
        failureStore.pendingSubmittedDrafts[submissionID] = SubmittedDraft(
            brief: "Preserve this",
            startingPoint: .general,
            attachmentIDs: [],
            archivedAttachments: [],
            placeholderVersionID: "placeholder",
            clearForgeOnAcceptance: true,
            parentRunID: nil,
            parentGeneration: nil
        )
        failureStore.turnTelemetry = TurnTelemetry(
            phase: .planning,
            inputTokens: nil,
            outputTokens: nil,
            additionalCostUSD: nil,
            completedSteps: 0,
            totalSteps: 1,
            beganAt: .now,
            recordedElapsedSeconds: nil,
            outcome: nil,
            reportedCostUSD: 0.01
        )
        await failureStore.apply(RawBridgeEventEnvelope(
            version: 3,
            workspaceID: failureStore.id,
            requestID: "unavailable",
            type: "assistant_unavailable",
            payload: .object([
                "submission_id": .string(submissionID),
                "turn_id": .string("old-conversation"),
                "error": .object(["message": .string("provider unavailable")]),
            ])
        ).typed())
        precondition(failureStore.chat.draft == "Preserve this")
        precondition(failureStore.pendingAssistantTurnSubmissionID == nil)
        precondition(failureStore.pendingSubmittedDrafts.isEmpty)
        precondition(failureStore.turnTelemetry == nil)
        await failureStore.close()

        let canceledTelemetryStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                chat: ChatState(
                    conversationID: "canceled-telemetry-conversation",
                    activeTurnID: "turn-1"
                )
            )),
            documentURL: nil,
            runtime: CapturedBriefRuntime()
        )
        canceledTelemetryStore.turnTelemetry = TurnTelemetry(
            phase: .building,
            inputTokens: 8,
            outputTokens: 2,
            additionalCostUSD: nil,
            completedSteps: 1,
            totalSteps: 3,
            beganAt: .now,
            recordedElapsedSeconds: nil,
            outcome: nil,
            reportedCostUSD: 0.02
        )
        await canceledTelemetryStore.apply(frame(
            workspaceID: canceledTelemetryStore.id,
            type: "canceled",
            sequence: 1,
            data: .object(["server_may_continue": .bool(false)])
        ))
        precondition(canceledTelemetryStore.turnTelemetry == nil)
        precondition(canceledTelemetryStore.chat.activeTurnID == nil)
        await canceledTelemetryStore.close()

        let canceledStartStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                draftBrief: "Keep this canceled draft",
                chat: ChatState(draft: "Keep this canceled draft")
            )),
            documentURL: nil,
            runtime: CapturedBriefRuntime()
        )
        canceledStartStore.runtimeConnection = .ready(appOwned: false)
        let canceledSubmissionID = "pending-canceled-submission"
        canceledStartStore.pendingAssistantTurnSubmissionID = canceledSubmissionID
        canceledStartStore.pendingAssistantSubmissionIDs = [canceledSubmissionID]
        canceledStartStore.pendingSubmittedDrafts[canceledSubmissionID] = SubmittedDraft(
            brief: "Keep this canceled draft",
            startingPoint: .general,
            attachmentIDs: [],
            archivedAttachments: [],
            placeholderVersionID: "canceled-placeholder",
            clearForgeOnAcceptance: true,
            parentRunID: nil,
            parentGeneration: nil
        )
        await canceledStartStore.stopWatching()
        precondition(canceledStartStore.pendingAssistantTurnSubmissionID == nil)
        precondition(canceledStartStore.pendingAssistantSubmissionIDs.isEmpty)
        precondition(canceledStartStore.pendingSubmittedDrafts.isEmpty)
        precondition(canceledStartStore.chat.draft == "Keep this canceled draft")
        precondition(canceledStartStore.chat.cancellation == .serverMayContinue)
        await canceledStartStore.close()
    }

    @MainActor
    private static func exerciseHistoryPreviewFixtures() async {
        let names = [
            "history-sheet",
            "history-local-only",
            "history-diverged-remote",
            "history-operation-cancellation",
            "history-auth-unavailable",
            "history-object-format-mismatch",
            "history-clean-compare",
            "history-merge-conflict",
            "history-restore-regeneration",
            "history-offline-error",
        ]
        for name in names {
            let manifest = Goal9Fixture.manifest(named: name)
            precondition(manifest.mode == .advanced)
            precondition(manifest.versions.count == 1)
            precondition(manifest.versions[0].runID == HistoryPreviewFixtures.runID.rawValue)
            precondition(manifest.versions[0].history?.status == "recorded")
            precondition(
                manifest.versions[0].history?.branch
                    == HistoryPreviewFixtures.manifestBranch
            )
            precondition(
                manifest.versions[0].history?.commitOID
                    == HistoryPreviewFixtures.manifestCommitOID
            )
        }

        let emptyManifest = Goal9Fixture.manifest(named: "history-empty")
        precondition(emptyManifest.versions.isEmpty)
        let workspaceID = HistoryWorkspaceID("fixture-workspace")!
        let empty = HistoryPreviewFixtures.state(
            workspaceID: workspaceID,
            named: "history-empty"
        )
        precondition(empty.runID == nil)
        precondition(empty.overview == .idle)

        let local = HistoryPreviewFixtures.state(
            workspaceID: workspaceID,
            named: "history-local-only"
        )
        precondition(local.runID == HistoryPreviewFixtures.runID)
        guard case let .loaded(overview) = local.overview,
              case let .loaded(branches) = local.branches,
              case let .loaded(log) = local.log,
              case let .loaded(commit) = local.commit,
              case let .loaded(remotes) = local.remotes
        else {
            preconditionFailure("local history fixture did not load typed state")
        }
        precondition(overview.identity == local.repositoryIdentity)
        precondition(overview.activeCommit == commit.commit)
        precondition(branches.branches.count == 2)
        precondition(log.commits.count == 2)
        precondition(remotes.remotes.isEmpty)

        let diverged = HistoryPreviewFixtures.state(
            workspaceID: workspaceID,
            named: "history-diverged-remote"
        )
        guard case let .loaded(divergedBranches) = diverged.remoteBranches,
              case let .loaded(divergedRemotes) = diverged.remotes
        else {
            preconditionFailure("diverged history fixture did not load remote state")
        }
        precondition(divergedBranches.branches.first?.state == .diverged)
        precondition(divergedBranches.branches.first?.ahead == 2)
        precondition(divergedBranches.branches.first?.behind == 1)
        precondition(divergedRemotes.remotes.first?.capability == "available")
        precondition(
            diverged.selection == .remoteBranch(
                remote: HistoryRemoteName("origin")!,
                branch: HistoryBranchName("main")!
            )
        )

        let cancelling = HistoryPreviewFixtures.state(
            workspaceID: workspaceID,
            named: "history-operation-cancellation"
        )
        guard case let .loaded(operationList) = cancelling.operations,
              let operation = operationList.operations.first,
              case let .loaded(cancellingRemotes) = cancelling.remotes,
              let lastAttempt = cancellingRemotes.remotes.first?.lastAttempt
        else {
            preconditionFailure("operation fixture did not load a durable operation")
        }
        precondition(operation.state == .running && operation.cancelRequested)
        precondition(lastAttempt.operationID != operation.id)
        precondition(cancelling.cancellationTruth[operation.id] == .requested)
        precondition(cancelling.selection == .operations)

        let authentication = HistoryPreviewFixtures.state(
            workspaceID: workspaceID,
            named: "history-auth-unavailable"
        )
        guard case let .loaded(authenticationRemotes) = authentication.remotes,
              case let .failed(authenticationError) = authentication.remoteBranches
        else {
            preconditionFailure("authentication fixture did not preserve capability truth")
        }
        precondition(authenticationRemotes.remotes.first?.capability == "authentication_required")
        precondition(authenticationError.code == .authenticationRequired)
        precondition(
            authentication.selection == .remoteBranch(
                remote: HistoryRemoteName("origin")!,
                branch: HistoryBranchName("main")!
            )
        )

        let mismatch = HistoryPreviewFixtures.state(
            workspaceID: workspaceID,
            named: "history-object-format-mismatch"
        )
        guard case let .loaded(mismatchRemotes) = mismatch.remotes,
              case let .failed(mismatchError) = mismatch.remoteBranches
        else {
            preconditionFailure("object-format fixture did not preserve verification truth")
        }
        precondition(mismatchRemotes.remotes.first?.capability == "object_format_mismatch")
        precondition(mismatchError.code == .objectFormatMismatch)
        precondition(
            mismatch.selection == .remoteBranch(
                remote: HistoryRemoteName("origin")!,
                branch: HistoryBranchName("main")!
            )
        )

        let clean = HistoryPreviewFixtures.state(
            workspaceID: workspaceID,
            named: "history-clean-compare"
        )
        guard case let .loaded(comparison) = clean.comparison,
              case let .loaded(cleanPreview) = clean.mergePreview
        else {
            preconditionFailure("clean comparison fixture did not load comparison state")
        }
        precondition(comparison.authoredStateChanged)
        precondition(cleanPreview.clean && cleanPreview.conflicts.isEmpty)
        precondition(cleanPreview.requiresRegeneration)

        let conflict = HistoryPreviewFixtures.state(
            workspaceID: workspaceID,
            named: "history-merge-conflict"
        )
        guard case let .loaded(conflictPreview) = conflict.mergePreview else {
            preconditionFailure("conflict fixture did not load merge preview state")
        }
        precondition(!conflictPreview.clean && conflictPreview.conflicts.count == 1)
        precondition(conflictPreview.authoredStateSHA256 == nil)

        let restore = HistoryPreviewFixtures.state(
            workspaceID: workspaceID,
            named: "history-restore-regeneration"
        )
        guard case let .loaded(.restoreAccepted(acceptance)) = restore.mutation else {
            preconditionFailure("restore fixture did not load regeneration acceptance")
        }
        precondition(acceptance.requiresRegeneration)
        precondition(acceptance.restoredRunID == HistoryPreviewFixtures.restoredRunID)
        precondition(acceptance.restoredRunID != acceptance.sourceIdentity.runID)

        let offline = HistoryPreviewFixtures.state(
            workspaceID: workspaceID,
            named: "history-offline-error"
        )
        guard case let .failed(offlineError) = offline.overview else {
            preconditionFailure("offline fixture did not expose a truthful error")
        }
        precondition(offlineError.code == .remoteUnreachable && offlineError.isRetryable)

        for state in [diverged, authentication, mismatch] {
            guard case let .loaded(remoteList) = state.remotes,
                  let configuration = remoteList.remotes.first
            else {
                preconditionFailure("remote fixture is missing its redacted configuration")
            }
            precondition(!configuration.displayLocation.contains("://"))
            precondition(!configuration.displayLocation.contains("/Users/"))
        }

        let presentationStore = WorkspaceStore(
            document: LatticeProjectDocument(
                manifest: Goal9Fixture.manifest(named: "history-sheet")
            ),
            documentURL: nil,
            runtime: CapturedBriefRuntime()
        )
        HistoryPreviewFixtures.seed(presentationStore, named: "history-sheet")
        precondition(presentationStore.isHistoryWorkspacePresented)
        precondition(presentationStore.history.runID == HistoryPreviewFixtures.runID)
        await presentationStore.close()
    }

    @MainActor
    private static func exerciseCapturedBriefAssistantSend() async {
        let request = "Design a compact bracket with two M4 mounting holes."
        for mode in [WorkspaceMode.autopilot, WorkspaceMode.advanced] {
            let runtime = CapturedBriefRuntime()
            let store = WorkspaceStore(
                document: LatticeProjectDocument(manifest: ProjectManifest(
                    draftBrief: request,
                    mode: mode,
                    modeChoice: .complete(mode),
                    chat: ChatState(draft: request, conversationID: "captured-brief-\(mode.rawValue)")
                )),
                documentURL: nil,
                runtime: runtime
            )
            store.runtimeConnection = .ready(appOwned: false)
            store.assistantAvailability = .ready(model: "fixture")

            await store.submitAssistantTurn()

            let commands = await runtime.assistantCommands()
            precondition(commands.count == 1)
            precondition(commands[0].payload["message"]?.stringValue == request)
            precondition(commands[0].payload["mode"]?.stringValue == "advanced")
            precondition(store.chat.draft == request)
            precondition(store.chat.messages.isEmpty)
            precondition(store.versions.isEmpty)
            let submissionID = commands[0].payload["idempotency_key"]!.stringValue!
            let submissionBeganAt = store.pendingAssistantTurnBeganAt
            precondition(submissionBeganAt != nil)
            precondition(store.turnTelemetry?.phase == .planning)
            precondition(store.turnTelemetry?.beganAt == submissionBeganAt)
            store.turnTelemetry = TurnTelemetry(
                phase: .failed,
                inputTokens: 99,
                outputTokens: 1,
                additionalCostUSD: nil,
                completedSteps: 1,
                totalSteps: 1,
                beganAt: nil,
                recordedElapsedSeconds: 3,
                outcome: "Stale terminal telemetry",
                reportedCostUSD: 0.99
            )
            await store.apply(RawBridgeEventEnvelope(
                version: 3,
                workspaceID: store.id,
                requestID: "assistant-admitted",
                type: "assistant_turn_admitted",
                payload: .object([
                    "submission_id": .string(submissionID),
                    "conversation_id": .string("captured-brief-\(mode.rawValue)"),
                    "turn_id": .string("captured-turn-\(mode.rawValue)"),
                ])
            ).typed())
            precondition(store.chat.draft.isEmpty)
            precondition(store.chat.messages.count == 1)
            precondition(store.chat.messages[0].role == .user)
            precondition(store.versions.isEmpty)
            precondition(store.turnTelemetry?.phase == .planning)
            precondition(store.turnTelemetry?.beganAt == submissionBeganAt)
            precondition(store.turnTelemetry?.recordedElapsedSeconds == nil)
            precondition(store.turnTelemetry?.outcome == nil)
            precondition(store.turnTelemetry?.costUSD == nil)
            precondition(store.pendingAssistantTurnBeganAt == nil)
            var longTurnTelemetry = store.turnTelemetry!
            longTurnTelemetry.beganAt = Date.now.addingTimeInterval(-89.25)
            store.turnTelemetry = longTurnTelemetry
            await store.apply(frame(
                workspaceID: store.id,
                turnID: "captured-turn-\(mode.rawValue)",
                type: "completed",
                sequence: 1
            ))
            let elapsed = store.turnTelemetry?.recordedElapsedSeconds ?? 0
            precondition(elapsed >= 89.25 && elapsed < 95)
            await store.close()
        }

        let failingRuntime = CapturedBriefRuntime(failAssistantStart: true)
        let failingStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                draftBrief: request,
                mode: .autopilot,
                modeChoice: .complete(.autopilot),
                chat: ChatState(draft: request, conversationID: "captured-brief-failure")
            )),
            documentURL: nil,
            runtime: failingRuntime
        )
        failingStore.runtimeConnection = .ready(appOwned: false)
        failingStore.assistantAvailability = .ready(model: "fixture")
        await failingStore.submitAssistantTurn()
        let failedCommands = await failingRuntime.assistantCommands()
        precondition(failedCommands.count == 1)
        precondition(failingStore.chat.draft == request)
        precondition(failingStore.draftBrief == request)
        precondition(failingStore.chat.messages.isEmpty)
        precondition(failingStore.versions.isEmpty)
        precondition(failingStore.pendingAssistantTurnBeganAt == nil)
        await failingStore.close()
    }

    @MainActor
    private static func exerciseRunlessAdmissionReopen() async {
        let request = "Create a replay-safe assistant bracket."
        let initialRuntime = CapturedBriefRuntime()
        let initialStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                draftBrief: request,
                mode: .autopilot,
                modeChoice: .complete(.autopilot),
                chat: ChatState(draft: request, conversationID: "runless-conversation")
            )),
            documentURL: nil,
            runtime: initialRuntime
        )
        initialStore.runtimeConnection = .ready(appOwned: false)
        initialStore.assistantAvailability = .ready(model: "fixture")
        await initialStore.submitAssistantTurn()
        let commands = await initialRuntime.assistantCommands()
        precondition(commands.count == 1)
        let submissionID = commands[0].payload["idempotency_key"]!.stringValue!
        await initialStore.apply(RawBridgeEventEnvelope(
            version: 3,
            workspaceID: initialStore.id,
            requestID: "runless-admission",
            type: "assistant_turn_admitted",
            payload: .object([
                "submission_id": .string(submissionID),
                "conversation_id": .string("runless-conversation"),
                "turn_id": .string("turn-1"),
            ])
        ).typed())
        precondition(initialStore.versions.isEmpty)
        precondition(initialStore.chat.assistantAdmission?.submissionID == submissionID)
        let admittedManifest = try! JSONDecoder().decode(
            ProjectManifest.self,
            from: JSONEncoder().encode(initialStore.document.manifest)
        )
        await initialStore.close()

        let STL = Data(
            """
            solid reopened-assistant
              facet normal 0 0 1
                outer loop
                  vertex 0 0 0
                  vertex 1 0 0
                  vertex 0 1 0
                endloop
              endfacet
            endsolid reopened-assistant
            """.utf8
        )
        let digest = AttachmentPolicy.sha256(STL)
        let replayRuntime = CapturedBriefRuntime(transfers: [71: STL])
        let reopenedStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: admittedManifest),
            documentURL: nil,
            runtime: replayRuntime
        )
        precondition(reopenedStore.activeAssistantSubmissionID == submissionID)
        precondition(reopenedStore.pendingSubmittedDrafts[submissionID]?.brief == request)
        precondition(reopenedStore.versions.isEmpty)
        await reopenedStore.apply(frame(
            workspaceID: reopenedStore.id,
            type: "accepted",
            sequence: 1
        ))
        await reopenedStore.apply(frame(
            workspaceID: reopenedStore.id,
            type: "artifact_ready",
            sequence: 2,
            data: .object([
                "artifact_id": .string("reopened-artifact"),
                "kind": .string("stl"),
                "media_type": .string("model/stl"),
                "sha256": .string(digest),
                "size_bytes": .unsignedInteger(UInt64(STL.count)),
                "generation": .string("reopened-generation"),
                "transfer_id": .unsignedInteger(71),
                "byte_count": .unsignedInteger(UInt64(STL.count)),
            ])
        ))
        precondition(reopenedStore.versions.count == 1)
        precondition(reopenedStore.versions[0].submissionID == submissionID)
        precondition(reopenedStore.versions[0].artifacts.first?.id == "reopened-artifact")
        precondition(reopenedStore.versions[0].artifacts.first?.sha256 == digest)
        precondition(reopenedStore.viewport.hasGeometry)
        precondition(reopenedStore.hasUsableArtifact)
        precondition(reopenedStore.chat.assistantAdmission?.submissionID == submissionID)
        await reopenedStore.apply(RawBridgeEventEnvelope(
            version: 3,
            workspaceID: reopenedStore.id,
            requestID: "runless-final-status",
            type: "assistant_turn_status",
            payload: .object([
                "turn_id": .string("turn-1"),
                "sequence": .unsignedInteger(3),
                "phase": .string("verifying"),
                "completed_steps": .unsignedInteger(1),
                "total_steps": .unsignedInteger(1),
                "cost_usd": .number(0.031),
            ])
        ).typed())
        precondition(reopenedStore.turnTelemetry?.phase == .verifying)
        await reopenedStore.apply(frame(
            workspaceID: reopenedStore.id,
            type: "validation",
            sequence: 4,
            data: .object(["verification_report": passingVerificationReport()])
        ))
        precondition(reopenedStore.versions[0].passed == true)
        await reopenedStore.apply(frame(
            workspaceID: reopenedStore.id,
            type: "completed",
            sequence: 5,
            data: .object(["message": .string("Verified geometry is ready.")])
        ))
        precondition(reopenedStore.versions[0].state == .finished)
        precondition(StatusPresentation.version(reopenedStore.versions[0]).title == "Verification ledger")
        precondition(reopenedStore.chat.activeTurnID == nil)
        precondition(reopenedStore.chat.assistantAdmission == nil)
        precondition(reopenedStore.turnTelemetry?.phase == .done)
        precondition(reopenedStore.turnTelemetry?.costUSD == 0.031)
        precondition(reopenedStore.turnTelemetry?.outcome == "Turn completed")

        let completedManifest = try! JSONDecoder().decode(
            ProjectManifest.self,
            from: JSONEncoder().encode(reopenedStore.document.manifest)
        )
        await reopenedStore.close()
        let completedStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: completedManifest),
            documentURL: nil,
            runtime: CapturedBriefRuntime()
        )
        precondition(completedStore.versions.count == 1)
        precondition(completedStore.versions[0].state == .finished)
        precondition(completedStore.versions[0].artifacts.first?.id == "reopened-artifact")
        precondition(completedStore.versions[0].artifacts.first?.sha256 == digest)
        await completedStore.selectionDidChange(
            expectedSelection: completedStore.selection,
            generation: completedStore.selectionGeneration,
            requestRemoteDetails: false,
            revealInspector: false
        )
        precondition(completedStore.viewport.hasGeometry)
        precondition(completedStore.viewport.modelIdentity == completedStore.versions[0].id)
        await completedStore.close()
    }

    @MainActor
    private static func exerciseAssistantFrames() async {
        let hash = String(repeating: "a", count: 64)
        let manifest = ProjectManifest(
            attachments: [AttachmentReference(
                id: "assistant-attachment",
                displayName: "notes.txt",
                contentTypeIdentifier: "public.plain-text",
                bookmarkData: Data(),
                byteCount: 5,
                sha256: hash
            )],
            mode: .autopilot,
            modeChoice: .complete(.autopilot),
            chat: ChatState(conversationID: "conversation", activeTurnID: "turn-1")
        )
        let store = WorkspaceStore(
            document: LatticeProjectDocument(manifest: manifest),
            documentURL: nil
        )
        await store.apply(frame(workspaceID: store.id, type: "accepted", sequence: 1))
        await store.apply(frame(
            workspaceID: store.id,
            type: "planning",
            sequence: 3,
            data: .object(["delta": .string("fresh")])
        ))
        await store.apply(frame(
            workspaceID: store.id,
            type: "planning",
            sequence: 2,
            data: .object(["delta": .string(" stale")])
        ))
        precondition(store.chat.messages.last?.text == "fresh")
        await store.apply(frame(
            workspaceID: store.id,
            type: "search_started",
            sequence: 4,
            data: .object(["query": .string("M4 clearance")])
        ))
        precondition(store.chat.searchPermission.queryDisclosure == "M4 clearance")
        await store.apply(frame(
            workspaceID: store.id,
            type: "citation",
            sequence: 5,
            data: .object([
                "citation": .object([
                    "title": .string("Specification"),
                    "canonical_url": .string("https://example.org/spec"),
                    "domain": .string("example.org"),
                    "claim": .string("Clearance is bounded"),
                    "trust": .string("untrusted"),
                    "has_conflict": .bool(true),
                ])
            ])
        ))
        precondition(store.chat.messages.last?.citations.first?.url?.scheme == "https")
        precondition(store.chat.messages.last?.citations.first?.verificationState == .retrievedUnverified)
        precondition(store.chat.messages.last?.citations.first?.hasConflict == true)
        await store.apply(RawBridgeEventEnvelope(
            version: 2,
            workspaceID: store.id,
            requestID: "attachment",
            type: "assistant_attachment_state",
            payload: .object([
                "attachment_id": .string(hash),
                "display_name": .string("notes.txt"),
                "state": .string("ready"),
                "progress": .number(1),
                "error": .null,
            ])
        ).typed())
        precondition(store.attachments[0].transferState == .ready)
        await store.apply(frame(
            workspaceID: store.id,
            type: "artifact_ready",
            sequence: 6,
            data: .object([
                "artifact_ids": .array([.string("legacy-reference")]),
                "generation": .string("legacy-generation"),
            ])
        ))
        precondition(store.chat.artifacts.last?.id == "generated-artifact-6")
        precondition(store.chat.artifacts.last?.status == "unavailable")
        precondition(store.chat.artifacts.last?.resultTruth == "unverified")
        await store.apply(frame(
            workspaceID: store.id,
            type: "completed",
            sequence: 7,
            data: .object(["message": .string("Done.")])
        ))
        precondition(store.chat.activeTurnID == nil)
        precondition(store.chat.messages.last?.isStreaming == false)
        precondition(store.chat.messages.last?.text == "freshDone.")
        let terminalMessageCount = store.chat.messages.count
        let terminalSequence = store.chat.lastEventSequence
        await store.apply(frame(workspaceID: store.id, type: "accepted", sequence: 8))
        precondition(store.chat.activeTurnID == nil)
        precondition(store.chat.lastEventSequence == terminalSequence)
        precondition(store.chat.messages.count == terminalMessageCount)
        store.chat.activeTurnID = "new-turn"
        store.chat.lastEventSequence = 0
        await store.apply(frame(workspaceID: store.id, type: "accepted", sequence: 9))
        precondition(store.chat.activeTurnID == "new-turn")
        precondition(store.chat.lastEventSequence == 0)
        precondition(store.chat.messages.count == terminalMessageCount)
        precondition(ChatCitation(
            title: "Unsafe",
            domain: "local",
            url: URL(string: "http://127.0.0.1/private")
        ).url == nil)
        precondition(ChatCitation(
            title: "Private HTTPS",
            domain: "loopback",
            url: URL(string: "https://127.0.0.1/private")
        ).url == nil)
        precondition(ChatCitation(
            title: "Private host",
            domain: "localhost",
            url: URL(string: "https://service.local/private")
        ).url == nil)
        let malformed = RawBridgeEventEnvelope(
            version: 2,
            workspaceID: store.id,
            requestID: "malformed",
            type: "assistant_frame",
            payload: .object(["frame": .object(["protocol_version": .integer(1)])])
        ).typed()
        if case .diagnostic = malformed.event {
            // Expected: malformed assistant frames remain diagnostics only.
        } else {
            preconditionFailure("Malformed assistant frame escaped diagnostic handling")
        }

        let failures = [
            ("transport", "transport error", "offline"),
            ("timeout", "request timed out", "timed out"),
            ("rejected", "server rejected request with HTTP 429", "rate-limited"),
            ("validation", "research provider is not configured", "no provider is configured"),
        ]
        for (category, detail, expected) in failures {
            let routed = RawBridgeEventEnvelope(
                version: 2,
                workspaceID: store.id,
                requestID: "failure-\(category)",
                type: "assistant_unavailable",
                payload: .object([
                    "turn_id": .string("conversation"),
                    "error": .object([
                        "category": .string(category),
                        "message": .string(detail),
                    ]),
                ])
            ).typed()
            guard case let .assistant(.failed(_, _, message, _)) = routed.event else {
                preconditionFailure("Assistant failure did not decode")
            }
            precondition(message.lowercased().contains(expected))
        }
        await store.close()
    }

    @MainActor
    private static func exerciseAssistantSearchEvents() async {
        let store = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                chat: ChatState(
                    conversationID: "search-events-conversation",
                    activeTurnID: "turn-1"
                )
            )),
            documentURL: nil,
            runtime: CapturedBriefRuntime()
        )
        await store.apply(frame(workspaceID: store.id, type: "accepted", sequence: 1))
        await store.apply(frame(
            workspaceID: store.id,
            type: "search_progress",
            sequence: 2,
            data: .object(["message": .string("Reviewed 2 of 4 governed sources")])
        ))
        precondition(store.chat.activities.last?.title == "Reviewed 2 of 4 governed sources")
        precondition(store.chat.messages.last?.role == .status)

        let oversizedError = "Search provider failed safely: " + String(repeating: "x", count: 2_100)
        await store.apply(frame(
            workspaceID: store.id,
            type: "search_error",
            sequence: 3,
            data: .object(["message": .string(oversizedError)])
        ))
        precondition(store.chat.activeTurnID == "turn-1")
        precondition(store.chat.searchPermission.state == "error")
        let boundedError = store.chat.searchPermission.queryDisclosure
        precondition(boundedError?.hasPrefix("Search provider failed safely") == true)
        precondition((boundedError?.count ?? 0) <= 2_000)

        let activityCount = store.chat.activities.count
        await store.apply(frame(
            workspaceID: store.id,
            type: "search_progress",
            sequence: 3,
            data: .object(["message": .string("duplicate")])
        ))
        await store.apply(frame(
            workspaceID: store.id,
            type: "search_progress",
            sequence: 2,
            data: .object(["message": .string("stale")])
        ))
        precondition(store.chat.activities.count == activityCount)
        precondition(store.chat.searchPermission.queryDisclosure == boundedError)
        precondition(store.chat.lastEventSequence == 3)

        await store.apply(frame(
            workspaceID: store.id,
            type: "planning",
            sequence: 4,
            data: .object(["delta": .string("Continuing without web search.")])
        ))
        precondition(store.chat.activeTurnID == "turn-1")
        precondition(store.chat.lastEventSequence == 4)
        await store.apply(frame(workspaceID: store.id, type: "completed", sequence: 5))
        precondition(store.chat.activeTurnID == nil)
        await store.close()
    }

    @MainActor
    private static func exerciseAssistantArtifactReveal() async {
        let STL = Data(
            """
            solid assistant
              facet normal 0 0 1
                outer loop
                  vertex 0 0 0
                  vertex 1 0 0
                  vertex 0 1 0
                endloop
              endfacet
            endsolid assistant
            """.utf8
        )
        let digest = AttachmentPolicy.sha256(STL)
        let versionID = "assistant-version"
        let runtime = CapturedBriefRuntime(transfers: [41: STL])
        let store = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                versions: [VersionRecord(
                    id: versionID,
                    displayName: "Assistant result",
                    submissionID: "assistant-submission",
                    requestID: "assistant-request",
                    state: .submitting,
                    intent: "Make a bracket",
                    monitoring: true
                )],
                selection: .version(versionID),
                mode: .autopilot,
                modeChoice: .complete(.autopilot),
                chat: ChatState(
                    conversationID: "assistant-artifact-conversation",
                    activeTurnID: "turn-1"
                )
            )),
            documentURL: nil,
            runtime: runtime
        )
        await store.apply(frame(workspaceID: store.id, type: "accepted", sequence: 1))
        await store.apply(frame(
            workspaceID: store.id,
            type: "artifact_ready",
            sequence: 2,
            data: .object([
                "artifact_id": .string("artifact-stl"),
                "kind": .string("stl"),
                "media_type": .string("model/stl"),
                "sha256": .string(digest),
                "size_bytes": .unsignedInteger(UInt64(STL.count)),
                "generation": .string("generation-1"),
                "download_endpoint": .string("ignored-by-swift"),
                "transfer_id": .unsignedInteger(41),
                "byte_count": .unsignedInteger(UInt64(STL.count)),
            ])
        ))
        precondition(store.versions[0].artifacts.count == 1)
        precondition(store.versions[0].artifacts[0].id == "artifact-stl")
        precondition(store.versions[0].artifacts[0].availability == .cached)
        precondition(store.viewport.hasGeometry)
        precondition(store.viewport.modelIdentity == versionID)
        await store.apply(frame(
            workspaceID: store.id,
            type: "completed",
            sequence: 3,
            data: .object(["message": .string("Generated the bracket.")])
        ))
        precondition(store.versions[0].state == .finished)
        precondition(store.hasUsableArtifact)
        await store.close()

        let badVersionID = "assistant-bad-version"
        let badRuntime = CapturedBriefRuntime(transfers: [42: STL])
        let badStore = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                versions: [VersionRecord(
                    id: badVersionID,
                    displayName: "Bad assistant result",
                    submissionID: "assistant-bad-submission",
                    requestID: "assistant-bad-request",
                    state: .submitting,
                    intent: "Make a bracket",
                    monitoring: true
                )],
                selection: .version(badVersionID),
                mode: .autopilot,
                modeChoice: .complete(.autopilot),
                chat: ChatState(
                    conversationID: "assistant-bad-conversation",
                    activeTurnID: "turn-1"
                )
            )),
            documentURL: nil,
            runtime: badRuntime
        )
        await badStore.apply(frame(workspaceID: badStore.id, type: "accepted", sequence: 1))
        await badStore.apply(frame(
            workspaceID: badStore.id,
            type: "artifact_ready",
            sequence: 2,
            data: .object([
                "artifact_id": .string("artifact-stl"),
                "kind": .string("stl"),
                "media_type": .string("model/stl"),
                "sha256": .string(String(repeating: "0", count: 64)),
                "size_bytes": .unsignedInteger(UInt64(STL.count)),
                "generation": .string("generation-1"),
                "download_endpoint": .string("ignored-by-swift"),
                "transfer_id": .unsignedInteger(42),
                "byte_count": .unsignedInteger(UInt64(STL.count)),
            ])
        ))
        await badStore.apply(frame(
            workspaceID: badStore.id,
            type: "completed",
            sequence: 3
        ))
        precondition(badStore.versions[0].artifacts.isEmpty)
        precondition(!badStore.viewport.hasGeometry)
        precondition(badStore.versions[0].state == .missingGeometry)
        precondition(!badStore.hasUsableArtifact)
        await badStore.close()
    }

    @MainActor
    private static func exerciseAssistantTurnStatusArtifactFlow() async {
        let STEP = Data("ISO-10303-21; fixture STEP bytes ENDSEC; END-ISO-10303-21;".utf8)
        let STL = Data(
            """
            solid turn-status-assistant
              facet normal 0 0 1
                outer loop
                  vertex 0 0 0
                  vertex 1 0 0
                  vertex 0 1 0
                endloop
              endfacet
            endsolid turn-status-assistant
            """.utf8
        )
        let stepDigest = AttachmentPolicy.sha256(STEP)
        let digest = AttachmentPolicy.sha256(STL)
        let versionID = "turn-status-version"
        let runtime = CapturedBriefRuntime(transfers: [50: STEP, 51: STL])
        let store = WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                versions: [VersionRecord(
                    id: versionID,
                    displayName: "Turn status result",
                    submissionID: "turn-status-submission",
                    requestID: "turn-status-request",
                    state: .submitting,
                    intent: "Make a verified bracket",
                    monitoring: true
                )],
                selection: .version(versionID),
                mode: .autopilot,
                modeChoice: .complete(.autopilot),
                chat: ChatState(
                    conversationID: "turn-status-conversation",
                    activeTurnID: "turn-1"
                )
            )),
            documentURL: nil,
            runtime: runtime
        )

        await store.apply(frame(workspaceID: store.id, type: "accepted", sequence: 1))
        await store.apply(frame(
            workspaceID: store.id,
            type: "planning",
            sequence: 2,
            data: .object(["phase": .string("intake_recorded")])
        ))
        await store.apply(frame(
            workspaceID: store.id,
            type: "planning",
            sequence: 3,
            data: .object(["phase": .string("plan_created")])
        ))
        await store.apply(RawBridgeEventEnvelope(
            version: 3,
            workspaceID: store.id,
            requestID: "turn-status-4",
            type: "assistant_turn_status",
            payload: .object([
                "turn_id": .string("turn-1"),
                "sequence": .unsignedInteger(4),
                "phase": .string("building"),
                "completed_steps": .unsignedInteger(0),
                "total_steps": .unsignedInteger(1),
            ])
        ).typed())
        precondition(store.turnTelemetry?.phase == .building)
        precondition(store.turnTelemetry?.progress == 0)
        precondition(store.turnTelemetry?.costUSD == nil)

        await store.apply(frame(workspaceID: store.id, type: "tool_started", sequence: 5))
        await store.apply(frame(workspaceID: store.id, type: "tool_started", sequence: 6))
        await store.apply(frame(workspaceID: store.id, type: "tool_finished", sequence: 7))
        let authoritativeCost = 0.123_456
        await store.apply(RawBridgeEventEnvelope(
            version: 3,
            workspaceID: store.id,
            requestID: "turn-status-8",
            type: "assistant_turn_status",
            payload: .object([
                "turn_id": .string("turn-1"),
                "sequence": .unsignedInteger(8),
                "phase": .string("verifying"),
                "completed_steps": .unsignedInteger(1),
                "total_steps": .unsignedInteger(1),
                "cost_usd": .number(authoritativeCost),
                "model_usage": .array([
                    .object([
                        "model_id": .string("fixture-vision"),
                        "input_tokens": .unsignedInteger(10),
                        "output_tokens": .unsignedInteger(2),
                    ]),
                    .object([
                        "model_id": .string("fixture-reauthor"),
                        "input_tokens": .unsignedInteger(7),
                        "output_tokens": .unsignedInteger(3),
                    ]),
                ]),
            ])
        ).typed())
        precondition(store.turnTelemetry?.phase == .verifying)
        precondition(store.turnTelemetry?.progress == 1)
        precondition(store.turnTelemetry?.inputTokens == 17)
        precondition(store.turnTelemetry?.outputTokens == 5)
        precondition(store.turnTelemetry?.costUSD == authoritativeCost)

        await store.apply(frame(
            workspaceID: store.id,
            type: "artifact_ready",
            sequence: 9,
            data: .object([
                "artifact_id": .string("artifact-step"),
                "kind": .string("step"),
                "media_type": .string("model/step"),
                "sha256": .string(stepDigest),
                "size_bytes": .unsignedInteger(UInt64(STEP.count)),
                "generation": .string("generation-1"),
                "transfer_id": .unsignedInteger(50),
                "byte_count": .unsignedInteger(UInt64(STEP.count)),
            ])
        ))
        await store.apply(frame(
            workspaceID: store.id,
            type: "artifact_ready",
            sequence: 10,
            data: .object([
                "artifact_id": .string("artifact-stl"),
                "kind": .string("stl"),
                "media_type": .string("model/stl"),
                "sha256": .string(digest),
                "size_bytes": .unsignedInteger(UInt64(STL.count)),
                "generation": .string("generation-1"),
                "transfer_id": .unsignedInteger(51),
                "byte_count": .unsignedInteger(UInt64(STL.count)),
            ])
        ))
        await store.apply(frame(
            workspaceID: store.id,
            type: "artifact_ready",
            sequence: 11,
            data: .object([
                "artifact_ids": .array([.string("artifact-report")]),
                "generation": .string("generation-1"),
            ])
        ))
        precondition(store.viewport.hasGeometry)
        precondition(store.viewport.modelIdentity == versionID)
        precondition(store.versions[0].artifacts.contains {
            $0.id == "artifact-step"
                && $0.availability == .cached
                && $0.sha256 == stepDigest
        })
        precondition(store.versions[0].artifacts.contains {
            $0.id == "artifact-stl"
                && $0.availability == .cached
                && $0.sha256 == digest
        })
        let cachedSTEP = await ArtifactCache.shared.cachedURL(
            for: "\(versionID):artifact-step.step"
        )
        let cachedSTL = await ArtifactCache.shared.cachedURL(
            for: "\(versionID):artifact-stl.stl"
        )
        precondition(cachedSTEP != nil)
        precondition(cachedSTL != nil)

        await store.apply(frame(
            workspaceID: store.id,
            type: "failed",
            sequence: 12,
            data: .object([
                "code": .string("verification_not_run"),
                "message": .string("The required verification did not run."),
            ])
        ))
        precondition(store.chat.activeTurnID == nil)
        precondition(store.chat.lastEventSequence == 12)
        precondition(store.turnTelemetry?.phase == .failed)
        precondition(store.turnTelemetry?.costUSD == authoritativeCost)
        precondition(store.turnTelemetry?.outcome?.contains("verification did not run") == true)
        precondition(store.viewport.hasGeometry)
        precondition(store.notice == nil)
        await store.close()
    }

    private static func frame(
        workspaceID: String,
        turnID: String = "turn-1",
        type: String,
        sequence: UInt64,
        data: JSONValue = .object([:])
    ) -> RoutedBridgeEvent {
        RawBridgeEventEnvelope(
            version: 2,
            workspaceID: workspaceID,
            requestID: "frame-\(sequence)",
            type: "assistant_frame",
            payload: .object([
                "frame": .object([
                    "protocol_version": .integer(1),
                    "event_id": .string("\(turnID):\(sequence)"),
                    "turn_id": .string(turnID),
                    "sequence": .unsignedInteger(sequence),
                    "type": .string(type),
                    "created_at": .string("2026-07-15T00:00:00Z"),
                    "data": data,
                ])
            ])
        ).typed()
    }

    @MainActor
    private static func exerciseAssistantVerificationProjection() async {
        precondition(
            VerificationIdentifierFormatter.displayName(
                "hole-diameter-mm",
                units: "mm"
            ) == "Hole diameter (mm)"
        )
        precondition(
            VerificationIdentifierFormatter.displayName("radial_blade_pattern")
                == "Radial blade pattern"
        )
        precondition(
            VerificationIdentifierFormatter.displayName("m3-holes")
                == "M3 holes"
        )
        precondition(
            VerificationIdentifierFormatter.displayName("artifact-STL-id")
                == "Artifact STL ID"
        )
        let validReport = passingVerificationReport()
        let evidenceIDs: [String] = [
            "evd-artifact-integrity",
            "evd-radial-blade-pattern",
        ]
        let validationIDs: [String] = [
            "val-artifact-integrity",
            "val-radial-blade-pattern",
        ]
        let validData = JSONValue.object([
            "evidence_ids": .array(evidenceIDs.map(JSONValue.string)),
            "validation_ids": .array(validationIDs.map(JSONValue.string)),
            "verification_report": validReport,
        ])
        let decoded = frame(
            workspaceID: "verification-contract",
            type: "validation",
            sequence: 1,
            data: validData
        )
        guard case let .assistant(.validation(_, _, _, verificationReport)) = decoded.event,
              let verificationReport
        else {
            preconditionFailure("valid public verification report did not decode")
        }
        precondition(verificationReport.contractVersion == "lattice.cad-verification/2")
        precondition(verificationReport.evidenceIDs == evidenceIDs)
        precondition(verificationReport.validationIDs == validationIDs)
        precondition(verificationReport.geometryIntegrity == .verifiedCorrect)
        precondition(verificationReport.briefCoverage == .fullBrief)
        precondition(verificationReport.requirements.count == 4)
        let sweep = verificationReport.requirements.first {
            $0.assertionID == "sweep_magnitude"
        }
        precondition(sweep?.requirementID == "radial_blade_pattern")
        precondition(sweep?.status == .verifiedCorrect)
        precondition(sweep?.units == "deg")
        precondition(sweep?.tolerance == .number(2))
        precondition(sweep?.method == "opencascade_radial_section_tracking")
        precondition(sweep?.claimFromUserBrief == true)
        precondition(
            verificationReport.requirements.allSatisfy {
                $0.status == .verifiedCorrect
            }
        )
        let briefRequirementIDs: Set<String> = Set(
            verificationReport.requirements
                .filter(\.claimFromUserBrief)
                .map(\.requirementID)
        )
        precondition(briefRequirementIDs == Set(["radial_blade_pattern"]))
        precondition(
            verificationReport.requirements.contains {
                $0.requirementID == "artifact_integrity"
                    && !$0.claimFromUserBrief
            }
        )

        let passedStore = verificationStore()
        await passedStore.apply(frame(
            workspaceID: passedStore.id,
            type: "validation",
            sequence: 1,
            data: validData
        ))
        precondition(passedStore.versions[0].passed == true)
        precondition(passedStore.versions[0].verification?.requirements.count == 4)
        precondition(
            passedStore.versions[0].verification?.reportedEvidenceIDs == evidenceIDs
        )
        precondition(
            passedStore.versions[0].verification?.reportedValidationIDs == validationIDs
        )
        assertVerificationRendering(
            verification: passedStore.versions[0].verification,
            expectedPassed: true,
            expectedBadgeTitle: "Verification ledger",
            expectedBadgeSymbol: "list.bullet.rectangle",
            expectedBadgeVoiceOverLabel: "Verification ledger",
            expectedSurfaceState: .passed,
            expectedSurfaceTitle: "Passed against your full brief",
            expectedSurfaceSymbol: "checkmark.seal.fill",
            expectedSurfaceVoiceOverLabel: "Verification status: Passed against your full brief"
        )
        precondition(passedStore.chat.lastEventSequence == 1)
        await passedStore.close()

        let nativeEvidenceIDs: [String] = ["evd-overall-envelope", "evd-hole-diameter"]
        let nativeValidationIDs: [String] = ["val-overall-envelope", "val-hole-diameter"]
        let nativeEvidenceStore = verificationStore()
        await nativeEvidenceStore.apply(frame(
            workspaceID: nativeEvidenceStore.id,
            type: "validation",
            sequence: 1,
            data: .object([
                "evidence_ids": .array(nativeEvidenceIDs.map(JSONValue.string)),
                "validation_ids": .array(nativeValidationIDs.map(JSONValue.string)),
                "verification_report": nativeFullPlanEvidenceReport(),
            ])
        ))
        guard let nativeVerification = nativeEvidenceStore.versions[0].verification
        else {
            preconditionFailure("native full-plan v2 evidence did not project")
        }
        precondition(nativeVerification.briefCoverage == .fullBrief)
        precondition(nativeVerification.geometryIntegrity == .verifiedCorrect)
        precondition(nativeVerification.passed == true)
        precondition(nativeVerification.reportedEvidenceIDs == nativeEvidenceIDs)
        precondition(nativeVerification.reportedValidationIDs == nativeValidationIDs)
        precondition(nativeVerification.requirements.count == 3)
        let integrity = nativeVerification.requirements.first {
            $0.requirementID == "artifact_integrity"
        }
        precondition(integrity?.status == .verifiedCorrect)
        precondition(integrity?.claimFromUserBrief == false)
        let envelope = nativeVerification.requirements.first {
            $0.requirementID == "overall_envelope"
        }
        precondition(envelope?.expected == .object([
            "size_mm": .array([.number(40), .number(30), .number(5)]),
        ]))
        precondition(envelope?.actual == .object([
            "x_mm": .number(40),
            "y_mm": .number(30),
            "z_mm": .number(5),
        ]))
        precondition(envelope?.units == "mm")
        precondition(envelope?.method == "opencascade_bounding_box")
        let holes = nativeVerification.requirements.first {
            $0.requirementID == "hole_diameter"
        }
        precondition(holes?.expected == .object([
            "diameter_mm": .number(4),
            "minimum_count": .integer(4),
        ]))
        precondition(holes?.actual == .object([
            "count": .integer(4),
            "diameters_mm": .array([
                .number(4), .number(4), .number(4), .number(4),
            ]),
        ]))
        precondition(holes?.units == "mm")
        precondition(
            holes?.method == "opencascade_cylindrical_face_measurement"
        )
        assertVerificationRendering(
            verification: nativeVerification,
            expectedPassed: true,
            expectedBadgeTitle: "Verification ledger",
            expectedBadgeSymbol: "list.bullet.rectangle",
            expectedBadgeVoiceOverLabel: "Verification ledger",
            expectedSurfaceState: .passed,
            expectedSurfaceTitle: "Passed against your full brief",
            expectedSurfaceSymbol: "checkmark.seal.fill",
            expectedSurfaceVoiceOverLabel: "Verification status: Passed against your full brief"
        )
        await nativeEvidenceStore.close()

        let legacyStore = verificationStore()
        await legacyStore.apply(frame(
            workspaceID: legacyStore.id,
            type: "validation",
            sequence: 1,
            data: .object(["verification_report": legacyPassingVerificationReport()])
        ))
        precondition(legacyStore.versions[0].passed == nil)
        precondition(
            legacyStore.versions[0].verification?.briefCoverage
                == .notCheckedAgainstFullBrief
        )
        precondition(legacyStore.versions[0].verification?.geometryIntegrity == .verifiedCorrect)
        await legacyStore.close()

        var structuralOnly = legacyPassingVerificationReport().objectValue!
        structuralOnly["contract_version"] = .string("lattice.cad-verification/2")
        guard let structuralProjection = VerificationReportProjection(.object(structuralOnly))
        else {
            preconditionFailure("structural-only v2 report did not project")
        }
        precondition(structuralProjection.briefCoverage == .notCheckedAgainstFullBrief)
        precondition(structuralProjection.versionRecord.passed == nil)
        let structuralBriefRequirementIDs: Set<String> = Set(
            structuralProjection.requirements
                .filter(\.claimFromUserBrief)
                .map(\.requirementID)
        )
        precondition(structuralBriefRequirementIDs.isEmpty)
        precondition(
            structuralProjection.requirements.allSatisfy {
                !$0.claimFromUserBrief
            }
        )
        assertVerificationRendering(
            verification: structuralProjection.versionRecord,
            expectedPassed: nil,
            expectedBadgeTitle: "Verification ledger",
            expectedBadgeSymbol: "list.bullet.rectangle",
            expectedBadgeVoiceOverLabel: "Verification ledger",
            expectedSurfaceState: .notFullyChecked,
            expectedSurfaceTitle: "Not checked against your full brief",
            expectedSurfaceSymbol: "circle.dashed",
            expectedSurfaceVoiceOverLabel: "Verification status: Not checked against your full brief"
        )

        var unavailableReport = validReport.objectValue!
        unavailableReport["status"] = .string("fail")
        unavailableReport["missing_or_failed"] = .array([
            .string("check:radial_blade_pattern:not_verifiable"),
        ])
        var unavailableChecks = unavailableReport["measured_checks"]!.arrayValue!
        var unavailablePattern = unavailableChecks[1].objectValue!
        unavailablePattern["status"] = .string("not_verifiable")
        var unavailableActual = unavailablePattern["actual"]!.objectValue!
        var unavailableAssertions = unavailableActual["assertions"]!.objectValue!
        var unavailableSense = unavailableAssertions["rotation_sense"]!.objectValue!
        unavailableSense["status"] = .string("not_verifiable")
        unavailableAssertions["rotation_sense"] = .object(unavailableSense)
        unavailableActual["assertions"] = .object(unavailableAssertions)
        unavailablePattern["actual"] = .object(unavailableActual)
        unavailableChecks[1] = .object(unavailablePattern)
        unavailableReport["measured_checks"] = .array(unavailableChecks)
        let unavailableProjection = VerificationReportProjection(.object(unavailableReport))
        precondition(unavailableProjection?.versionRecord.passed == nil)
        precondition(unavailableProjection?.requirements.contains {
            $0.assertionID == "rotation_sense" && $0.status == .notVerifiable
        } == true)

        var unattemptedReport = validReport.objectValue!
        unattemptedReport["status"] = .string("fail")
        unattemptedReport["missing_or_failed"] = .array([
            .string("check:radial_blade_pattern:not_attempted"),
        ])
        var unattemptedChecks = unattemptedReport["measured_checks"]!.arrayValue!
        var unattemptedPattern = unattemptedChecks[1].objectValue!
        unattemptedPattern["status"] = .string("not_attempted")
        unattemptedPattern["actual"] = .object([:])
        unattemptedPattern["method"] = .string("")
        unattemptedChecks[1] = .object(unattemptedPattern)
        unattemptedReport["measured_checks"] = .array(unattemptedChecks)
        guard let unattemptedProjection = VerificationReportProjection(
            .object(unattemptedReport)
        ) else {
            preconditionFailure("not-attempted v2 report did not project")
        }
        precondition(unattemptedProjection.versionRecord.passed == nil)
        let notAttemptedRequirements: [RequirementVerificationRecord] =
            unattemptedProjection.requirements.filter { $0.status == .notAttempted }
        precondition(notAttemptedRequirements.count == 1)
        precondition(
            notAttemptedRequirements[0].requirementID == "radial_blade_pattern"
        )
        assertVerificationRendering(
            verification: unattemptedProjection.versionRecord,
            expectedPassed: nil,
            expectedBadgeTitle: "Verification ledger",
            expectedBadgeSymbol: "list.bullet.rectangle",
            expectedBadgeVoiceOverLabel: "Verification ledger",
            expectedSurfaceState: .notFullyChecked,
            expectedSurfaceTitle: "Not checked against your full brief",
            expectedSurfaceSymbol: "circle.dashed",
            expectedSurfaceVoiceOverLabel: "Verification status: Not checked against your full brief"
        )

        var wrongReport = validReport.objectValue!
        wrongReport["status"] = .string("fail")
        wrongReport["missing_or_failed"] = .array([
            .string("check:radial_blade_pattern:verified_wrong"),
        ])
        var wrongChecks = wrongReport["measured_checks"]!.arrayValue!
        var wrongPattern = wrongChecks[1].objectValue!
        wrongPattern["status"] = .string("verified_wrong")
        var wrongActual = wrongPattern["actual"]!.objectValue!
        var wrongAssertions = wrongActual["assertions"]!.objectValue!
        var wrongCount = wrongAssertions["blade_count"]!.objectValue!
        wrongCount["status"] = .string("verified_wrong")
        wrongAssertions["blade_count"] = .object(wrongCount)
        wrongActual["assertions"] = .object(wrongAssertions)
        wrongPattern["actual"] = .object(wrongActual)
        wrongChecks[1] = .object(wrongPattern)
        wrongReport["measured_checks"] = .array(wrongChecks)
        guard let wrongProjection = VerificationReportProjection(.object(wrongReport))
        else {
            preconditionFailure("verified-wrong v2 report did not project")
        }
        precondition(wrongProjection.versionRecord.passed == false)
        let wrongRequirements: [RequirementVerificationRecord] =
            wrongProjection.requirements.filter { $0.status == .verifiedWrong }
        precondition(wrongRequirements.count == 1)
        precondition(wrongRequirements[0].assertionID == "blade_count")
        assertVerificationRendering(
            verification: wrongProjection.versionRecord,
            expectedPassed: false,
            expectedBadgeTitle: "Verification ledger",
            expectedBadgeSymbol: "list.bullet.rectangle",
            expectedBadgeVoiceOverLabel: "Verification ledger",
            expectedSurfaceState: .failed,
            expectedSurfaceTitle: "Did not pass verification",
            expectedSurfaceSymbol: "xmark.octagon.fill",
            expectedSurfaceVoiceOverLabel: "Verification status: Did not pass verification"
        )

        let tieredFailure = VersionRecord(
            displayName: "Tiered measured failure",
            state: .finished,
            passed: false,
            tier: "mockup",
            intent: "Exercise failure precedence"
        )
        precondition(tieredFailure.passed == false, "tiered failure passed=\(String(describing: tieredFailure.passed))")
        precondition(versionVerificationVerdict(tieredFailure) == .failed)
        let tieredFailureBadge = StatusPresentation.version(tieredFailure)
        precondition(tieredFailureBadge.title == "MOCKUP — validation failed")
        precondition(tieredFailureBadge.symbolName == "xmark.octagon.fill")
        let tieredFailureSurface = VerificationSurfaceState(version: tieredFailure)
        precondition(tieredFailureSurface == .failedTier("MOCKUP"))
        precondition(tieredFailureSurface.title == "MOCKUP — validation failed")
        precondition(tieredFailureSurface.symbolName == "xmark.octagon.fill")

        var failingReport = validReport.objectValue!
        failingReport["status"] = .string("fail")
        precondition(
            VerificationReportProjection(.object(failingReport)) == nil,
            "independent pass recomputation accepted a false advertised status"
        )
        assertVerificationRendering(
            verification: nil,
            expectedPassed: nil,
            expectedBadgeTitle: "Not checked against full brief",
            expectedBadgeSymbol: "questionmark.diamond.fill",
            expectedBadgeVoiceOverLabel: "Not checked against full brief",
            expectedSurfaceState: .notFullyChecked,
            expectedSurfaceTitle: "Not checked against your full brief",
            expectedSurfaceSymbol: "circle.dashed",
            expectedSurfaceVoiceOverLabel: "Verification status: Not checked against your full brief"
        )
        var malformedReport = validReport.objectValue!
        malformedReport["rendered_views"] = .array(
            Array(malformedReport["rendered_views"]!.arrayValue!.dropLast())
        )
        for report in [nil, JSONValue.object(failingReport), JSONValue.object(malformedReport)] {
            let store = verificationStore()
            let data = report.map { ["verification_report": $0] } ?? [:]
            await store.apply(frame(
                workspaceID: store.id,
                type: "validation",
                sequence: 1,
                data: .object(data)
            ))
            precondition(store.versions[0].passed == nil)
            precondition(store.chat.lastEventSequence == 1)
            await store.close()
        }

        let staleStore = verificationStore(turnID: "current-turn")
        await staleStore.apply(frame(
            workspaceID: staleStore.id,
            turnID: "stale-turn",
            type: "validation",
            sequence: 1,
            data: .object(["verification_report": validReport])
        ))
        precondition(staleStore.versions[0].passed == nil)
        precondition(staleStore.chat.lastEventSequence == 0)
        await staleStore.close()

        let unboundStore = verificationStore(versionSubmissionID: "another-submission")
        await unboundStore.apply(frame(
            workspaceID: unboundStore.id,
            type: "validation",
            sequence: 1,
            data: .object(["verification_report": validReport])
        ))
        precondition(unboundStore.versions[0].passed == nil)
        precondition(unboundStore.chat.lastEventSequence == 1)
        await unboundStore.close()

        let mismatchedVersionStore = verificationStore(versionID: "another-version")
        await mismatchedVersionStore.apply(frame(
            workspaceID: mismatchedVersionStore.id,
            type: "validation",
            sequence: 1,
            data: .object(["verification_report": validReport])
        ))
        precondition(mismatchedVersionStore.versions[0].passed == nil)
        precondition(mismatchedVersionStore.chat.lastEventSequence == 1)
        await mismatchedVersionStore.close()
    }

    private static func assertVerificationRendering(
        verification: VersionVerificationRecord?,
        expectedPassed: Bool?,
        expectedBadgeTitle: String,
        expectedBadgeSymbol: String,
        expectedBadgeVoiceOverLabel: String,
        expectedSurfaceState: VerificationSurfaceState,
        expectedSurfaceTitle: String,
        expectedSurfaceSymbol: String,
        expectedSurfaceVoiceOverLabel: String
    ) {
        let version = VersionRecord(
            displayName: "Verification rendering fixture",
            state: .finished,
            passed: true,
            verification: verification,
            tier: expectedPassed == true ? "proven" : nil,
            intent: "Prove truthful verification rendering"
        )
        precondition(version.passed == expectedPassed)

        let badge = StatusPresentation.version(version)
        precondition(badge.title == expectedBadgeTitle)
        precondition(badge.symbolName == expectedBadgeSymbol)
        precondition(badge.voiceOverLabel == expectedBadgeVoiceOverLabel)

        let surface = VerificationSurfaceState(version: version)
        precondition(surface == expectedSurfaceState)
        precondition(surface.title == expectedSurfaceTitle)
        precondition(surface.symbolName == expectedSurfaceSymbol)
        precondition(surface.voiceOverLabel == expectedSurfaceVoiceOverLabel)
    }

    @MainActor
    private static func verificationStore(
        turnID: String = "turn-1",
        versionSubmissionID: String = "verification-submission",
        versionID: String = "verification-version"
    ) -> WorkspaceStore {
        let submissionID = "verification-submission"
        let admission = AssistantAdmissionBinding(
            submissionID: submissionID,
            brief: "Create a verified bracket",
            startingPoint: .general,
            attachmentIDs: [],
            archivedAttachments: [],
            placeholderVersionID: "verification-version",
            clearForgeOnAcceptance: false,
            parentRunID: nil,
            parentGeneration: nil
        )
        return WorkspaceStore(
            document: LatticeProjectDocument(manifest: ProjectManifest(
                versions: [VersionRecord(
                    id: versionID,
                    displayName: "Verified bracket",
                    submissionID: versionSubmissionID,
                    state: .accepted,
                    intent: "Create a verified bracket"
                )],
                chat: ChatState(
                    conversationID: "verification-conversation",
                    activeTurnID: turnID,
                    assistantAdmission: admission
                )
            )),
            documentURL: nil,
            runtime: CapturedBriefRuntime()
        )
    }

    private static func nativeFullPlanEvidenceReport() -> JSONValue {
        let base = verificationReportBase()
        let integrityCheck = JSONValue.object([
            "check_id": .string("artifact_integrity"),
            "tool_id": .string("artifact_integrity"),
            "status": .string("pass"),
            "expected": .object([
                "minimum_solid_count": .integer(1),
                "minimum_volume_mm3": .number(0),
                "require_valid": .bool(true),
                "require_watertight": .bool(true),
            ]),
            "actual": .object([
                "is_valid": .bool(true),
                "solid_count": .integer(1),
                "volume_mm3": .number(6_000),
                "watertight": .bool(true),
            ]),
            "method": .string("opencascade_brep_solid_integrity"),
            "message": .string("Solid integrity verified."),
            "failure_location_mm": .null,
        ])
        let envelopeCheck = JSONValue.object([
            "check_id": .string("overall_envelope"),
            "tool_id": .string("overall_envelope"),
            "status": .string("pass"),
            "expected": .object([
                "size_mm": .array([.number(40), .number(30), .number(5)]),
            ]),
            "actual": .object([
                "x_mm": .number(40),
                "y_mm": .number(30),
                "z_mm": .number(5),
            ]),
            "method": .string("opencascade_bounding_box"),
            "message": .string("Overall envelope verified."),
            "failure_location_mm": .null,
        ])
        let holeCheck = JSONValue.object([
            "check_id": .string("hole_diameter"),
            "tool_id": .string("hole_diameter"),
            "status": .string("pass"),
            "expected": .object([
                "minimum_count": .integer(4),
                "diameter_mm": .number(4),
            ]),
            "actual": .object([
                "count": .integer(4),
                "diameters_mm": .array([
                    .number(4), .number(4), .number(4), .number(4),
                ]),
            ]),
            "method": .string("opencascade_cylindrical_face_measurement"),
            "message": .string("Hole count and diameter verified."),
            "failure_location_mm": .null,
        ])
        return .object([
            "contract_version": .string("lattice.cad-verification/2"),
            "status": .string("pass"),
            "iteration": .unsignedInteger(1),
            "max_iterations": .unsignedInteger(1),
            "required_feature_ids": .array([.string("complete_artifact")]),
            "required_check_ids": .array([
                .string("overall_envelope"),
                .string("hole_diameter"),
            ]),
            "rendered_views": base.views,
            "feature_inspections": base.features,
            "measured_checks": .array([
                integrityCheck,
                envelopeCheck,
                holeCheck,
            ]),
            "missing_or_failed": .array([]),
            "model_usage": base.usage,
            "total_cost_usd": .number(0.000_12),
        ])
    }

    private static func passingVerificationReport() -> JSONValue {
        let base = verificationReportBase()
        let integrityExpected: JSONValue = .object([
            "minimum_solid_count": .integer(1),
            "require_valid": .bool(true),
            "require_watertight": .bool(true),
        ])
        let integrityActual: JSONValue = .object([
            "solid_count": .integer(1),
            "is_valid": .bool(true),
            "watertight": .bool(true),
        ])
        let integrityCheck: JSONValue = .object([
            "check_id": .string("artifact_integrity"),
            "tool_id": .string("artifact_integrity"),
            "status": .string("pass"),
            "expected": integrityExpected,
            "actual": integrityActual,
            "method": .string("opencascade_brep_solid_integrity"),
            "message": .string("Solid integrity verified."),
            "failure_location_mm": .null,
        ])
        let assertions: JSONValue = .object([
            "blade_count": .object([
                "expected": .integer(12),
                "measured": .integer(12),
                "status": .string("verified_correct"),
            ]),
            "sweep_magnitude": .object([
                "expected_deg": .number(25),
                "measured_deg": .number(25.4),
                "status": .string("verified_correct"),
                "tolerance_deg": .number(2),
            ]),
            "rotation_sense": .object([
                "expected": .string("backward"),
                "rotation_direction": .string("clockwise"),
                "status": .string("verified_correct"),
            ]),
        ])
        let patternExpected: JSONValue = .object([
            "blade_count": .integer(12),
            "sweep_deg": .number(25),
            "sweep_tolerance_deg": .number(2),
            "rotation_sense": .string("backward"),
            "rotation_direction": .string("clockwise"),
        ])
        let patternActual: JSONValue = .object([
            "blade_count": .integer(12),
            "median_sweep_deg": .number(25.4),
            "assertions": assertions,
        ])
        let patternCheck: JSONValue = .object([
            "check_id": .string("radial_blade_pattern"),
            "tool_id": .string("radial_blade_pattern"),
            "status": .string("verified_correct"),
            "expected": patternExpected,
            "actual": patternActual,
            "method": .string("opencascade_radial_section_tracking"),
            "message": .string("Blade count and sweep verified."),
            "failure_location_mm": .null,
        ])
        let report: [String: JSONValue] = [
            "contract_version": .string("lattice.cad-verification/2"),
            "status": .string("pass"),
            "iteration": .unsignedInteger(1),
            "max_iterations": .unsignedInteger(2),
            "required_feature_ids": .array([.string("complete_artifact")]),
            "required_check_ids": .array([
                .string("artifact_integrity"),
                .string("radial_blade_pattern"),
            ]),
            "rendered_views": base.views,
            "feature_inspections": base.features,
            "measured_checks": .array([integrityCheck, patternCheck]),
            "missing_or_failed": .array([]),
            "model_usage": base.usage,
            "total_cost_usd": .number(0.000_12),
        ]
        return .object(report)
    }

    private static func legacyPassingVerificationReport() -> JSONValue {
        let base = verificationReportBase()
        return .object([
            "contract_version": .string("lattice.cad-verification/1"),
            "status": .string("pass"),
            "iteration": .unsignedInteger(1),
            "max_iterations": .unsignedInteger(2),
            "required_feature_ids": .array([.string("complete_artifact")]),
            "required_check_ids": .array([.string("artifact_integrity")]),
            "rendered_views": base.views,
            "feature_inspections": base.features,
            "measured_checks": .array([.object([
                "check_id": .string("artifact_integrity"),
                "tool_id": .string("artifact_integrity"),
                "status": .string("pass"),
                "expected": .object(["require_watertight": .bool(true)]),
                "actual": .object(["watertight": .bool(true)]),
                "method": .string("opencascade_brep_solid_integrity"),
                "message": .string("Solid integrity verified."),
                "failure_location_mm": .null,
            ])]),
            "missing_or_failed": .array([]),
            "model_usage": base.usage,
            "total_cost_usd": .number(0.000_12),
        ])
    }

    private static func verificationReportBase() -> (
        views: JSONValue,
        features: JSONValue,
        usage: JSONValue
    ) {
        let views = ["iso", "front", "back", "left", "right", "top", "bottom"].map {
            JSONValue.object([
                "view_id": .string($0),
                "media_type": .string("image/png"),
                "sha256": .string(String(repeating: "a", count: 64)),
                "byte_count": .unsignedInteger(1_024),
            ])
        }
        return (
            views: .array(views),
            features: .array([.object([
                "feature_id": .string("complete_artifact"),
                "status": .string("pass"),
                "note": .string("All canonical views show the complete artifact."),
            ])]),
            usage: .array([.object([
                "provider": .string("fixture"),
                "model_id": .string("fixture-vision"),
                "purpose": .string("vision_inspection"),
                "input_tokens": .unsignedInteger(100),
                "output_tokens": .unsignedInteger(20),
                "input_usd_per_mtok": .number(1),
                "output_usd_per_mtok": .number(1),
                "usd": .number(0.000_12),
            ])])
        )
    }
}

private actor CapturedBriefRuntime: RuntimeServing {
    private let failAssistantStart: Bool
    private var recordedAssistantCommands: [BridgeCommandEnvelope] = []
    private var transfers: [UInt64: Data]

    init(failAssistantStart: Bool = false, transfers: [UInt64: Data] = [:]) {
        self.failAssistantStart = failAssistantStart
        self.transfers = transfers
    }

    func connect(baseURL: URL, workspaceID: String) async throws -> RuntimeConnection {
        RuntimeConnection(
            subscriberID: UUID(),
            events: AsyncStream { $0.finish() },
            bridgeVersion: "captured-brief-fixture"
        )
    }

    func disconnect(subscriberID: UUID) async {}

    func closeWorkspace(workspaceID: String) async throws {}

    func send(_ command: BridgeCommandEnvelope) async throws {
        guard command.type.hasPrefix("assistant_") else { return }
        recordedAssistantCommands.append(command)
        if failAssistantStart, command.type == "assistant_start_turn" {
            throw RuntimeServiceError.commandFailed("fixture rejected assistant start")
        }
    }

    func stageTransfer(data: Data, displayName: String, workspaceID: String) async throws -> UInt64 {
        1
    }

    func takeTransfer(id: UInt64) async throws -> Data {
        guard let data = transfers.removeValue(forKey: id) else {
            throw RuntimeServiceError.transferFailed("fixture transfer \(id) is unavailable")
        }
        return data
    }

    func discardTransfer(id: UInt64) async {}

    func assistantCommands() -> [BridgeCommandEnvelope] {
        recordedAssistantCommands
    }
}

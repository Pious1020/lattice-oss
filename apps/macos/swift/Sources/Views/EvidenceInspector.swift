import AppKit
import SwiftUI

struct EvidenceInspector: View {
    @ObservedObject var store: WorkspaceStore

    var body: some View {
        Group {
            if store.multipleSelectionCount > 1 {
                multipleSelection
            } else {
                selectionContent
            }
        }
        .frame(minWidth: LatticeMetrics.inspectorMinimum)
        .inspectorColumnWidth(
            min: LatticeMetrics.inspectorMinimum,
            ideal: LatticeMetrics.inspectorIdeal,
            max: LatticeMetrics.inspectorMaximum
        )
        .navigationTitle("Evidence")
        .accessibilityLabel("Evidence inspector")
    }

    @ViewBuilder
    private var selectionContent: some View {
        switch store.selection?.kind {
        case .design:
            designInspector
        case .object:
            objectInspector
        case .version:
            versionInspector
        case .evidence:
            evidenceInspector
        case .export:
            exportInspector
        case nil:
            noSelectionInspector
        }
    }

    private var noSelectionInspector: some View {
        Form {
            Section("Design") {
                Text(store.designSummary.isEmpty ? "Select an item in the Design Map to inspect its evidence." : store.designSummary)
                    .textSelection(.enabled)
            }
            runtimeRecoverySection
        }
        .formStyle(.grouped)
    }

    private var designInspector: some View {
        Form {
            Section("Design") {
                AdaptiveLabeledValue("Name", value: store.designName)
                AdaptiveLabeledValue(
                    "Versions",
                    value: store.versions.count.formatted()
                )
                if store.designSummary.isEmpty {
                    Text("No design summary is available yet.")
                        .foregroundStyle(.secondary)
                } else {
                    Text(store.designSummary).textSelection(.enabled)
                }
                Button(store.hasVersion ? "Create Version" : "Create Design") {
                    store.focusAssistantComposer()
                }
            }
            universalProjectSection
            if let latest = store.versions.last {
                Section("Current version") {
                    StatusLabel(presentation: StatusPresentation.version(latest))
                    Button("Inspect Version") {
                        store.selection = .version(latest.id)
                    }
                }
            }
            runtimeRecoverySection
            diagnosticsSection
        }
        .formStyle(.grouped)
    }

    @ViewBuilder
    private var universalProjectSection: some View {
        if let project = store.universalProject {
            let spec = project.root["spec"]
            let graph = project.root["graph"]
            let requirements = spec?["requirements"]?.arrayValue ?? []
            let parameters = spec?["parameters"]?.arrayValue ?? []
            let tasks = spec?["tasks"]?.arrayValue ?? []
            let sources = spec?["sources"]?.arrayValue ?? []
            let conflicts = spec?["conflicts"]?.arrayValue ?? []
            let artifacts = spec?["artifacts"]?.arrayValue ?? []
            Section("Universal engineering project") {
                Text(project.originalRequest)
                    .textSelection(.enabled)
                AdaptiveLabeledValue(
                    "Hierarchy",
                    value: "\(project.hierarchy.count) nodes"
                )
                AdaptiveLabeledValue(
                    "Requirements",
                    value: requirements.count.formatted()
                )
                AdaptiveLabeledValue("Parameters", value: parameters.count.formatted())
                AdaptiveLabeledValue("Sources", value: sources.count.formatted())
                AdaptiveLabeledValue("Conflicts", value: conflicts.count.formatted())
                AdaptiveLabeledValue("Artifacts", value: artifacts.count.formatted())
                if let release = spec?["release_state"]?.stringValue {
                    AdaptiveLabeledValue(
                        "Program-declared release workflow status",
                        value: "\(release) · not release authority"
                    )
                }
                ForEach(Array(tasks.prefix(8).enumerated()), id: \.offset) { _, task in
                    let name = task["task_type"]?.stringValue ?? "Engineering task"
                    let status = task["status"]?.stringValue ?? "unknown"
                    Label("\(name): \(status)", systemImage: status == "completed" ? "checkmark.circle" : "clock")
                }
                if (graph?["invalidations"]?.arrayValue ?? []).isEmpty == false {
                    Label("Incremental changes recorded", systemImage: "arrow.triangle.branch")
                }
            }
            if let program = project.engineeringProgram {
                engineeringProgramSections(program)
            }
            releaseAuthoritySection(project.releaseAuthority)
            competencyAuthoritySection(project.competencyAuthority)
        }
    }

    @ViewBuilder
    private func releaseAuthoritySection(
        _ authority: VerifiedReleaseAuthorityProjection?
    ) -> some View {
        Section("Release authority") {
            if let authority {
                switch authority.status {
                case .authorized:
                    Label(
                        "Server-verified human release authorization",
                        systemImage: "checkmark.seal.fill"
                    )
                    .foregroundStyle(.green)
                case .withdrawn:
                    Label(
                        "Server-verified authorization was withdrawn — release blocked.",
                        systemImage: "xmark.seal"
                    )
                    .foregroundStyle(.orange)
                case .reviewing:
                    Label(
                        "No server-verified release authorization — release blocked.",
                        systemImage: "clock"
                    )
                    .foregroundStyle(.secondary)
                }
                AdaptiveLabeledValue("Reviewed generation", value: authority.generation, monospaced: true)
                AdaptiveLabeledValue(
                    "Reviewed state hash",
                    value: String(authority.reviewedGenerationStateHash.prefix(16)),
                    monospaced: true
                )
                if let authorization = authority.authorization,
                   let origin = authority.authorizationOrigin
                {
                    AdaptiveLabeledValue("Authorization receipt", value: authorization.id, monospaced: true)
                    AdaptiveLabeledValue(
                        "Authorization hash",
                        value: String(authorization.authorizationHash.prefix(16)),
                        monospaced: true
                    )
                    authorityOrigin("Authorization origin", origin: origin)
                } else if let origin = authority.authorizationOrigin {
                    authorityOrigin("Authorization origin", origin: origin)
                }
                if let withdrawalID = authority.withdrawalID,
                   let withdrawalHash = authority.withdrawalHash,
                   let origin = authority.withdrawalOrigin
                {
                    AdaptiveLabeledValue("Withdrawal receipt", value: withdrawalID, monospaced: true)
                    AdaptiveLabeledValue(
                        "Withdrawal hash",
                        value: String(withdrawalHash.prefix(16)),
                        monospaced: true
                    )
                    authorityOrigin("Withdrawal origin", origin: origin)
                }
            } else {
                Label(
                    "Authority status unavailable — release remains blocked.",
                    systemImage: "exclamationmark.triangle"
                )
                .foregroundStyle(.secondary)
            }
        }
    }

    @ViewBuilder
    private func competencyAuthoritySection(_ authority: VerifiedCompetencyAuthorityProjection?) -> some View {
        Section("Verified competency awards") {
            if let authority {
                if authority.subjects.isEmpty { Text("No server-verified competency awards.") }
                if authority.subjectsTruncated { Text("Subject list truncated; additional verified subjects are not shown.").foregroundStyle(.orange) }
                ForEach(authority.subjects, id: \.subjectID) { subject in
                    VStack(alignment: .leading) {
                        Text(subject.subjectID).font(.headline)
                        Text("Verified gap count: \(subject.verifiedGapCount) · active awards: \(subject.activeAwardCount) · withdrawn history: \(subject.withdrawnAwardCount)")
                    }
                }
            } else {
                Text("Server-verified competency awards unavailable — advisory assessments are not awards.")
            }
        }
    }

    @ViewBuilder
    private func authorityOrigin(
        _ label: String,
        origin: ReleaseAuditOriginProjection
    ) -> some View {
        DisclosureGroup(label) {
            AdaptiveLabeledValue("Generation", value: origin.generation, monospaced: true)
            AdaptiveLabeledValue(
                "Parent",
                value: origin.parentGeneration ?? "none",
                monospaced: true
            )
            AdaptiveLabeledValue(
                "State hash",
                value: String(origin.stateHash.prefix(16)),
                monospaced: true
            )
            AdaptiveLabeledValue("Published", value: origin.createdAt)
        }
    }

    @ViewBuilder
    private func engineeringProgramSections(_ program: EngineeringProgramProjection) -> some View {
        Section("Engineering lifecycle") {
            AdaptiveLabeledValue("Program", value: program.programID, monospaced: true)
            AdaptiveLabeledValue("Revision", value: program.revisionID, monospaced: true)
            AdaptiveLabeledValue(
                "Checkpoints",
                value: checkpointSummary(program.checkpointCounts)
            )
            if program.checkpointCounts.unknown > 0 {
                Label(
                    "\(program.checkpointCounts.unknown) checkpoint statuses need a newer app",
                    systemImage: "questionmark.circle"
                )
                .foregroundStyle(.secondary)
            }
            ForEach(program.lifecycle.prefix(8)) { checkpoint in
                Label(
                    "\(checkpoint.stage.replacingOccurrences(of: "_", with: " ").capitalized): "
                        + checkpoint.status.replacingOccurrences(of: "_", with: " "),
                    systemImage: checkpointSystemImage(checkpoint.status)
                )
            }
            if program.lifecycle.count > 8 {
                DisclosureGroup("\(program.lifecycle.count - 8) later checkpoints") {
                    ForEach(program.lifecycle.dropFirst(8)) { checkpoint in
                        AdaptiveLabeledValue(
                            checkpoint.stage.replacingOccurrences(
                                of: "_",
                                with: " "
                            ).capitalized,
                            value: checkpoint.status.replacingOccurrences(
                                of: "_",
                                with: " "
                            )
                        )
                    }
                }
            }
            DisclosureGroup(
                "\(program.workPackageTotal) work package"
                    + (program.workPackageTotal == 1 ? "" : "s")
            ) {
                ForEach(program.workPackages.prefix(8)) { package in
                    VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
                        Text(package.title)
                        Text(
                            "\(package.status) · \(package.taskCount) tasks · "
                                + "\(package.dependencyCount) dependencies"
                        )
                        .foregroundStyle(.secondary)
                        .latticeText(.caption)
                    }
                }
            }
        }

        Section("Evidence truth") {
            AdaptiveLabeledValue(
                "Requirement graph",
                value: "\(program.graphs.requirementCount) requirements · "
                    + "\(program.graphs.requirementNodeCount) nodes"
            )
            AdaptiveLabeledValue(
                "Analysis graph",
                value: "\(program.graphs.analysisTaskCount) tasks · "
                    + "\(program.graphs.analysisClaimCount) claims"
            )
            AdaptiveLabeledValue(
                "Product definition",
                value: "\(program.graphs.productNodeCount) nodes · "
                    + "\(program.graphs.interfaceCount) interfaces · "
                    + "\(program.graphs.artifactCount) artifacts"
            )
            AdaptiveLabeledValue(
                "Claim evidence",
                value: "\(program.graphs.passedClaimCount)/\(program.graphs.claimCount) passed · "
                    + "\(program.graphs.currentEvidenceBindingCount)/"
                    + "\(program.graphs.evidenceBindingCount) current bindings"
            )
            ForEach(
                Array(program.graphs.truthStateCounts.keys.sorted().prefix(8)),
                id: \.self
            ) { state in
                AdaptiveLabeledValue(
                    state.replacingOccurrences(of: "_", with: " ").capitalized,
                    value: (program.graphs.truthStateCounts[state] ?? 0).formatted()
                )
            }
            AdaptiveLabeledValue(
                "Competency gaps",
                value: "\(program.competency.unmetRequirementCount) unmet · "
                    + "\(program.competency.gapTotal) total levels"
            )
            if !program.competency.requirements.isEmpty {
                DisclosureGroup("Competency requirements") {
                    ForEach(program.competency.requirements.prefix(8)) { requirement in
                        VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
                            Text(requirement.competencyID)
                            Text(
                                "Required L\(requirement.requiredLevel) · program-declared "
                                    + (requirement.programDeclaredAssessedLevel.map { "L\($0)" }
                                        ?? "not evaluated")
                                    + " · gap \(requirement.gap) · not a verified award"
                            )
                            .foregroundStyle(.secondary)
                            .latticeText(.caption)
                            Text(requirement.rationale)
                                .foregroundStyle(.secondary)
                                .latticeText(.caption)
                        }
                    }
                }
            }
            if program.graphs.staleClaimCount > 0 || program.invalidationTotal > 0 {
                Label(
                    "\(program.graphs.staleClaimCount) stale claims · "
                        + "\(program.invalidationTotal) invalidations",
                    systemImage: "arrow.triangle.branch"
                )
            }
            ForEach(program.invalidations.prefix(4)) { invalidation in
                DisclosureGroup(invalidation.reason) {
                    AdaptiveLabeledValue(
                        "Affected",
                        value: "\(invalidation.changedCount) changed · "
                            + "\(invalidation.staleDescendantCount) stale descendants"
                    )
                    AdaptiveLabeledValue(
                        "Revision",
                        value: "\(invalidation.priorRevisionID) → "
                            + invalidation.newRevisionID,
                        monospaced: true
                    )
                    AdaptiveLabeledValue(
                        "Carried evidence",
                        value: invalidation.carriedEvidenceCount.formatted()
                    )
                }
            }
        }

        Section("Capabilities and acquisition") {
            AdaptiveLabeledValue(
                "Registry",
                value: "\(program.capabilities.availableCount)/"
                    + "\(program.capabilities.recordTotal) available"
            )
            AdaptiveLabeledValue(
                "Acquisition requests",
                value: program.capabilities.acquisitionRequestCount.formatted()
            )
            AdaptiveLabeledValue(
                "Known limitations",
                value: program.capabilities.limitationTotal.formatted()
            )
            if let generatedCad = store.assistantCapabilities.generatedCad {
                DisclosureGroup("Generated CAD runtime") {
                    AdaptiveLabeledValue(
                        "Available",
                        value: generatedCad.available ? "Yes" : "No"
                    )
                    AdaptiveLabeledValue(
                        "Configured",
                        value: generatedCad.configured ? "Yes" : "No"
                    )
                    AdaptiveLabeledValue(
                        "Containment",
                        value: generatedCad.containmentAvailable ? "Available" : "Unavailable"
                    )
                    AdaptiveLabeledValue("Scope", value: generatedCad.scope)
                    AdaptiveLabeledValue(
                        "Fallback",
                        value: generatedCad.standardFallback ? "Standard path available" : "Opt-in only"
                    )
                    if let reason = generatedCad.reasonCode {
                        AdaptiveLabeledValue("Reason", value: reason)
                    }
                }
            }
            ForEach(program.capabilities.records.prefix(8)) { capability in
                DisclosureGroup(capability.capabilityKey) {
                    AdaptiveLabeledValue("Version", value: capability.version)
                    AdaptiveLabeledValue(
                        "Availability",
                        value: capability.availability
                    )
                    AdaptiveLabeledValue(
                        "Acquisition",
                        value: "\(capability.acquisitionMode) · "
                            + capability.acquisitionSource
                    )
                    AdaptiveLabeledValue(
                        "Approval",
                        value: capability.approvalRequired ? "Required" : "Not required"
                    )
                    ForEach(
                        Array(capability.limitations.prefix(8).enumerated()),
                        id: \.offset
                    ) { _, limitation in
                        Label(limitation, systemImage: "exclamationmark.triangle")
                            .foregroundStyle(.secondary)
                    }
                    if capability.limitationTotal > capability.limitations.count {
                        Text(
                            "\(capability.limitationTotal - capability.limitations.count) "
                                + "additional limitations are retained in the project."
                        )
                        .foregroundStyle(.secondary)
                        .latticeText(.caption)
                    }
                }
            }
        }

        Section("Program controls") {
            AdaptiveLabeledValue(
                "Configurations",
                value: program.configurationTotal.formatted()
            )
            AdaptiveLabeledValue("Open risks", value: program.riskTotal.formatted())
            AdaptiveLabeledValue(
                "Release boundaries",
                value: program.releaseBoundaryTotal.formatted()
            )
            ForEach(program.releaseBoundaries.prefix(4)) { release in
                Label(
                    "\(release.kind.replacingOccurrences(of: "_", with: " ")): "
                        + "program-declared \(release.programDeclaredStatus) "
                        + "(not release authority)",
                    systemImage: releaseSystemImage(release)
                )
            }
            ForEach(program.risks.prefix(4)) { risk in
                DisclosureGroup(risk.description) {
                    AdaptiveLabeledValue("Status", value: risk.status)
                    AdaptiveLabeledValue(
                        "Exposure",
                        value: "\(risk.likelihood) · \(risk.severity)"
                    )
                    AdaptiveLabeledValue("Owner", value: risk.owner)
                    AdaptiveLabeledValue(
                        "Mitigations",
                        value: risk.mitigationCount.formatted()
                    )
                }
            }
            ForEach(program.configurations.prefix(4)) { configuration in
                DisclosureGroup(configuration.name) {
                    AdaptiveLabeledValue("Baseline", value: configuration.baseline)
                    AdaptiveLabeledValue("Status", value: configuration.status)
                    AdaptiveLabeledValue(
                        "Definition",
                        value: "\(configuration.nodeCount) nodes · "
                            + "\(configuration.parameterCount) parameters"
                    )
                    AdaptiveLabeledValue(
                        "Fingerprint",
                        value: String(configuration.fingerprint.prefix(16)),
                        monospaced: true
                    )
                }
            }
            if !program.notebookActions.isEmpty {
                DisclosureGroup("Latest notebook actions") {
                    ForEach(program.notebookActions.prefix(6)) { action in
                        VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
                            Text(action.entryType.replacingOccurrences(
                                of: "_",
                                with: " "
                            ).capitalized)
                            Text(action.text)
                                .textSelection(.enabled)
                            Text("\(action.author) · \(action.createdAt)")
                                .foregroundStyle(.secondary)
                                .latticeText(.caption)
                        }
                    }
                }
            }
        }
    }

    private func checkpointSummary(_ counts: EngineeringCheckpointCounts) -> String {
        var values = [
            "\(counts.completed + counts.executed) completed",
            "\(counts.notApplicable) not applicable",
            "\(counts.completedPartial) partial",
            "\(counts.blocked) blocked",
            "\(counts.pending) pending",
        ]
        if counts.reused > 0 {
            values.append("\(counts.reused) reused")
        }
        if counts.refused > 0 {
            values.append("\(counts.refused) refused")
        }
        return values.joined(separator: " · ")
    }

    private func checkpointSystemImage(_ status: String) -> String {
        switch status {
        case "completed", "executed":
            "checkmark.circle.fill"
        case "reused":
            "arrow.triangle.2.circlepath.circle"
        case "not_applicable":
            "minus.circle"
        case "completed_partial":
            "circle.lefthalf.filled"
        case "blocked":
            "exclamationmark.octagon"
        case "refused":
            "xmark.octagon"
        case "pending":
            "clock"
        default:
            "questionmark.circle"
        }
    }

    private func releaseSystemImage(
        _ release: EngineeringReleaseBoundaryProjection
    ) -> String {
        switch release.programDeclaredStatus {
        case "released", "release_ready":
            "exclamationmark.triangle"
        case "draft":
            "pencil.circle"
        case "blocked", "refused":
            "exclamationmark.octagon"
        default:
            "questionmark.circle"
        }
    }

    @ViewBuilder
    private var objectInspector: some View {
        if let object = store.selectedObject {
            Form {
                Section("Object") {
                    AdaptiveLabeledValue("Name", value: object.name)
                    AdaptiveLabeledValue("Kind", value: object.kind)
                    AdaptiveLabeledValue("Quantity", value: object.quantity.formatted(), monospaced: true)
                    if !object.disposition.isEmpty {
                        AdaptiveLabeledValue("Disposition", value: object.disposition)
                    }
                    if let material = object.material {
                        AdaptiveLabeledValue("Material", value: material)
                    }
                    if let bounds = object.boundsSummary {
                        AdaptiveLabeledValue("Bounds", value: bounds, monospaced: true)
                    }
                    AdaptiveLabeledValue("Visibility", value: object.isVisible ? "Visible" : "Hidden")
                }
                if object.vendor != nil || object.manufacturerPartNumber != nil || object.specification != nil {
                    Section("Provenance") {
                        if let vendor = object.vendor { AdaptiveLabeledValue("Vendor", value: vendor) }
                        if let partNumber = object.manufacturerPartNumber {
                            AdaptiveLabeledValue("Part number", value: partNumber, monospaced: true)
                        }
                        if let specification = object.specification {
                            AdaptiveLabeledValue("Specification", value: specification)
                        }
                    }
                }
                if !object.metadata.isEmpty {
                    DisclosureGroup("Additional metadata") {
                        ForEach(object.metadata.keys.sorted(), id: \.self) { key in
                            AdaptiveLabeledValue(key, value: object.metadata[key]?.conciseDescription ?? "Unavailable")
                        }
                    }
                }
                Section("Model view") {
                    viewportActions
                }
                if let version = store.selectedVersion {
                    Section("Version") {
                        Button("Inspect \(version.displayName)") {
                            store.selection = .version(version.id)
                        }
                    }
                }
            }
            .formStyle(.grouped)
        } else {
            noSelectionInspector
        }
    }

    @ViewBuilder
    private var versionInspector: some View {
        if let version = store.selectedVersion {
            Form {
                Section("Version") {
                    StatusLabel(presentation: StatusPresentation.version(version))
                    AdaptiveLabeledValue("Name", value: version.displayName)
                    if let parent = parentName(for: version) {
                        AdaptiveLabeledValue("Parent", value: parent)
                    }
                    AdaptiveLabeledValue(
                        "Created",
                        value: version.createdAt.formatted(date: .abbreviated, time: .standard)
                    )
                    if let acceptedAt = version.acceptedAt {
                        AdaptiveLabeledValue(
                            "Accepted",
                            value: acceptedAt.formatted(date: .abbreviated, time: .standard)
                        )
                    }
                    if let finishedAt = version.finishedAt {
                        AdaptiveLabeledValue(
                            "Finished",
                            value: finishedAt.formatted(date: .abbreviated, time: .standard)
                        )
                    }
                }

                if version.verification != nil || version.state.isTerminal {
                    Section("Verification") {
                        VersionVerificationSurface(version: version)
                    }
                }

                Section("Intent") {
                    Text(version.intent.isEmpty ? "The accepted brief is unavailable." : version.intent)
                        .textSelection(.enabled)
                }

                if let lastError = version.lastError, !lastError.isEmpty {
                    Section(version.state == .failed ? "Failure" : "Recovery") {
                        Label(
                            version.state == .failed ? "Version failed" : "Attention required",
                            systemImage: "exclamationmark.triangle"
                        )
                        Text(lastError)
                            .textSelection(.enabled)
                        if version.state == .watchingStopped {
                            Text("Monitoring stopped locally; the server may continue this version.")
                                .foregroundStyle(.secondary)
                        }
                    }
                }

                if !version.assumptions.isEmpty {
                    Section("Assumptions") {
                        ForEach(Array(version.assumptions.enumerated()), id: \.offset) { _, assumption in
                            Label(assumption, systemImage: "questionmark.circle")
                                .textSelection(.enabled)
                        }
                    }
                }

                if let refusal = version.refusal {
                    Section("Refusal") {
                        Label("Refused", systemImage: "hand.raised.fill")
                        Text(refusal).textSelection(.enabled)
                        Text("Revise the brief before trying again. No placeholder geometry was created.")
                            .foregroundStyle(.secondary)
                    }
                }

                if version.partial {
                    Section("Partial result") {
                        Label("Partial", systemImage: "circle.lefthalf.filled")
                        Text("Only the resources reported below are available.")
                            .foregroundStyle(.secondary)
                    }
                }

                if !version.projectionIssues.isEmpty {
                    Section("Unavailable resources") {
                        ForEach(version.projectionIssues) { issue in
                            VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
                                Label(issue.resource, systemImage: "exclamationmark.triangle")
                                Text(issue.message)
                                    .foregroundStyle(.secondary)
                                    .textSelection(.enabled)
                            }
                        }
                    }
                }

                if !version.evidence.isEmpty {
                    Section("Evidence summary") {
                        ForEach(version.evidence.prefix(8)) { evidence in
                            Button {
                                store.selection = .evidence(evidence.id, versionID: version.id)
                            } label: {
                                HStack {
                                    StatusLabel(presentation: StatusPresentation.evidence(evidence))
                                    Text(evidence.requirement).lineLimit(2)
                                }
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }

                if let report = version.report, !report.isEmpty {
                    DisclosureGroup("Report") {
                        Text(report)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }

                EditTargetsSection(store: store, version: version)

                Section("Actions") {
                    if version.state.isActive, version.runID != nil {
                        Button("Stop Watching") {
                            store.perform { await $0.stopWatching() }
                        }
                        .help("Stops local monitoring only. The server may continue this version.")
                    }
                    Button("Try Again") {
                        store.perform { await $0.tryAgain() }
                    }
                    .disabled(!store.isTryAgainReproducible(versionID: version.id))
                    .help(store.isTryAgainReproducible(versionID: version.id) ? "Repeat the archived request exactly once." : store.tryAgainDisabledReason ?? "Unavailable")

                    if version.runID != nil {
                        Button("Download Package…") {
                            store.perform { await $0.downloadSelectedPackage() }
                        }
                    }
                    Button("Refresh") {
                        store.perform { await $0.refresh() }
                    }
                }

                manufacturingDisclosure
                diagnosticsSection
            }
            .formStyle(.grouped)
        } else {
            noSelectionInspector
        }
    }

    @ViewBuilder
    private var evidenceInspector: some View {
        if let evidence = store.selectedEvidence {
            Form {
                Section("Check") {
                    StatusLabel(presentation: StatusPresentation.evidence(evidence))
                    Text(evidence.requirement).textSelection(.enabled)
                }
                Section("Measurement") {
                    if let measured = evidence.measured {
                        AdaptiveLabeledValue("Measured", value: measured, monospaced: true)
                    }
                    if let expected = evidence.expected {
                        AdaptiveLabeledValue("Expected", value: expected, monospaced: true)
                    }
                    if let tolerance = evidence.tolerance {
                        AdaptiveLabeledValue("Tolerance", value: tolerance, monospaced: true)
                    }
                    if evidence.measured == nil, evidence.expected == nil, evidence.tolerance == nil {
                        Text("No numeric measurement was reported.")
                            .foregroundStyle(.secondary)
                    }
                }
                if let source = evidence.source {
                    Section("Evidence source") {
                        Text(source).textSelection(.enabled)
                    }
                }
                if evidence.message != nil || evidence.suggestedFix != nil {
                    Section("Recovery") {
                        if let message = evidence.message {
                            Text(message).textSelection(.enabled)
                        }
                        if let suggestedFix = evidence.suggestedFix {
                            Label(suggestedFix, systemImage: "wrench.and.screwdriver")
                                .textSelection(.enabled)
                        }
                    }
                }
                manufacturingDisclosure
            }
            .formStyle(.grouped)
        } else {
            noSelectionInspector
        }
    }

    @ViewBuilder
    private var exportInspector: some View {
        if let artifact = store.selectedArtifact {
            Form {
                Section("Export") {
                    AdaptiveLabeledValue("Name", value: artifact.name)
                    AdaptiveLabeledValue("Format", value: artifact.kind.uppercased())
                    AdaptiveLabeledValue(
                        "State",
                        value: artifact.availability.rawValue.replacingOccurrences(of: "_", with: " ").capitalized
                    )
                    if let byteCount = artifact.byteCount {
                        AdaptiveLabeledValue(
                            "Size",
                            value: ByteCountFormatter.string(fromByteCount: Int64(byteCount), countStyle: .file),
                            monospaced: true
                        )
                    }
                    if let generation = artifact.generation {
                        AdaptiveLabeledValue("Generation", value: generation, monospaced: true)
                    }
                    if let error = artifact.lastError {
                        Label("Unavailable", systemImage: "exclamationmark.triangle")
                        Text(error).textSelection(.enabled)
                    }
                }
                Section("Actions") {
                    if artifact.isSTL {
                        Button("View") { store.perform { await $0.viewSelectedArtifact() } }
                    }
                    Button("Save As…") { store.perform { await $0.saveSelectedArtifact() } }
                    Button("Reveal in Finder") { store.revealSelectedArtifact() }
                        .disabled(artifact.savedBookmarkData == nil)
                        .help(artifact.savedBookmarkData == nil ? "Reveal becomes available after a successful local save." : "Reveal the exact saved file in Finder.")
                    if store.selectedVersion?.runID != nil {
                        Button("Download Package…") {
                            store.perform { await $0.downloadSelectedPackage() }
                        }
                    }
                }
                manufacturingDisclosure
                diagnosticsSection
            }
            .formStyle(.grouped)
        } else {
            noSelectionInspector
        }
    }

    private var multipleSelection: some View {
        Form {
            Section("Multiple selection") {
                Label("\(store.multipleSelectionCount) items selected", systemImage: "checklist.checked")
                Text("Only actions compatible with every selected item are shown.")
                    .foregroundStyle(.secondary)
            }
            if store.selectedItems.allSatisfy({ $0.kind == .export }) {
                Section("Exports") {
                    Button("Save Selected Exports…") {
                        store.perform { await $0.saveMultipleSelectedArtifacts() }
                    }
                }
            }
            Section("Selection") {
                Button("Clear Selection") {
                    store.selectedItems = []
                }
            }
        }
        .formStyle(.grouped)
    }

    @ViewBuilder
    private var runtimeRecoverySection: some View {
        if case let .offline(message) = store.runtimeConnection {
            Section("Offline") {
                Label("Creation is unavailable", systemImage: "exclamationmark.triangle")
                Text(message).textSelection(.enabled)
                Button("Try Again") {
                    store.perform { await $0.reconnect() }
                }
                Text("Local STL viewing and project editing remain available.")
                    .foregroundStyle(.secondary)
            }
        }
    }

    private var viewportActions: some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingXS) {
            Button("Fit Model") { store.viewport.fit() }
            Menu("Standard View") {
                ForEach(StandardOrientation.allCases) { orientation in
                    Button(orientation.title) { store.orientation = orientation }
                }
            }
            Toggle("Wireframe", isOn: $store.wireframe)
        }
    }

    private var manufacturingDisclosure: some View {
        Section("Manufacturing") {
            Label("Generated geometry requires verification", systemImage: "exclamationmark.triangle")
            Text("Verify dimensions, materials, clearances, and measured checks before manufacturing.")
                .foregroundStyle(.secondary)
        }
    }

    private var diagnosticsSection: some View {
        DisclosureGroup("Copy Diagnostics") {
            Button("Copy Version Diagnostics") {
                store.copyDiagnostics()
            }
            Text("Includes stable workspace, request, bridge, and run identifiers. Credentials and environment values are excluded.")
                .foregroundStyle(.secondary)
                .latticeText(.caption)
        }
    }

    private func parentName(for version: VersionRecord) -> String? {
        guard let parentVersionID = version.parentVersionID else { return nil }
        return store.versions.first { $0.id == parentVersionID }?.displayName ?? "Earlier version"
    }
}

private struct AdaptiveLabeledValue: View {
    @Environment(\.latticeTextScale) private var textScale
    let label: String
    let value: String
    let monospaced: Bool

    init(_ label: String, value: String, monospaced: Bool = false) {
        self.label = label
        self.value = value
        self.monospaced = monospaced
    }

    var body: some View {
        if textScale >= 1.2 {
            VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
                Text(label).foregroundStyle(.secondary)
                Text(value)
                    .fontDesign(monospaced ? .monospaced : .default)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .accessibilityElement(children: .combine)
        } else {
            LabeledContent(label) {
                Text(value)
                    .fontDesign(monospaced ? .monospaced : .default)
                    .textSelection(.enabled)
                    .multilineTextAlignment(.trailing)
            }
        }
    }
}

private struct EditTargetsSection: View {
    @ObservedObject var store: WorkspaceStore
    let version: VersionRecord

    var body: some View {
        Section("Refine") {
            if version.runID == nil {
                Text("Typed refinements are unavailable for a local-only model.")
                    .foregroundStyle(.secondary)
            } else if store.editTargets.isEmpty {
                Button("Load Editable Values") {
                    store.perform { await $0.loadEditTargets() }
                }
            } else {
                ForEach(store.editTargets) { target in
                    targetEditor(target)
                }
                if !store.pendingEdits.isEmpty {
                    Button("Create Version") {
                        store.perform { await $0.createIteration() }
                    }
                    .buttonStyle(.bordered)
                    Button("Discard Changes") {
                        store.discardPendingEdits()
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func targetEditor(_ target: EditTargetEvent) -> some View {
        switch target.value {
        case let .boolean(current):
            Toggle(target.label, isOn: Binding(
                get: { pendingBoolean(target) ?? current },
                set: { store.setPendingEdit(target: target, value: .boolean($0)) }
            ))
        case let .number(current, minimum, maximum, unit, allowed):
            VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
                Text(target.label)
                if !allowed.isEmpty {
                    Picker(target.label, selection: Binding(
                        get: { pendingNumber(target) ?? current },
                        set: { store.setPendingEdit(target: target, value: .number($0)) }
                    )) {
                        ForEach(allowed, id: \.self) { value in
                            Text(formatted(value, unit: unit)).tag(value)
                        }
                    }
                    .labelsHidden()
                } else {
                    HStack {
                        TextField(
                            target.label,
                            value: Binding(
                                get: { pendingNumber(target) ?? current },
                                set: { store.setPendingEdit(target: target, value: .number($0)) }
                            ),
                            format: .number
                        )
                        .labelsHidden()
                        if let unit { Text(unit).foregroundStyle(.secondary) }
                        Stepper(
                            target.label,
                            value: Binding(
                                get: { pendingNumber(target) ?? current },
                                set: { store.setPendingEdit(target: target, value: .number($0)) }
                            ),
                            in: (minimum ?? -1_000_000)...(maximum ?? 1_000_000)
                        )
                        .labelsHidden()
                    }
                }
                if minimum != nil || maximum != nil {
                    Text(bounds(minimum: minimum, maximum: maximum, unit: unit))
                        .foregroundStyle(.secondary)
                        .latticeText(.caption)
                }
            }
        case let .string(current, allowed):
            if !allowed.isEmpty {
                Picker(target.label, selection: Binding(
                    get: { pendingString(target) ?? current },
                    set: { store.setPendingEdit(target: target, value: .string($0)) }
                )) {
                    ForEach(allowed, id: \.self) { value in Text(value).tag(value) }
                }
            } else {
                TextField(target.label, text: Binding(
                    get: { pendingString(target) ?? current },
                    set: { store.setPendingEdit(target: target, value: .string($0)) }
                ))
            }
        case let .unsupported(reason):
            VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
                Text(target.label)
                Label(reason, systemImage: "nosign")
                    .foregroundStyle(.secondary)
                    .latticeText(.caption)
            }
        }
    }

    private func pendingBoolean(_ target: EditTargetEvent) -> Bool? {
        guard let edit = store.pendingEdits.first(where: { $0.id == target.id }),
              case let .boolean(value) = edit.value else { return nil }
        return value
    }

    private func pendingNumber(_ target: EditTargetEvent) -> Double? {
        guard let edit = store.pendingEdits.first(where: { $0.id == target.id }),
              case let .number(value) = edit.value else { return nil }
        return value
    }

    private func pendingString(_ target: EditTargetEvent) -> String? {
        guard let edit = store.pendingEdits.first(where: { $0.id == target.id }),
              case let .string(value) = edit.value else { return nil }
        return value
    }

    private func formatted(_ value: Double, unit: String?) -> String {
        let base = value.formatted(.number.precision(.fractionLength(0...4)))
        return unit.map { "\(base) \($0)" } ?? base
    }

    private func bounds(minimum: Double?, maximum: Double?, unit: String?) -> String {
        switch (minimum, maximum) {
        case let (.some(minimum), .some(maximum)):
            "Allowed: \(formatted(minimum, unit: unit))–\(formatted(maximum, unit: unit))"
        case let (.some(minimum), nil):
            "Minimum: \(formatted(minimum, unit: unit))"
        case let (nil, .some(maximum)):
            "Maximum: \(formatted(maximum, unit: unit))"
        case (nil, nil):
            ""
        }
    }
}

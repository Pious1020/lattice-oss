import SwiftUI

struct VersionVerificationSurface: View {
    let version: VersionRecord

    private var state: VerificationSurfaceState {
        VerificationSurfaceState(version: version)
    }

    private var cardShape: RoundedRectangle {
        RoundedRectangle(cornerRadius: LatticeMetrics.radiusL, style: .continuous)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingS) {
            header
            if let verification = version.verification {
                Divider()
                verificationSummary(verification)
                if !verification.requirements.isEmpty {
                    Divider()
                    requirements(verification.requirements)
                }
            } else {
                Text("No requirement-level verification report was provided for this version.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityLabel("No verification report. Unwitnessed: the instrument did not produce a reading.")
            }
        }
        .padding(LatticeMetrics.spacingM)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.regularMaterial, in: cardShape)
        .overlay {
            cardShape.stroke(.quaternary, lineWidth: LatticeMetrics.hairline)
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
            Text("Verification ledger")
                .font(.headline)
            Text("Measured outcomes and unwitnessed claims remain separate.")
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Verification ledger")
        .accessibilityValue("Measured outcomes and unwitnessed claims remain separate.")
    }

    private func verificationSummary(_ verification: VersionVerificationRecord) -> some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingXS) {
            VerificationTrustBinding(version: version)
            VerificationScoreboard(verification: verification)
            VerificationFactRow(
                label: "Brief coverage",
                value: verification.briefCoverage.displayTitle,
                symbolName: verification.briefCoverage.symbolName
            )
            VerdictFactRow(
                label: "Geometry integrity",
                presentation: verification.geometryIntegrity.presentation
            )
        }
    }

    private func requirements(_ records: [RequirementVerificationRecord]) -> some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingXS) {
            Text("Requirement evidence")
                .font(.headline)
            ForEach(Array(unwitnessedFirst(records).enumerated()), id: \.offset) { _, record in
                RequirementVerificationDisclosure(record: record)
            }
        }
    }

    private func unwitnessedFirst(
        _ records: [RequirementVerificationRecord]
    ) -> [RequirementVerificationRecord] {
        records.enumerated().sorted { left, right in
            let leftWitnessed = left.element.status.presentation.witnessedness == .witnessed
            let rightWitnessed = right.element.status.presentation.witnessedness == .witnessed
            if leftWitnessed == rightWitnessed { return left.offset < right.offset }
            return !leftWitnessed
        }.map(\.element)
    }
}

private struct VerificationTrustBinding: View {
    let version: VersionRecord

    private var verification: VersionVerificationRecord? { version.verification }

    private var stepArtifact: ArtifactRecord? {
        version.artifacts.first { artifact in
            artifact.kind.lowercased() == "step"
                || artifact.name.lowercased().hasSuffix(".step")
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
            Text(measurementDateText)
                .font(.caption)
                .foregroundStyle(.secondary)

            if let artifact = stepArtifact {
                Text("Available STEP artifact: \(artifact.name)")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Text(artifactHashText(artifact))
                    .font(.system(.caption, design: .monospaced))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .help(artifact.sha256 ?? "SHA-256 not reported")
            } else {
                Text("Available STEP artifact not reported")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Text(referenceCountText)
                .font(.caption)
                .foregroundStyle(.secondary)
            referenceIdentifiers

            if !(verification?.reportedEvidenceIDs.isEmpty ?? true) {
                Text("Evidence-to-artifact binding was not included in this event.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(bindingAccessibilityLabel)
    }

    @ViewBuilder
    private var referenceIdentifiers: some View {
        if let verification {
            ForEach(verification.reportedEvidenceIDs.prefix(4), id: \.self) { identifier in
                referenceIdentifier("Evidence", identifier: identifier)
            }
            ForEach(verification.reportedValidationIDs.prefix(4), id: \.self) { identifier in
                referenceIdentifier("Validation", identifier: identifier)
            }
        }
    }

    private func referenceIdentifier(
        _ label: String,
        identifier: String
    ) -> some View {
        Text("\(label): \(identifier)")
            .font(.system(.caption, design: .monospaced))
            .foregroundStyle(.secondary)
            .lineLimit(1)
            .truncationMode(.middle)
            .help(identifier)
    }

    private var measurementDateText: String {
        guard let finishedAt = version.finishedAt else {
            return "Measurement date not reported"
        }
        return "Measured \(finishedAt.formatted(date: .abbreviated, time: .omitted))"
    }

    private var referenceCountText: String {
        guard let verification else { return "Backend evidence references not reported" }
        return "\(verification.reportedEvidenceIDs.count) evidence references · \(verification.reportedValidationIDs.count) validation references"
    }

    private func artifactHashText(_ artifact: ArtifactRecord) -> String {
        artifact.sha256.map { "SHA-256 \($0)" } ?? "SHA-256 not reported"
    }

    private var bindingAccessibilityLabel: String {
        let artifactDescription: String
        if let artifact = stepArtifact {
            artifactDescription = "Available STEP artifact \(artifact.name). \(artifactHashText(artifact))."
        } else {
            artifactDescription = "Available STEP artifact not reported."
        }
        let bindingDescription = (verification?.reportedEvidenceIDs.isEmpty ?? true)
            ? "Evidence references not reported."
            : "Evidence-to-artifact binding was not included in this event."
        return "\(measurementDateText). \(artifactDescription) \(referenceCountText). \(bindingDescription)"
    }
}

private struct VerificationScoreboard: View {
    let verification: VersionVerificationRecord

    private var counts: [VerificationDispositionStatus: Int] {
        var counts: [VerificationDispositionStatus: Int] = [
            .verifiedCorrect: 0,
            .verifiedWrong: 0,
            .notVerifiable: 0,
            .notAttempted: 0,
        ]
        counts[verification.geometryIntegrity.verdictStatus, default: 0] += 1
        for requirement in verification.requirements {
            counts[requirement.status, default: 0] += 1
        }
        return counts
    }

    private var summary: String {
        let verified = counts[.verifiedCorrect, default: 0]
        let wrong = counts[.verifiedWrong, default: 0]
        let unverified = counts[.notVerifiable, default: 0]
        let notAttempted = counts[.notAttempted, default: 0]
        return "\(verified) verified · \(wrong) wrong · \(unverified) unverified · \(notAttempted) not attempted"
    }

    var body: some View {
        Text(summary)
            .font(.callout.weight(.medium))
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityLabel("Verification summary: \(summary). No overall grade is assigned.")
    }
}

private struct VerdictFactRow: View {
    let label: String
    let presentation: StatusPresentation

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: LatticeMetrics.spacingXS) {
            Image(systemName: presentation.symbolName)
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(color)
                .accessibilityHidden(true)
            Text(label)
                .font(.callout.weight(.medium))
            Spacer(minLength: LatticeMetrics.spacingXS)
            Text(presentation.title)
                .font(.callout)
                .foregroundStyle(color)
                .multilineTextAlignment(.trailing)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(label): \(presentation.voiceOverLabel)")
        .accessibilityHint(presentation.voiceOverHint)
    }

    private var color: Color {
        switch presentation.witnessedness {
        case .witnessed where presentation.title == "Verified correct":
            LatticeTheme.success
        case .witnessed:
            LatticeTheme.failure
        case .unwitnessed, .notApplicable:
            LatticeTheme.secondary
        }
    }
}

private struct VerificationFactRow: View {
    let label: String
    let value: String
    let symbolName: String

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: LatticeMetrics.spacingXS) {
            Label(label, systemImage: symbolName)
                .font(.callout.weight(.medium))
            Spacer(minLength: LatticeMetrics.spacingXS)
            Text(value)
                .font(.callout)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.trailing)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(label)
        .accessibilityValue(value)
    }
}

enum VerificationIdentifierFormatter {
    private static let acronyms: Set<String> = [
        "api", "cad", "cpu", "gpu", "id", "iso", "json", "stl", "ui", "uri", "url", "ux",
    ]
    static func displayName(_ identifier: String, units: String? = nil) -> String {
        var words = identifier
            .split { $0 == "_" || $0 == "-" || $0.isWhitespace }
            .map { $0.lowercased() }
        guard !words.isEmpty else { return identifier }

        let unit = units.flatMap { units in
            words.count > 1 && words.last == units.lowercased() ? units : nil
        }
        if unit != nil { words.removeLast() }
        let phrase = words.enumerated().map { index, word in
            displayWord(word, isFirst: index == 0)
        }.joined(separator: " ")
        guard let unit else { return phrase }
        return "\(phrase) (\(unit))"
    }

    private static func displayWord(_ word: String, isFirst: Bool) -> String {
        if acronyms.contains(word) { return word.uppercased() }
        if word.first == "m", word.dropFirst().allSatisfy(\.isNumber), word.count > 1 {
            return word.uppercased()
        }
        guard isFirst, let first = word.first else { return word }
        return first.uppercased() + word.dropFirst()
    }
}

private struct RequirementVerificationDisclosure: View {
    let record: RequirementVerificationRecord

    private var title: String {
        let identifier: String
        if let assertionID = record.assertionID {
            identifier = assertionID
        } else {
            identifier = record.requirementID
        }
        return VerificationIdentifierFormatter.displayName(identifier, units: record.units)
    }

    private var requirementContext: String? {
        guard record.assertionID != nil else { return nil }
        let requirementName = VerificationIdentifierFormatter.displayName(record.requirementID)
        return "Requirement: \(requirementName)"
    }

    private var expectedValue: String {
        Self.measurement(record.expected, units: record.units)
    }

    private var actualValue: String {
        Self.measurement(record.actual, units: record.units)
    }

    private var unitsValue: String {
        record.units ?? "Not specified"
    }

    private var toleranceValue: String {
        guard let tolerance = record.tolerance else { return "Not specified" }
        return Self.measurement(tolerance, units: record.units)
    }

    private var methodValue: String {
        record.method.isEmpty ? "Not reported" : record.method
    }

    private var claimSourceValue: String {
        record.claimFromUserBrief
            ? "From your brief"
            : "Structural check, not from your brief"
    }

    private var claimSourceBadge: String {
        record.claimFromUserBrief ? "Your brief" : "Structural"
    }

    private var claimSourceAccessibilityLabel: String {
        record.claimFromUserBrief
            ? "Claim source: from your brief"
            : "Claim source: structural check, not from your brief"
    }

    private var badgeShape: Capsule {
        Capsule()
    }

    var body: some View {
        DisclosureGroup {
            details
        } label: {
            disclosureLabel
        }
        .help(record.status.help)
    }

    private var details: some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingXS) {
            VerificationDetailRow(
                label: "Requirement ID",
                value: record.requirementID,
                monospaced: true
            )
            assertionDetail
            VerificationDetailRow(label: "Expected", value: expectedValue)
            VerificationDetailRow(label: "Actual", value: actualValue)
            VerificationDetailRow(label: "Units", value: unitsValue)
            VerificationDetailRow(label: "Tolerance", value: toleranceValue)
            VerificationDetailRow(label: "Method", value: methodValue, monospaced: true)
            VerificationDetailRow(label: "Claim source", value: claimSourceValue)
        }
        .padding(.top, LatticeMetrics.spacingXS)
    }

    @ViewBuilder
    private var assertionDetail: some View {
        if let assertionID = record.assertionID {
            VerificationDetailRow(
                label: "Assertion ID",
                value: assertionID,
                monospaced: true
            )
        }
    }

    private var disclosureLabel: some View {
        HStack(alignment: .top, spacing: LatticeMetrics.spacingXS) {
            Image(systemName: record.status.symbolName)
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(record.status.color)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
                Text(title)
                    .font(.callout.weight(.medium))
                requirementContextLabel
                Text(record.status.displayTitle)
                    .font(.caption.weight(.medium))
                    .foregroundStyle(record.status.color)
                    .accessibilityLabel("Disposition: \(record.status.accessibilityTitle)")
                    .accessibilityHint(record.status.help)
            }
            Spacer(minLength: LatticeMetrics.spacingXXS)
            claimSourceLabel
        }
    }

    @ViewBuilder
    private var requirementContextLabel: some View {
        if let requirementContext {
            Text(requirementContext)
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }

    private var claimSourceLabel: some View {
        Text(claimSourceBadge)
            .font(.caption)
            .foregroundStyle(.secondary)
            .padding(.horizontal, LatticeMetrics.spacingXS)
            .padding(.vertical, LatticeMetrics.spacingXXS)
            .background(.thinMaterial, in: badgeShape)
            .accessibilityLabel(claimSourceAccessibilityLabel)
    }

    private static func measurement(_ value: JSONValue, units: String?) -> String {
        if case .null = value { return "Not reported" }
        let description: String
        if let object = value.objectValue, object.count == 1, let only = object.values.first {
            description = only.conciseDescription
        } else {
            description = value.conciseDescription
        }
        guard let units, !description.localizedCaseInsensitiveContains(units) else {
            return description
        }
        return "\(description) \(units)"
    }
}

private struct VerificationDetailRow: View {
    let label: String
    let value: String
    var monospaced = false

    private var valueFont: Font {
        if monospaced {
            return .system(.callout, design: .monospaced)
        }
        return .callout
    }

    var body: some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
            Text(label)
                .font(.caption)
                .foregroundStyle(.secondary)
            Text(value)
                .font(valueFont)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(label)
        .accessibilityValue(value)
    }
}

enum VerificationSurfaceState: Equatable {
    case passed
    case failed
    case failedTier(String)
    case notFullyChecked
    case notVerified(String)

    init(version: VersionRecord) {
        switch versionVerificationVerdict(version) {
        case .passed: self = .passed
        case .failed:
            if let tier = version.tier {
                self = .failedTier(tier.uppercased())
            } else {
                self = .failed
            }
        case let .unverified(tier): self = .notVerified(tier)
        case .notChecked: self = .notFullyChecked
        }
    }

    var title: String {
        switch self {
        case .passed: "Passed against your full brief"
        case .failed: "Did not pass verification"
        case let .failedTier(tier): "\(tier) — validation failed"
        case .notFullyChecked: "Not checked against your full brief"
        case let .notVerified(tier): "\(tier) — requirements not verified"
        }
    }

    var voiceOverLabel: String {
        "Verification status: \(title)"
    }

    var explanation: String {
        switch self {
        case .passed:
            "Geometry integrity and every mapped requirement were verified correct."
        case .failed, .failedTier:
            "The run reported failure or at least one available verification check was verified wrong."
        case .notFullyChecked:
            "This result is neither a pass nor a failure. Some required verification evidence is missing, unavailable, or was not attempted."
        case let .notVerified(tier):
            tier == "MOCKUP"
                ? "This output is an advisory mockup, not a proven engineering design."
                : "Artifact existence does not prove dimensions, fit, strength, manufacturability, motion, or safety."
        }
    }

    var symbolName: String {
        switch self {
        case .passed: "checkmark.seal.fill"
        case .failed, .failedTier: "xmark.octagon.fill"
        case .notFullyChecked, .notVerified: "circle.dashed"
        }
    }

    var color: Color {
        switch self {
        case .passed: LatticeTheme.success
        case .failed, .failedTier: LatticeTheme.failure
        case .notFullyChecked, .notVerified: LatticeTheme.secondary
        }
    }
}

private extension VerificationDispositionStatus {
    var presentation: StatusPresentation {
        StatusPresentation.verdict(self)
    }

    var displayTitle: String { presentation.title }
    var accessibilityTitle: String { presentation.voiceOverLabel }
    var symbolName: String { presentation.symbolName }
    var help: String { presentation.help }

    var color: Color {
        switch self {
        case .verifiedCorrect: LatticeTheme.success
        case .verifiedWrong: LatticeTheme.failure
        case .notVerifiable, .notAttempted: LatticeTheme.secondary
        }
    }
}

extension GeometryIntegrityStatus {
    var verdictStatus: VerificationDispositionStatus {
        switch self {
        case .verifiedCorrect: .verifiedCorrect
        case .verifiedWrong: .verifiedWrong
        case .notVerifiable: .notVerifiable
        case .notAttempted, .notChecked: .notAttempted
        }
    }

    var presentation: StatusPresentation {
        StatusPresentation.verdict(verdictStatus)
    }
}

private extension BriefVerificationCoverage {
    var displayTitle: String {
        switch self {
        case .fullBrief: "Mapped from your brief"
        case .notCheckedAgainstFullBrief: "Not checked against your full brief"
        }
    }

    var symbolName: String {
        switch self {
        case .fullBrief: "doc.text.magnifyingglass"
        case .notCheckedAgainstFullBrief: "doc.questionmark"
        }
    }
}

private extension GeometryIntegrityStatus {
    var displayTitle: String {
        switch self {
        case .verifiedCorrect: "Verified correct"
        case .verifiedWrong: "Verified wrong"
        case .notVerifiable: "Could not verify"
        case .notAttempted: "Not attempted"
        case .notChecked: "Not checked"
        }
    }

    var symbolName: String {
        switch self {
        case .verifiedCorrect: "checkmark.circle.fill"
        case .verifiedWrong: "xmark.octagon.fill"
        case .notVerifiable: "questionmark.diamond.fill"
        case .notAttempted: "minus.circle.fill"
        case .notChecked: "circle.dashed"
        }
    }
}

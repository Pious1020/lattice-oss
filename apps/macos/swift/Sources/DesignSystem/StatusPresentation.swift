import SwiftUI

enum VerdictWitnessedness: Equatable, Sendable {
    case witnessed
    case unwitnessed
    case notApplicable

    var voiceOverDescription: String? {
        switch self {
        case .witnessed:
            "Witnessed: the instrument produced a reading."
        case .unwitnessed:
            "Unwitnessed: the instrument did not produce a reading."
        case .notApplicable:
            nil
        }
    }
}

enum VersionVerificationVerdict: Equatable, Sendable {
    case passed
    case failed
    case unverified(String)
    case notChecked
}

func versionVerificationVerdict(_ version: VersionRecord) -> VersionVerificationVerdict {
    if version.passed == false { return .failed }
    if version.passed == true && version.tier == "proven" { return .passed }
    if version.passed == true {
        return .unverified(version.tier?.uppercased() ?? "UNVERIFIED")
    }
    return .notChecked
}

struct StatusPresentation: Equatable, Sendable {
    let title: String
    let symbolName: String
    let help: String
    let isActive: Bool
    let witnessedness: VerdictWitnessedness

    init(
        title: String,
        symbolName: String,
        help: String,
        isActive: Bool,
        witnessedness: VerdictWitnessedness = .notApplicable
    ) {
        self.title = title
        self.symbolName = symbolName
        self.help = help
        self.isActive = isActive
        self.witnessedness = witnessedness
    }

    var voiceOverLabel: String {
        guard let witnessednessDescription = witnessedness.voiceOverDescription else {
            return title
        }
        return "\(title). \(witnessednessDescription)"
    }
    var voiceOverHint: String { help }

    static func version(_ version: VersionRecord) -> StatusPresentation {
        if version.verification != nil {
            return StatusPresentation(
                title: "Verification ledger",
                symbolName: "list.bullet.rectangle",
                help: "Review the separate verified, wrong, unverified, and not-attempted counts. No overall grade is assigned.",
                isActive: false
            )
        }
        if version.state == .refused || version.refusal != nil {
            return StatusPresentation(
                title: "Refused",
                symbolName: "hand.raised.fill",
                help: "The request was declined. Review the reason before revising it.",
                isActive: false
            )
        }
        if version.state == .partial || version.partial {
            return StatusPresentation(
                title: "Partial",
                symbolName: "circle.lefthalf.filled",
                help: "Only part of the requested result is available.",
                isActive: false
            )
        }
        if version.state == .missingGeometry {
            return StatusPresentation(
                title: "No model",
                symbolName: "cube.transparent",
                help: "The version finished without a viewable STL. The prior model remains visible.",
                isActive: false
            )
        }
        switch version.state {
        case .draft:
            return StatusPresentation(title: "Draft", symbolName: "square.and.pencil", help: "Not submitted.", isActive: false)
        case .connecting:
            return StatusPresentation(title: "Connecting", symbolName: "network", help: "Connecting to the configured runtime.", isActive: true)
        case .submitting:
            return StatusPresentation(title: "Submitting", symbolName: "arrow.up.circle", help: "Waiting for the server to accept this version.", isActive: true)
        case .accepted, .generating:
            return StatusPresentation(title: "Generating", symbolName: "gearshape.2", help: "The server is creating this version. Progress is not reported as a percentage.", isActive: true)
        case .recovering:
            return StatusPresentation(title: "Recovering", symbolName: "arrow.clockwise.circle", help: "The server is recovering this version.", isActive: true)
        case .watchingStopped:
            return StatusPresentation(title: "Not watching", symbolName: "eye.slash", help: "Local monitoring stopped. The server may continue.", isActive: false)
        case .finished:
            switch versionVerificationVerdict(version) {
            case .passed:
                return StatusPresentation(title: "Passed", symbolName: "checkmark.seal.fill", help: "Geometry integrity and every requirement mapped from the full brief were verified correct.", isActive: false)
            case .failed:
                let title = version.tier.map { "\($0.uppercased()) — validation failed" } ?? "Validation failed"
                return StatusPresentation(title: title, symbolName: "xmark.octagon.fill", help: "The run reported failure or at least one available verification check was verified wrong.", isActive: false)
            case let .unverified(tier):
                let help = tier == "MOCKUP"
                    ? "This output is an advisory mockup, not a proven engineering design."
                    : "Artifact existence does not prove dimensions, fit, strength, manufacturability, motion, or safety."
                return StatusPresentation(title: "\(tier) — requirements not verified", symbolName: "cube.transparent", help: help, isActive: false)
            case .notChecked:
                return StatusPresentation(title: "Not checked against full brief", symbolName: "questionmark.diamond.fill", help: "This result is neither a pass nor a failure because full-brief verification evidence is incomplete.", isActive: false)
            }
        case .needsAttention:
            return StatusPresentation(title: "Needs attention", symbolName: "exclamationmark.triangle.fill", help: "The version finished with an issue that needs review.", isActive: false)
        case .failed:
            return StatusPresentation(title: "Failed", symbolName: "xmark.octagon.fill", help: "The version could not be completed.", isActive: false)
        case .partial, .refused, .missingGeometry:
            preconditionFailure("Handled before state switch")
        case .unknown:
            return StatusPresentation(title: "Unknown", symbolName: "questionmark.circle", help: "The runtime reported an unfamiliar state.", isActive: false)
        }
    }

    static func evidence(_ evidence: EvidenceRecord) -> StatusPresentation {
        switch evidence.status.lowercased() {
        case "passed", "pass", "ok":
            StatusPresentation(
                title: "Passed",
                symbolName: "checkmark.circle.fill",
                help: "This check passed.",
                isActive: false,
                witnessedness: .witnessed
            )
        case "failed", "fail", "error":
            StatusPresentation(
                title: "Failed",
                symbolName: "xmark.circle.fill",
                help: "This check failed.",
                isActive: false,
                witnessedness: .witnessed
            )
        case "unverifiable":
            StatusPresentation(
                title: "Could not verify",
                symbolName: "circle.dashed",
                help: "The verifier did not produce a reading for this check.",
                isActive: false,
                witnessedness: .unwitnessed
            )
        case "warning", "partial":
            StatusPresentation(title: "Needs attention", symbolName: "exclamationmark.triangle.fill", help: "Review the check evidence.", isActive: false)
        default:
            StatusPresentation(title: evidence.status.capitalized, symbolName: "questionmark.circle", help: "The check status is not recognized by this build.", isActive: false)
        }
    }

    static func verdict(_ status: VerificationDispositionStatus) -> StatusPresentation {
        switch status {
        case .verifiedCorrect:
            StatusPresentation(
                title: "Verified correct",
                symbolName: "checkmark.circle.fill",
                help: "The measured evidence matched the expected requirement.",
                isActive: false,
                witnessedness: .witnessed
            )
        case .verifiedWrong:
            StatusPresentation(
                title: "Verified wrong",
                symbolName: "xmark.circle.fill",
                help: "The measured evidence contradicted the expected requirement.",
                isActive: false,
                witnessedness: .witnessed
            )
        case .notVerifiable:
            StatusPresentation(
                title: "Could not verify",
                symbolName: "circle.dashed",
                help: "The verifier did not produce a reading for this claim.",
                isActive: false,
                witnessedness: .unwitnessed
            )
        case .notAttempted:
            StatusPresentation(
                title: "Not attempted",
                symbolName: "circle",
                help: "The verifier did not run this check.",
                isActive: false,
                witnessedness: .unwitnessed
            )
        }
    }
}

struct StatusLabel: View {
    let presentation: StatusPresentation

    var body: some View {
        Label(presentation.title, systemImage: presentation.symbolName)
            .help(presentation.help)
            .accessibilityElement(children: .combine)
            .accessibilityLabel(presentation.voiceOverLabel)
            .accessibilityHint(presentation.voiceOverHint)
    }
}

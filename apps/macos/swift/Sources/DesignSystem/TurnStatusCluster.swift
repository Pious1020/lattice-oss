import SwiftUI

enum TurnPhase: String, Codable, CaseIterable, Sendable {
    case planning
    case building
    case verifying
    case done
    case failed

    var title: String {
        switch self {
        case .planning: "Planning"
        case .building: "Building"
        case .verifying: "Verifying"
        case .done: "Report"
        case .failed: "Aborted"
        }
    }

    var symbol: String {
        switch self {
        case .planning: "list.bullet.clipboard"
        case .building: "cube"
        case .verifying: "checkmark.shield"
        case .done: "checkmark.circle.fill"
        case .failed: "xmark.octagon.fill"
        }
    }
}

/// Presentation-only contract for Stream A's future usage and plan feed.
/// Unknown values stay nil; callers must never estimate token spend.
struct TurnTelemetry: Equatable, Sendable {
    var phase: TurnPhase
    var inputTokens: UInt64?
    var outputTokens: UInt64?
    var additionalCostUSD: Double?
    var completedSteps: Int?
    var totalSteps: Int?
    var beganAt: Date?
    var recordedElapsedSeconds: TimeInterval?
    var outcome: String?
    var reportedCostUSD: Double?

    init(
        phase: TurnPhase,
        inputTokens: UInt64?,
        outputTokens: UInt64?,
        additionalCostUSD: Double?,
        completedSteps: Int?,
        totalSteps: Int?,
        beganAt: Date?,
        recordedElapsedSeconds: TimeInterval?,
        outcome: String?,
        reportedCostUSD: Double? = nil
    ) {
        self.phase = phase
        self.inputTokens = inputTokens
        self.outputTokens = outputTokens
        self.additionalCostUSD = additionalCostUSD
        self.completedSteps = completedSteps
        self.totalSteps = totalSteps
        self.beganAt = beganAt
        self.recordedElapsedSeconds = recordedElapsedSeconds
        self.outcome = outcome
        self.reportedCostUSD = reportedCostUSD
    }

    var costUSD: Double? {
        guard let reportedCostUSD,
              reportedCostUSD.isFinite,
              reportedCostUSD >= 0
        else { return nil }
        return reportedCostUSD
    }

    var progress: Double? {
        guard let completedSteps, let totalSteps, totalSteps > 0 else { return nil }
        return min(max(Double(completedSteps) / Double(totalSteps), 0), 1)
    }

    var isTerminal: Bool { phase == .done || phase == .failed }

    func elapsed(at date: Date) -> TimeInterval? {
        if let recordedElapsedSeconds { return max(recordedElapsedSeconds, 0) }
        guard let beganAt else { return nil }
        return max(date.timeIntervalSince(beganAt), 0)
    }

    var consumedTokens: UInt64? {
        guard inputTokens != nil || outputTokens != nil else { return nil }
        let (total, overflow) = (inputTokens ?? 0).addingReportingOverflow(outputTokens ?? 0)
        return overflow ? UInt64.max : total
    }

    var operationCount: Int? {
        completedSteps.map { max($0, 0) }
    }
}

struct TurnStatusCluster: View {
    let telemetry: TurnTelemetry?
    let isActive: Bool
    let authoritativeLabel: String

    var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { timeline in
            VStack(alignment: .leading, spacing: LatticeMetrics.spacingS) {
                HStack(alignment: .firstTextBaseline, spacing: LatticeMetrics.spacingS) {
                    Label(phaseTitle, systemImage: phaseSymbol)
                        .latticeText(.section)
                    Spacer(minLength: LatticeMetrics.spacingS)
                    if let cost = telemetry?.costUSD {
                        Text(cost.formatted(.currency(code: "USD")))
                            .latticeText(.measurement)
                            .monospacedDigit()
                            .contentTransition(.numericText())
                            .accessibilityLabel("Reported turn cost \(cost.formatted(.currency(code: "USD")))")
                    }
                }

                Group {
                    if telemetry?.phase == .verifying,
                       let completed = telemetry?.completedSteps,
                       let total = telemetry?.totalSteps,
                       total > 0
                    {
                        Label(
                            "\(completed) of \(total) checks attempted",
                            systemImage: "checklist"
                        )
                        .latticeText(.secondary)
                        .foregroundStyle(LatticeTheme.secondary)
                        .accessibilityLabel("Verification checks attempted: \(completed) of \(total)")
                    } else if isActive {
                        HStack(spacing: LatticeMetrics.spacingXS) {
                            ProgressView()
                                .controlSize(.small)
                            Text("Work is active; completion is not yet measurable")
                                .foregroundStyle(LatticeTheme.secondary)
                        }
                        .latticeText(.secondary)
                        .accessibilityElement(children: .combine)
                    }
                }
                .tint(LatticeTheme.secondary)

                HStack(alignment: .firstTextBaseline, spacing: LatticeMetrics.spacingS) {
                    Text(detailText)
                        .foregroundStyle(LatticeTheme.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                    Spacer(minLength: LatticeMetrics.spacingS)
                    if let elapsed = elapsedText(at: timeline.date) {
                        Text(elapsed)
                            .foregroundStyle(LatticeTheme.secondary)
                            .monospacedDigit()
                            .fixedSize()
                    }
                }
                .latticeText(.secondary)

                if let usage = usageText {
                    Text(usage)
                        .latticeText(.caption)
                        .foregroundStyle(LatticeTheme.secondary)
                        .monospacedDigit()
                        .textSelection(.enabled)
                }
            }
            .padding(LatticeMetrics.spacingM)
            .latticeContentGroup(.thinMaterial)
            .accessibilityElement(children: .combine)
            .accessibilityLabel(accessibilitySummary(at: timeline.date))
        }
    }

    private var phaseTitle: String {
        telemetry?.phase.title ?? (isActive ? "In progress" : "Turn complete")
    }

    private var phaseSymbol: String {
        telemetry?.phase.symbol ?? (isActive ? "circle.dotted" : "checkmark.circle")
    }

    private var detailText: String {
        if let outcome = telemetry?.outcome, telemetry?.isTerminal == true { return outcome }
        return authoritativeLabel.isEmpty ? "Waiting for a server status update" : authoritativeLabel
    }

    private func elapsedText(at date: Date) -> String? {
        guard let elapsed = telemetry?.elapsed(at: date) else { return nil }
        return "elapsed \(duration(elapsed))"
    }

    private var usageText: String? {
        guard let telemetry else { return nil }
        var values: [String] = []
        if let tokens = telemetry.consumedTokens {
            values.append("\(tokens.formatted()) tokens consumed")
        }
        if let operations = telemetry.operationCount {
            values.append("\(operations.formatted()) operations recorded")
        }
        return values.isEmpty ? nil : values.joined(separator: " · ")
    }

    private func duration(_ seconds: TimeInterval) -> String {
        let value = Int(seconds.rounded())
        if value < 60 { return "\(value)s" }
        let minutes = value / 60
        let remainder = value % 60
        return remainder == 0 ? "\(minutes)m" : "\(minutes)m \(remainder)s"
    }

    private func accessibilitySummary(at date: Date) -> String {
        let cost = telemetry?.costUSD.map {
            " Reported cost \($0.formatted(.currency(code: "USD")))."
        } ?? ""
        let elapsed = elapsedText(at: date).map { " \($0)." } ?? ""
        let usage = usageText.map { " \($0)." } ?? ""
        return "\(phaseTitle). \(detailText).\(cost)\(elapsed)\(usage)"
    }
}

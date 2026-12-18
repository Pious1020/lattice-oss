import SwiftUI

@MainActor
struct SettingsView: View {
    private enum SaveFeedback {
        case saved(String)
        case failed(String)

        var symbolName: String {
            switch self {
            case .saved: "checkmark.circle"
            case .failed: "exclamationmark.triangle"
            }
        }

        var message: String {
            switch self {
            case let .saved(message), let .failed(message): message
            }
        }
    }

    @State private var baseURLText: String
    @State private var feedback: SaveFeedback?
    @AppStorage("lattice.appearance") private var appearance = "system"
    @AppStorage("lattice.assistant.effort") private var assistantEffort = "standard"
    @AppStorage("lattice.viewport.wireframeByDefault") private var wireframeByDefault = false
    @AppStorage("lattice.export.preferredFormat") private var preferredExportFormat = "step"

    private let environmentOverrideIsSet: Bool
    private let environmentOverrideIsValid: Bool

    init() {
        let defaults = UserDefaults.standard
        _baseURLText = State(
            initialValue: defaults.string(forKey: RuntimeEndpoint.defaultsKey)
                ?? RuntimeEndpoint.fallback
        )

        if let override = ProcessInfo.processInfo.environment["LATTICE_API_BASE_URL"] {
            environmentOverrideIsSet = true
            environmentOverrideIsValid = (try? RuntimeEndpoint.validate(override)) != nil
        } else {
            environmentOverrideIsSet = false
            environmentOverrideIsValid = false
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: LatticeMetrics.spacingM) {
                Image(systemName: "slider.horizontal.3")
                    .font(.system(size: 24, weight: .medium))
                    .foregroundStyle(LatticeTheme.secondary)
                    .frame(width: 44, height: 44)
                    .background(LatticeTheme.surfaceRaised, in: RoundedRectangle(cornerRadius: LatticeMetrics.radiusM))
                VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
                    Text("Lattice Settings")
                        .latticeText(.contextTitle)
                    Text("Customize appearance, assistant effort, viewport display, exports, and server connection.")
                        .foregroundStyle(LatticeTheme.secondary)
                }
                Spacer()
            }
            .padding(LatticeMetrics.spacingL)
            .background(LatticeTheme.windowBackground)

            Form {
            Section("Appearance") {
                Picker("Appearance", selection: $appearance) {
                    Text("System").tag("system")
                    Text("Light").tag("light")
                    Text("Dark").tag("dark")
                }
                .pickerStyle(.segmented)
                .tint(LatticeTheme.accent)
                Text("Changes apply to every Lattice window without changing model or verdict colors.")
                    .foregroundStyle(LatticeTheme.secondary)
            }

            Section("Assistant") {
                LabeledContent("Model", value: "Server selected")
                Picker("Default effort", selection: $assistantEffort) {
                    Text("Low").tag("low")
                    Text("Standard").tag("standard")
                    Text("High").tag("high")
                }
                Text("Effort controls the repair-attempt and token budgets sent with new turns. The server remains authoritative about the model and may enforce lower limits.")
                    .foregroundStyle(LatticeTheme.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            Section("Viewport") {
                Toggle("Show wireframe in new projects", isOn: $wireframeByDefault)
                Text("Dense meshes remain shaded when drawing every triangle edge would obscure the part.")
                    .foregroundStyle(LatticeTheme.secondary)
            }

            Section("Verification") {
                LabeledContent("Require full-brief evidence before Pass") {
                    Label("Locked on", systemImage: "lock.fill")
                        .foregroundStyle(LatticeTheme.secondary)
                }
                Text("This integrity policy is locked. Structural integrity alone can never promote a result to full-brief Pass.")
                    .foregroundStyle(LatticeTheme.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            Section("Export") {
                Picker("Preferred format", selection: $preferredExportFormat) {
                    Text("STEP").tag("step")
                    Text("STL").tag("stl")
                }
                Text("The preferred format is listed first when a result provides both. Availability still comes from the server.")
                    .foregroundStyle(LatticeTheme.secondary)
            }

            Section("Server") {
                LabeledContent("API base URL") {
                    TextField("Server address", text: $baseURLText)
                        .frame(minWidth: 300)
                        .accessibilityLabel("API base URL")
                        .onSubmit(save)
                        .onChange(of: baseURLText) { _, _ in feedback = nil }
                }

                Text("Use an HTTPS address, or HTTP for localhost and other loopback addresses.")
                    .foregroundStyle(LatticeTheme.secondary)

                if environmentOverrideIsSet {
                    Label(
                        environmentOverrideIsValid
                            ? "LATTICE_API_BASE_URL is set and currently overrides the saved "
                                + "address. Saving here does not change that environment value."
                            : "LATTICE_API_BASE_URL is set but is not a valid server address. "
                                + "It still overrides the saved address until the environment "
                                + "value is corrected or removed.",
                        systemImage: environmentOverrideIsValid
                            ? "arrow.triangle.branch"
                            : "exclamationmark.triangle"
                    )
                    .fixedSize(horizontal: false, vertical: true)
                }

                if let feedback {
                    Label(feedback.message, systemImage: feedback.symbolName)
                        .foregroundStyle(feedbackColor(feedback))
                        .fixedSize(horizontal: false, vertical: true)
                }

                HStack {
                    Spacer()
                    Button("Save Server Address", action: save)
                        .buttonStyle(.bordered)
                        .tint(LatticeTheme.secondary)
                }
            }

            Section("Privacy") {
                Label("Only the nonsecret server address is saved", systemImage: "lock.shield")
                Text(
                    "This setting never requests, displays, or stores a model provider API key. "
                        + "Existing workspace connections remain unchanged after saving."
                )
                    .foregroundStyle(LatticeTheme.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            }
            .formStyle(.grouped)
        }
        .background(LatticeTheme.windowBackground)
        .frame(minWidth: 680, idealWidth: 740, minHeight: 620, idealHeight: 700)
        .navigationTitle("Settings")
    }

    private func feedbackColor(_ feedback: SaveFeedback) -> Color {
        switch feedback {
        case .saved: LatticeTheme.success
        case .failed: LatticeTheme.failure
        }
    }

    private func save() {
        let candidate = baseURLText.trimmingCharacters(in: .whitespacesAndNewlines)
        do {
            let validated = try RuntimeEndpoint.validate(candidate)
            try RuntimeEndpoint.save(validated.absoluteString)
            baseURLText = validated.absoluteString
            feedback = .saved(
                environmentOverrideIsSet
                    ? "Saved for future use. LATTICE_API_BASE_URL remains in control for this process."
                    : "Saved. New workspace connections use this address."
            )
        } catch {
            feedback = .failed(error.localizedDescription)
        }
    }
}

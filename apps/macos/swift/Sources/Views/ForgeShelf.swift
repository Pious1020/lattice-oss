import SwiftUI

struct ForgeShelf: View {
    @ObservedObject var store: WorkspaceStore
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @Environment(\.latticeTextScale) private var textScale
    @State private var referenceDropTargeted = false
    @FocusState private var briefFocused: Bool
    @Namespace private var glassNamespace

    var body: some View {
        shelfSurface
            .padding(.horizontal, LatticeMetrics.spacingM)
            .padding(.top, LatticeMetrics.spacingXS)
            .padding(.bottom, LatticeMetrics.spacingS)
            .frame(maxWidth: store.shelfExpanded ? expandedMaximumWidth : 820)
            .overlay {
                if referenceDropTargeted {
                    ZStack {
                        ConcentricRectangle()
                            .fill(
                                Color(nsColor: .controlBackgroundColor)
                                    .opacity(usesOpaqueShelf ? 1 : 0.94)
                            )
                        ConcentricRectangle()
                            .stroke(
                                LatticeTheme.secondary,
                                style: StrokeStyle(lineWidth: 2, dash: [8, 6])
                            )
                        Label("Attach reference files", systemImage: "paperclip")
                            .latticeText(.section)
                            .padding(LatticeMetrics.spacingS)
                    }
                    .padding(.horizontal, LatticeMetrics.spacingM)
                    .allowsHitTesting(false)
                    .accessibilityElement(children: .combine)
                    .accessibilityLabel("Forge Shelf reference file drop target")
                }
            }
            .frame(maxWidth: .infinity, alignment: .top)
            .animation(
                (reduceMotion || Goal9Fixture.forcesAccessibilityPresentation)
                    ? nil
                    : .snappy(duration: 0.32),
                value: store.shelfExpanded
            )
            .onChange(of: store.forgeFocusGeneration) {
                briefFocused = true
            }
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Forge Shelf")
            .accessibilityHint(
                "Describe a design or change, attach reference files, and explicitly create one version."
            )
            .dropDestination(for: URL.self) { urls, _ in
                guard !urls.isEmpty,
                      urls.allSatisfy(WorkspaceStore.isSupportedAttachment)
                else {
                    store.inlineError = "Drop regular reference files on the Forge Shelf. Drop STL models on the Stage to open them directly."
                    return false
                }
                store.addAttachments(urls)
                return store.inlineError == nil
            } isTargeted: { targeted in
                guard targeted != referenceDropTargeted else { return }
                referenceDropTargeted = targeted
                if targeted {
                    store.announce("Forge Shelf ready to attach reference files")
                }
            }
    }

    private var usesOpaqueShelf: Bool {
        reduceTransparency || Goal9Fixture.forcesAccessibilityPresentation
    }

    @ViewBuilder
    private var shelfSurface: some View {
        if usesOpaqueShelf {
            shelfContent
                .background(
                    LatticeTheme.controlBackground,
                    in: ConcentricRectangle()
                )
                .overlay {
                    ConcentricRectangle()
                        .stroke(
                            LatticeTheme.separator,
                            lineWidth: LatticeMetrics.hairline
                        )
                }
        } else {
            GlassEffectContainer(spacing: LatticeMetrics.spacingXS) {
                shelfContent
                    .glassEffect(
                        .regular.interactive(),
                        in: .rect(corners: .concentric)
                    )
                    .glassEffectID("forge-shelf", in: glassNamespace)
                    .glassEffectTransition(
                        reduceMotion ? .identity : .matchedGeometry
                    )
            }
        }
    }

    @ViewBuilder
    private var shelfContent: some View {
        if store.shelfExpanded {
            expandedShelf
        } else {
            compactShelf
        }
    }

    private var compactShelf: some View {
        HStack(spacing: LatticeMetrics.spacingXS) {
            Button {
                store.perform { await $0.chooseAttachments() }
            } label: {
                Image(systemName: "paperclip")
            }
            .buttonStyle(.borderless)
            .frame(
                minWidth: LatticeMetrics.controlMinimum,
                minHeight: LatticeMetrics.controlMinimum
            )
            .help("Attach Files…")
            .accessibilityLabel("Attach Files")

            TextField(store.briefPlaceholder, text: $store.draftBrief)
                .textFieldStyle(.plain)
                .focused($briefFocused)
                .accessibilityLabel(store.briefPlaceholder)
                .accessibilityHint("Press Command-L to expand the Forge Shelf. Press Command-Return to create explicitly.")

            if let active = store.activeVersion {
                HStack(spacing: LatticeMetrics.spacingXXS) {
                    ProgressView().controlSize(.small)
                    Text(StatusPresentation.version(active).title)
                }
                .fixedSize()
                .accessibilityElement(children: .combine)
            } else {
                createButton
            }

            Button {
                store.shelfExpanded = true
                briefFocused = true
            } label: {
                Image(systemName: "chevron.down")
            }
            .buttonStyle(.borderless)
            .frame(
                minWidth: LatticeMetrics.controlMinimum,
                minHeight: LatticeMetrics.controlMinimum
            )
            .help("Expand Forge Shelf")
            .accessibilityLabel("Expand Forge Shelf")
        }
        .padding(.vertical, LatticeMetrics.spacingXS)
        .padding(.horizontal, LatticeMetrics.spacingS)
    }

    private var expandedShelf: some View {
        VStack(alignment: .leading, spacing: LatticeMetrics.spacingS) {
            HStack(alignment: .firstTextBaseline) {
                Text(store.briefPlaceholder)
                    .latticeText(.section)
                Spacer()
                if let active = store.activeVersion {
                    StatusLabel(presentation: StatusPresentation.version(active))
                        .foregroundStyle(.secondary)
                        .latticeText(.secondary)
                }
                Button("Collapse") {
                    briefFocused = false
                    store.collapseForgeShelf()
                }
                .buttonStyle(.borderless)
                .keyboardShortcut(.escape, modifiers: [])
            }

            TextEditor(text: $store.draftBrief)
                .focused($briefFocused)
                .frame(minHeight: editorMinimumHeight, maxHeight: 190 * textScale)
                .scrollContentBackground(.hidden)
                .scrollEdgeEffectStyle(.automatic, for: .top)
                .accessibilityLabel(store.briefPlaceholder)
                .accessibilityHint("Write the complete brief. This text is preserved until the server accepts it.")

            if !store.attachments.isEmpty {
                VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
                    Text("Attachments")
                        .latticeText(.section)
                    ForEach(store.attachments) { attachment in
                        HStack(spacing: LatticeMetrics.spacingXS) {
                            Label(attachment.displayName, systemImage: "doc")
                                .lineLimit(2)
                                .truncationMode(.middle)
                            Spacer()
                            if let byteCount = attachment.byteCount {
                                Text(ByteCountFormatter.string(
                                    fromByteCount: Int64(byteCount),
                                    countStyle: .file
                                ))
                                .foregroundStyle(.secondary)
                                .latticeText(.caption)
                            }
                            Button("Reveal") { store.revealAttachment(id: attachment.id) }
                                .buttonStyle(.borderless)
                            Button {
                                store.removeAttachment(id: attachment.id)
                            } label: {
                                Image(systemName: "xmark")
                            }
                            .buttonStyle(.borderless)
                            .help("Remove \(attachment.displayName)")
                            .accessibilityLabel("Remove \(attachment.displayName)")
                        }
                        .accessibilityElement(children: .contain)
                    }
                }
            }

            HStack {
                Button("Attach Files…") {
                    store.perform { await $0.chooseAttachments() }
                }
                Button("Import STL…") {
                    store.perform { await $0.importSTLFromPanel() }
                }
            }

            DisclosureGroup("Starting Point") {
                Picker("Starting Point", selection: $store.startingPoint) {
                    ForEach(StartingPoint.allCases) { startingPoint in
                        VStack(alignment: .leading) {
                            Text(startingPoint.title)
                            Text(startingPoint.explanation)
                        }
                        .tag(startingPoint)
                    }
                }
                .pickerStyle(.radioGroup)
                .accessibilityHint("General is the default. Choose a proven family only when it matches the intended object.")
            }

            DisclosureGroup("Generation and manufacturing") {
                Text("The brief and listed attachments are sent to the configured Lattice server only after Create. Generated geometry can be incomplete or incorrect; verify evidence before manufacturing.")
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }

            if let inlineError = store.inlineError {
                Label(inlineError, systemImage: "exclamationmark.triangle")
                    .foregroundStyle(.primary)
                    .textSelection(.enabled)
                    .accessibilityLabel("Cannot create. \(inlineError)")
            } else if let disabledReason = store.submitDisabledReason, !store.canSubmit {
                Text(disabledReason)
                    .foregroundStyle(.secondary)
                    .latticeText(.caption)
            }

            HStack {
                Button("Collapse") {
                    briefFocused = false
                    store.collapseForgeShelf()
                }
                .buttonStyle(.borderless)

                Spacer()

                if let active = store.activeVersion {
                    HStack(spacing: LatticeMetrics.spacingXS) {
                        ProgressView().controlSize(.small)
                        StatusLabel(presentation: StatusPresentation.version(active))
                    }
                } else {
                    createButton
                }
            }
        }
        .padding(LatticeMetrics.spacingM)
    }

    private var createButton: some View {
        Button(store.createActionTitle) {
            store.perform { await $0.submit() }
        }
        .buttonStyle(.glass)
        .disabled(!store.canSubmit)
        .help(store.submitDisabledReason ?? "Create exactly one immutable version.")
        .accessibilityHint(store.submitDisabledReason ?? "Creates exactly one immutable version after explicit activation.")
    }

    private var expandedMaximumWidth: Double {
        textScale >= 1.2 ? 920 : 760
    }

    private var editorMinimumHeight: Double {
        textScale >= 1.2 ? 120 : 88
    }
}

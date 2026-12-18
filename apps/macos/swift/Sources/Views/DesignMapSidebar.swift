import SwiftUI

enum DesignMapSearch {
    static func matches(_ text: String, queries: [String]) -> Bool {
        let searchableTokens = tokens(in: text)
        let queryTokens = queries.flatMap { tokens(in: $0) }
        guard !queryTokens.isEmpty else { return true }
        return queryTokens.allSatisfy { queryToken in
            searchableTokens.contains { candidate in
                candidate.hasPrefix(queryToken)
            }
        }
    }

    private static func tokens(in value: String) -> [String] {
        value
            .folding(
                options: [.caseInsensitive, .diacriticInsensitive],
                locale: .current
            )
            .split { !$0.isLetter && !$0.isNumber }
            .map(String.init)
    }
}

private enum DesignMapCategory: String, CaseIterable, Identifiable {
    case project
    case objects
    case versions
    case evidence
    case exports

    var id: String { rawValue }

    var title: String {
        switch self {
        case .project: "Project"
        case .objects: "Objects"
        case .versions: "Versions"
        case .evidence: "Evidence"
        case .exports: "Exports"
        }
    }

    var symbolName: String {
        switch self {
        case .project: "folder"
        case .objects: "cube"
        case .versions: "point.3.connected.trianglepath.dotted"
        case .evidence: "checkmark.seal"
        case .exports: "square.and.arrow.up"
        }
    }
}

struct DesignMapSidebar: View {
    @ObservedObject var store: WorkspaceStore
    @Binding var searchText: String

    @State private var selectedCategory: DesignMapCategory?
    @State private var filterText = ""
    @State private var hideEmptyGroups = false
    @State private var expandedCategories = Set(DesignMapCategory.allCases)

    var body: some View {
        VStack(spacing: 0) {
            categoryStrip
            Divider()
            sidebarSearch
            Divider()
            outline
            Divider()
            filterBar
        }
        .foregroundStyle(LatticeTheme.label)
        .background {
            ZStack {
                LatticeTheme.surfaceRecessed
                Rectangle()
                    .fill(.thinMaterial)
                    .opacity(0.14)
            }
        }
        .navigationTitle("Design Map")
    }

    private var categoryStrip: some View {
        HStack(spacing: LatticeMetrics.spacingXXS) {
            ForEach(DesignMapCategory.allCases) { category in
                Button {
                    selectedCategory = selectedCategory == category ? nil : category
                    expandedCategories.insert(category)
                } label: {
                    Image(systemName: category.symbolName)
                        .font(.system(size: 12, weight: .regular))
                        .frame(maxWidth: .infinity, minHeight: 28)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .foregroundStyle(selectedCategory == category ? LatticeTheme.accent : LatticeTheme.secondary)
                .background(
                    selectedCategory == category ? LatticeTheme.surfaceRaised : .clear,
                    in: RoundedRectangle(cornerRadius: LatticeMetrics.radiusS, style: .continuous)
                )
                .help("Show \(category.title)")
                .accessibilityLabel(category.title)
                .accessibilityAddTraits(selectedCategory == category ? [.isSelected, .isButton] : .isButton)
            }
        }
        .padding(.horizontal, LatticeMetrics.spacingS)
        .padding(.vertical, LatticeMetrics.spacingXS)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Design Map categories")
    }

    private var sidebarSearch: some View {
        HStack(spacing: LatticeMetrics.spacingXS) {
            Image(systemName: "magnifyingglass")
                .foregroundStyle(LatticeTheme.secondary)
                .accessibilityHidden(true)
            TextField("Search design map", text: $searchText)
                .textFieldStyle(.plain)
                .accessibilityLabel("Search design map")
            if !searchText.isEmpty {
                Button {
                    searchText = ""
                } label: {
                    Image(systemName: "xmark.circle.fill")
                }
                .buttonStyle(.plain)
                .foregroundStyle(LatticeTheme.tertiary)
                .help("Clear search")
                .accessibilityLabel("Clear Search")
            }
        }
        .padding(.horizontal, LatticeMetrics.spacingS)
        .frame(minHeight: 28)
        .background(
            LatticeTheme.surfaceRaised,
            in: RoundedRectangle(cornerRadius: LatticeMetrics.radiusM, style: .continuous)
        )
        .padding(.horizontal, LatticeMetrics.spacingS)
        .padding(.top, LatticeMetrics.spacingS)
        .padding(.bottom, LatticeMetrics.spacingM)
    }

    private var outline: some View {
        List(selection: $store.selectedItems) {
            if categoryIsVisible(.project), projectMatchesQueries {
                navigatorRow(
                    title: store.designName,
                    subtitle: store.versions.isEmpty
                        ? "Empty design"
                        : "\(store.versions.count) \(store.versions.count == 1 ? "version" : "versions")",
                    symbolName: "doc.badge.gearshape",
                    color: LatticeTheme.secondary,
                    isSelected: store.selectedItems.contains(.design)
                )
                .tag(WorkspaceSelection.design)
                .contextMenu {
                    Button("Focus Assistant") { store.focusAssistantComposer() }
                    Button("Inspect Evidence") { store.showEvidence() }
                }
            }

            if categoryIsVisible(.objects), shouldShowGroup(.objects, itemCount: filteredObjects.count) {
                DisclosureGroup(isExpanded: expansionBinding(for: .objects)) {
                    if filteredObjects.isEmpty {
                        EmptyMapRow(symbolName: "square.3.layers.3d.slash", title: emptyTitle("objects"))
                    } else {
                        ForEach(filteredObjects) { object in
                            let selection = WorkspaceSelection.object(object.id, versionID: store.selectedVersion?.id)
                            navigatorRow(
                                title: object.name,
                                subtitle: objectSubtitle(object),
                                symbolName: object.quantity > 1 ? "square.3.layers.3d" : "cube",
                                color: LatticeTheme.secondary,
                                isSelected: store.selectedItems.contains(selection)
                            )
                            .tag(selection)
                            .contextMenu {
                                Button("Inspect Object") {
                                    store.selection = selection
                                    store.showEvidence()
                                }
                            }
                        }
                    }
                } label: {
                    folderLabel("Objects", symbolName: "folder")
                }
            }

            if categoryIsVisible(.versions), shouldShowGroup(.versions, itemCount: filteredVersions.count) {
                DisclosureGroup(isExpanded: expansionBinding(for: .versions)) {
                    if filteredVersions.isEmpty {
                        EmptyMapRow(symbolName: "point.3.connected.trianglepath.dotted", title: emptyTitle("versions"))
                    } else {
                        ForEach(filteredVersions) { version in
                            let status = StatusPresentation.version(version)
                            navigatorRow(
                                title: version.displayName,
                                subtitle: status.title,
                                symbolName: status.symbolName,
                                color: versionColor(version),
                                isActive: status.isActive,
                                isSelected: store.selectedItems.contains(
                                    .version(version.id)
                                )
                            )
                            .tag(WorkspaceSelection.version(version.id))
                            .contextMenu {
                                Button("Inspect Evidence") {
                                    store.selection = .version(version.id)
                                    store.showEvidence()
                                }
                                if version.state.isActive, version.runID != nil {
                                    Button("Stop Watching") {
                                        store.selection = .version(version.id)
                                        store.perform { await $0.stopWatching() }
                                    }
                                }
                                Button("Try Again") {
                                    store.selection = .version(version.id)
                                    store.perform { await $0.tryAgain() }
                                }
                                .disabled(!store.isTryAgainReproducible(versionID: version.id))
                            }
                        }
                    }
                } label: {
                    folderLabel("Versions", symbolName: "folder")
                }
            }

            if categoryIsVisible(.evidence), shouldShowGroup(.evidence, itemCount: filteredEvidence.count) {
                DisclosureGroup(isExpanded: expansionBinding(for: .evidence)) {
                    if filteredEvidence.isEmpty {
                        EmptyMapRow(symbolName: "checkmark.seal", title: emptyTitle("evidence"))
                    } else if let version = store.selectedVersion {
                        ForEach(filteredEvidence) { evidence in
                            let status = StatusPresentation.evidence(evidence)
                            let selection = WorkspaceSelection.evidence(
                                evidence.id,
                                versionID: version.id
                            )
                            navigatorRow(
                                title: evidence.requirement,
                                subtitle: status.title,
                                symbolName: status.symbolName,
                                color: evidenceColor(status),
                                isSelected: store.selectedItems.contains(selection)
                            )
                            .tag(selection)
                            .contextMenu {
                                Button("Inspect Evidence") {
                                    store.selection = .evidence(evidence.id, versionID: version.id)
                                    store.showEvidence()
                                }
                            }
                        }
                    }
                } label: {
                    folderLabel("Evidence", symbolName: "folder")
                }
            }

            if categoryIsVisible(.exports), shouldShowGroup(.exports, itemCount: filteredArtifacts.count) {
                DisclosureGroup(isExpanded: expansionBinding(for: .exports)) {
                    if filteredArtifacts.isEmpty {
                        EmptyMapRow(symbolName: "square.and.arrow.up", title: emptyTitle("exports"))
                    } else if let version = store.selectedVersion {
                        ForEach(filteredArtifacts) { artifact in
                            let selection = WorkspaceSelection.export(
                                artifact.id,
                                versionID: version.id
                            )
                            navigatorRow(
                                title: artifact.name,
                                subtitle: artifactSubtitle(artifact),
                                symbolName: artifact.isSTL ? "cube" : "doc",
                                color: LatticeTheme.secondary,
                                isSelected: store.selectedItems.contains(selection)
                            )
                            .tag(selection)
                            .contextMenu {
                                if artifact.isSTL {
                                    Button("View") {
                                        store.selection = .export(artifact.id, versionID: version.id)
                                        store.perform { await $0.viewSelectedArtifact() }
                                    }
                                }
                                Button("Save As…") {
                                    store.selection = .export(artifact.id, versionID: version.id)
                                    store.perform { await $0.saveSelectedArtifact() }
                                }
                                Button("Reveal in Finder") {
                                    store.selection = .export(artifact.id, versionID: version.id)
                                    store.revealSelectedArtifact()
                                }
                                .disabled(artifact.savedBookmarkData == nil)
                            }
                        }
                    }
                } label: {
                    folderLabel("Exports", symbolName: "folder")
                }
            }
        }
        .listStyle(.sidebar)
        .transaction { transaction in
            transaction.animation = nil
        }
        .tint(LatticeTheme.accent)
        .accessibilityLabel("Design Map")
        .accessibilityHint("Navigate the project outline. Use disclosure triangles to show or hide each category.")
    }

    private var filterBar: some View {
        HStack(spacing: LatticeMetrics.spacingXS) {
            Menu {
                Button("Focus Assistant") { store.focusAssistantComposer() }
                Button("Import STL…") { store.perform { await $0.importSTLFromPanel() } }
            } label: {
                Image(systemName: "plus")
                    .frame(width: 20, height: 20)
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .help("Add to this design")
            .accessibilityLabel("Add to Design")

            HStack(spacing: LatticeMetrics.spacingXS) {
                Image(systemName: "line.3.horizontal.decrease")
                    .foregroundStyle(LatticeTheme.tertiary)
                    .accessibilityHidden(true)
                TextField("Filter", text: $filterText)
                    .textFieldStyle(.plain)
                    .accessibilityLabel("Filter visible navigator items")
                if !filterText.isEmpty {
                    Button {
                        filterText = ""
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(LatticeTheme.tertiary)
                    .help("Clear filter")
                    .accessibilityLabel("Clear Filter")
                }
            }
            .padding(.horizontal, LatticeMetrics.spacingXS)
            .frame(minHeight: 22)
            .background(
                LatticeTheme.surfaceRaised,
                in: RoundedRectangle(cornerRadius: LatticeMetrics.radiusM, style: .continuous)
            )

            Button {
                hideEmptyGroups.toggle()
            } label: {
                Image(systemName: hideEmptyGroups ? "line.3.horizontal.decrease.circle.fill" : "line.3.horizontal.decrease.circle")
                    .frame(width: 20, height: 20)
            }
            .buttonStyle(.plain)
            .foregroundStyle(hideEmptyGroups ? LatticeTheme.label : LatticeTheme.secondary)
            .help(hideEmptyGroups ? "Show empty groups" : "Hide empty groups")
            .accessibilityLabel(hideEmptyGroups ? "Show Empty Groups" : "Hide Empty Groups")
        }
        .padding(.horizontal, LatticeMetrics.spacingS)
        .padding(.vertical, LatticeMetrics.spacingXS)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Navigator filter bar")
    }

    private func navigatorRow(
        title: String,
        subtitle: String,
        symbolName: String,
        color: Color,
        isActive: Bool = false,
        isSelected: Bool = false
    ) -> some View {
        Label {
            VStack(alignment: .leading, spacing: LatticeMetrics.spacingXXS) {
                Text(title)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Text(subtitle)
                    .font(.caption)
                    .foregroundStyle(LatticeTheme.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
        } icon: {
            ZStack {
                Image(systemName: symbolName)
                    .symbolRenderingMode(.monochrome)
                    .foregroundStyle(color)
                if isActive {
                    ProgressView()
                        .controlSize(.mini)
                        .offset(x: 7, y: 7)
                        .accessibilityHidden(true)
                }
            }
        }
        .overlay(alignment: .leading) {
            if isSelected {
                Capsule()
                    .fill(LatticeTheme.accent)
                    .frame(width: 2, height: 18)
                    .offset(x: -6)
                    .accessibilityHidden(true)
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(title), \(subtitle)")
    }

    private func folderLabel(_ title: String, symbolName: String) -> some View {
        Label(title, systemImage: symbolName)
            .symbolRenderingMode(.monochrome)
            .foregroundStyle(LatticeTheme.secondary)
            .accessibilityLabel("\(title) folder")
    }

    private func expansionBinding(for category: DesignMapCategory) -> Binding<Bool> {
        Binding(
            get: { expandedCategories.contains(category) },
            set: { expanded in
                if expanded {
                    expandedCategories.insert(category)
                } else {
                    expandedCategories.remove(category)
                }
            }
        )
    }

    private func categoryIsVisible(_ category: DesignMapCategory) -> Bool {
        selectedCategory == nil || selectedCategory == category
    }

    private func shouldShowGroup(_ category: DesignMapCategory, itemCount: Int) -> Bool {
        categoryIsVisible(category) && (!hideEmptyGroups || itemCount > 0)
    }

    private var projectMatchesQueries: Bool {
        matchesQueries("\(store.designName) project design")
    }

    private var filteredObjects: [DesignObjectRecord] {
        (store.selectedVersion?.objects ?? []).filter { object in
            matchesQueries(
                [object.name, object.kind, object.material, object.specification]
                    .compactMap { $0 }
                    .joined(separator: " ")
            )
        }
    }

    private var filteredVersions: [VersionRecord] {
        store.versions.reversed().filter { version in
            matchesQueries(
                [
                    version.displayName,
                    version.intent,
                    StatusPresentation.version(version).title,
                    version.history?.status,
                    version.history?.branch,
                    version.history?.commitOID,
                ]
                .compactMap { $0 }
                .joined(separator: " ")
            )
        }
    }

    private var filteredEvidence: [EvidenceRecord] {
        (store.selectedVersion?.evidence ?? []).filter { evidence in
            matchesQueries(
                [evidence.requirement, evidence.status, evidence.message, evidence.suggestedFix]
                    .compactMap { $0 }
                    .joined(separator: " ")
            )
        }
    }

    private var filteredArtifacts: [ArtifactRecord] {
        let artifacts = (store.selectedVersion?.artifacts ?? []).filter { artifact in
            matchesQueries("\(artifact.name) \(artifact.kind) \(artifact.availability.rawValue)")
        }
        let preferred = UserDefaults.standard.string(
            forKey: "lattice.export.preferredFormat"
        ) ?? "step"
        return artifacts.sorted { left, right in
            let leftPreferred = exportFormat(left) == preferred
            let rightPreferred = exportFormat(right) == preferred
            if leftPreferred != rightPreferred { return leftPreferred }
            return left.name.localizedStandardCompare(right.name) == .orderedAscending
        }
    }

    private func exportFormat(_ artifact: ArtifactRecord) -> String {
        artifact.isSTL ? "stl" : artifact.kind.lowercased()
    }

    private func matchesQueries(_ text: String) -> Bool {
        DesignMapSearch.matches(text, queries: [searchText, filterText])
    }

    private func emptyTitle(_ noun: String) -> String {
        searchText.isEmpty && filterText.isEmpty ? "No \(noun) available" : "No matching \(noun)"
    }

    private func objectSubtitle(_ object: DesignObjectRecord) -> String {
        var values = [object.kind]
        if object.quantity > 1 { values.append("Quantity \(object.quantity)") }
        if let material = object.material { values.append(material) }
        return values.joined(separator: " · ")
    }

    private func artifactSubtitle(_ artifact: ArtifactRecord) -> String {
        var values = [
            artifact.kind.uppercased(),
            artifact.availability.rawValue.replacingOccurrences(of: "_", with: " ").capitalized,
        ]
        if let byteCount = artifact.byteCount {
            values.append(ByteCountFormatter.string(fromByteCount: Int64(byteCount), countStyle: .file))
        }
        return values.joined(separator: " · ")
    }

    private func versionColor(_ version: VersionRecord) -> Color {
        let presentation = StatusPresentation.version(version)
        if presentation.isActive { return LatticeTheme.secondary }
        switch versionVerificationVerdict(version) {
        case .passed: return LatticeTheme.success
        case .failed: return LatticeTheme.failure
        case .unverified, .notChecked: return LatticeTheme.secondary
        }
    }

    private func evidenceColor(_ presentation: StatusPresentation) -> Color {
        switch presentation.witnessedness {
        case .witnessed where presentation.title == "Passed": LatticeTheme.success
        case .witnessed: LatticeTheme.failure
        case .unwitnessed, .notApplicable: LatticeTheme.secondary
        }
    }
}

private struct EmptyMapRow: View {
    let symbolName: String
    let title: String

    var body: some View {
        Label(title, systemImage: symbolName)
            .foregroundStyle(LatticeTheme.secondary)
            .accessibilityLabel(title)
    }
}

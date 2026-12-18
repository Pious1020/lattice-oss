import AppKit
import Foundation
import UniformTypeIdentifiers

enum NativeFileWorkflowError: LocalizedError, Sendable {
    case bookmarkCreation(String)
    case bookmarkResolution(String)
    case staleBookmark(String)
    case readFailed(String)
    case writeFailed(String)
    case unsupportedType(String)
    case limitExceeded(String)

    var errorDescription: String? {
        switch self {
        case let .bookmarkCreation(name): "Lattice could not retain permission for \(name)."
        case let .bookmarkResolution(name): "Lattice can no longer locate \(name)."
        case let .staleBookmark(name): "The saved reference for \(name) is stale. Choose the file again."
        case let .readFailed(name): "Lattice could not read \(name)."
        case let .writeFailed(name): "Lattice could not save \(name)."
        case let .unsupportedType(name): "\(name) is not a supported file type for this action."
        case let .limitExceeded(message): message
        }
    }
}

@MainActor
enum NativeFilePanels {
    static func chooseAttachments() async -> [URL] {
        let panel = NSOpenPanel()
        panel.title = "Attach reference files or folders"
        panel.prompt = "Attach"
        panel.canChooseDirectories = true
        panel.canChooseFiles = true
        panel.allowsMultipleSelection = true
        panel.resolvesAliases = true
        var allowedTypes: [UTType] = [.image, .pdf, .plainText, .stereolithography, .json, .latticeProject]
        for fileExtension in ["step", "stp", "md"] {
            if let type = UTType(filenameExtension: fileExtension) {
                allowedTypes.append(type)
            }
        }
        panel.allowedContentTypes = allowedTypes
        let response = await run(panel)
        return response == .OK ? attachmentFiles(from: panel.urls) : []
    }

    private static func attachmentFiles(from selections: [URL]) -> [URL] {
        var files: [URL] = []
        for selection in selections {
            guard files.count <= 8 else { break }
            let values = try? selection.resourceValues(forKeys: [.isDirectoryKey])
            let isProjectPackage = selection.pathExtension.lowercased() == "latticeproject"
            guard values?.isDirectory == true, !isProjectPackage else {
                files.append(selection)
                continue
            }

            guard let enumerator = FileManager.default.enumerator(
                at: selection,
                includingPropertiesForKeys: [.isRegularFileKey, .isSymbolicLinkKey],
                options: [.skipsHiddenFiles, .skipsPackageDescendants]
            ) else { continue }

            while let candidate = enumerator.nextObject() as? URL, files.count <= 8 {
                let candidateValues = try? candidate.resourceValues(forKeys: [
                    .isRegularFileKey,
                    .isSymbolicLinkKey,
                ])
                guard candidateValues?.isRegularFile == true,
                      candidateValues?.isSymbolicLink != true,
                      AttachmentPolicy.accepts(candidate)
                else { continue }
                files.append(candidate)
            }
        }
        return files
    }

    static func chooseSTLFiles() async -> [URL] {
        let panel = NSOpenPanel()
        panel.title = "Import STL"
        panel.prompt = "Import"
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.allowsMultipleSelection = true
        panel.resolvesAliases = true
        panel.allowedContentTypes = [.stereolithography]
        let response = await run(panel)
        return response == .OK ? panel.urls : []
    }

    static func chooseProject() async -> URL? {
        let panel = NSOpenPanel()
        panel.title = "Open Lattice Project"
        panel.prompt = "Open"
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.allowsMultipleSelection = false
        panel.allowedContentTypes = [.latticeProject]
        let response = await run(panel)
        return response == .OK ? panel.url : nil
    }

    static func saveDestination(suggestedName: String, contentType: UTType?) async -> URL? {
        let panel = NSSavePanel()
        panel.title = "Save Export"
        panel.prompt = "Save"
        panel.nameFieldStringValue = suggestedName
        if let contentType {
            panel.allowedContentTypes = [contentType]
        }
        let response = await run(panel)
        return response == .OK ? panel.url : nil
    }

    private static func run(_ panel: NSSavePanel) async -> NSApplication.ModalResponse {
        let session = NativePanelSession(panel: panel)
        return await withTaskCancellationHandler {
            await withCheckedContinuation { continuation in
                session.begin(continuation)
            }
        } onCancel: {
            Task { @MainActor in
                session.cancel()
            }
        }
    }
}

@MainActor
private final class NativePanelSession: @unchecked Sendable {
    private weak var panel: NSSavePanel?
    private var continuation: CheckedContinuation<NSApplication.ModalResponse, Never>?
    private var wasCancelled = false

    init(panel: NSSavePanel) {
        self.panel = panel
    }

    func begin(_ continuation: CheckedContinuation<NSApplication.ModalResponse, Never>) {
        guard !wasCancelled, let panel else {
            continuation.resume(returning: .cancel)
            return
        }
        self.continuation = continuation
        if let window = NSApp.keyWindow {
            panel.beginSheetModal(for: window) { [weak self] response in
                self?.finish(response)
            }
        } else {
            panel.begin { [weak self] response in
                self?.finish(response)
            }
        }
    }

    func cancel() {
        wasCancelled = true
        finish(.cancel)
        panel?.cancel(nil)
    }

    private func finish(_ response: NSApplication.ModalResponse) {
        guard let continuation else { return }
        self.continuation = nil
        continuation.resume(returning: response)
    }
}

enum SecurityScopedFiles {
    static func reference(for url: URL) throws -> AttachmentReference {
        do {
            let values = try url.resourceValues(forKeys: [
                .contentTypeKey, .fileSizeKey, .nameKey, .isRegularFileKey,
                .isDirectoryKey, .isSymbolicLinkKey,
            ])
            let isProjectPackage = url.pathExtension.lowercased() == "latticeproject"
                && values.isDirectory == true
            guard (values.isRegularFile == true || isProjectPackage),
                  values.isSymbolicLink != true
            else {
                throw NativeFileWorkflowError.unsupportedType(url.lastPathComponent)
            }
            let bookmark = try url.bookmarkData(
                options: [.withSecurityScope, .securityScopeAllowOnlyReadAccess],
                includingResourceValuesForKeys: [.contentTypeKey, .fileSizeKey, .nameKey],
                relativeTo: nil
            )
            return AttachmentReference(
                displayName: values.name ?? url.lastPathComponent,
                contentTypeIdentifier: isProjectPackage
                    ? UTType.latticeProject.identifier
                    : (values.contentType?.identifier ?? UTType.data.identifier),
                bookmarkData: bookmark,
                byteCount: isProjectPackage
                    ? try projectManifestSize(url).map(UInt64.init)
                    : values.fileSize.map(UInt64.init)
            )
        } catch let error as NativeFileWorkflowError {
            throw error
        } catch {
            throw NativeFileWorkflowError.bookmarkCreation(url.lastPathComponent)
        }
    }

    static func bookmark(for url: URL) throws -> Data {
        do {
            return try url.bookmarkData(
                options: [.withSecurityScope, .securityScopeAllowOnlyReadAccess],
                includingResourceValuesForKeys: nil,
                relativeTo: nil
            )
        } catch {
            throw NativeFileWorkflowError.bookmarkCreation(url.lastPathComponent)
        }
    }

    static func resolve(_ reference: AttachmentReference) throws -> URL {
        var stale = false
        do {
            let url = try URL(
                resolvingBookmarkData: reference.bookmarkData,
                options: [.withSecurityScope, .withoutUI],
                relativeTo: nil,
                bookmarkDataIsStale: &stale
            )
            guard !stale else {
                throw NativeFileWorkflowError.staleBookmark(reference.displayName)
            }
            return url
        } catch let error as NativeFileWorkflowError {
            throw error
        } catch {
            throw NativeFileWorkflowError.bookmarkResolution(reference.displayName)
        }
    }

    static func resolve(bookmark: Data, displayName: String) throws -> URL {
        var stale = false
        do {
            let url = try URL(
                resolvingBookmarkData: bookmark,
                options: [.withSecurityScope, .withoutUI],
                relativeTo: nil,
                bookmarkDataIsStale: &stale
            )
            guard !stale else {
                throw NativeFileWorkflowError.staleBookmark(displayName)
            }
            return url
        } catch let error as NativeFileWorkflowError {
            throw error
        } catch {
            throw NativeFileWorkflowError.bookmarkResolution(displayName)
        }
    }

    static func read(
        reference: AttachmentReference,
        maximumBytes: UInt64? = nil
    ) async throws -> Data {
        try await Task.detached(priority: .userInitiated) {
            let url = try resolve(reference)
            if let maximumBytes {
                return try read(url: url, maximumBytes: maximumBytes)
            }
            return try read(url: url)
        }.value
    }

    static func read(url: URL) throws -> Data {
        let accessed = url.startAccessingSecurityScopedResource()
        defer {
            if accessed { url.stopAccessingSecurityScopedResource() }
        }
        do {
            return try Data(contentsOf: payloadURL(for: url), options: [.mappedIfSafe])
        } catch {
            throw NativeFileWorkflowError.readFailed(url.lastPathComponent)
        }
    }

    static func fileSize(url: URL) throws -> UInt64 {
        let accessed = url.startAccessingSecurityScopedResource()
        defer {
            if accessed { url.stopAccessingSecurityScopedResource() }
        }
        do {
            let values = try url.resourceValues(forKeys: [.fileSizeKey, .isRegularFileKey])
            guard values.isRegularFile != false, let fileSize = values.fileSize else {
                throw NativeFileWorkflowError.readFailed(url.lastPathComponent)
            }
            return UInt64(fileSize)
        } catch let error as NativeFileWorkflowError {
            throw error
        } catch {
            throw NativeFileWorkflowError.readFailed(url.lastPathComponent)
        }
    }

    static func read(url: URL, maximumBytes: UInt64) throws -> Data {
        let accessed = url.startAccessingSecurityScopedResource()
        defer {
            if accessed { url.stopAccessingSecurityScopedResource() }
        }
        do {
            let handle = try FileHandle(forReadingFrom: payloadURL(for: url))
            defer { try? handle.close() }
            var data = Data()
            while let chunk = try handle.read(upToCount: 1024 * 1024), !chunk.isEmpty {
                let nextCount = UInt64(data.count).addingReportingOverflow(UInt64(chunk.count))
                guard !nextCount.overflow, nextCount.partialValue <= maximumBytes else {
                    throw NativeFileWorkflowError.limitExceeded(
                        "\(url.lastPathComponent) exceeds the \(maximumBytes)-byte read limit."
                    )
                }
                data.append(chunk)
            }
            return data
        } catch let error as NativeFileWorkflowError {
            throw error
        } catch {
            throw NativeFileWorkflowError.readFailed(url.lastPathComponent)
        }
    }

    private static func payloadURL(for url: URL) -> URL {
        guard url.pathExtension.lowercased() == "latticeproject" else { return url }
        return url.appendingPathComponent("manifest.json", isDirectory: false)
    }

    private static func projectManifestSize(_ url: URL) throws -> Int? {
        let manifestURL = payloadURL(for: url)
        let values = try manifestURL.resourceValues(forKeys: [.fileSizeKey, .isRegularFileKey])
        guard values.isRegularFile == true else {
            throw NativeFileWorkflowError.readFailed(url.lastPathComponent)
        }
        return values.fileSize
    }
}

actor ArtifactCache {
    static let shared = ArtifactCache()

    private var cachedURLs: [String: URL] = [:]

    func store(_ data: Data, key: String, suggestedName: String) throws -> URL {
        let root = try cacheRoot()
        let safeExtension = URL(fileURLWithPath: suggestedName).pathExtension
        let filename = safeExtension.isEmpty ? UUID().uuidString : "\(UUID().uuidString).\(safeExtension)"
        let destination = root.appendingPathComponent(filename, isDirectory: false)
        do {
            try data.write(to: destination, options: [.atomic])
            cachedURLs[key] = destination
            return destination
        } catch {
            throw NativeFileWorkflowError.writeFailed(suggestedName)
        }
    }

    func cachedURL(for key: String) -> URL? {
        cachedURLs[key]
    }

    private func cacheRoot() throws -> URL {
        guard let base = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first else {
            throw NativeFileWorkflowError.writeFailed("cache")
        }
        let root = base.appendingPathComponent("Lattice/Transfers", isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        return root
    }
}

enum AtomicFileWriter {
    static func write(_ data: Data, to destination: URL) async throws {
        let worker = Task.detached(priority: .userInitiated) {
            let directory = destination.deletingLastPathComponent()
            let temporary = directory.appendingPathComponent(".\(destination.lastPathComponent).\(UUID().uuidString).tmp")
            var committed = false
            defer {
                if !committed {
                    try? FileManager.default.removeItem(at: temporary)
                }
            }
            do {
                try Task.checkCancellation()
                try data.write(to: temporary, options: [])
                // Cancellation before this boundary leaves the destination
                // untouched and the defer above removes the sibling temporary.
                // Once replace/move succeeds, callers must treat the save as
                // committed even if cancellation arrives immediately afterward.
                try Task.checkCancellation()
                if FileManager.default.fileExists(atPath: destination.path) {
                    _ = try FileManager.default.replaceItemAt(destination, withItemAt: temporary)
                } else {
                    try FileManager.default.moveItem(at: temporary, to: destination)
                }
                committed = true
            } catch {
                if error is CancellationError {
                    throw error
                }
                throw NativeFileWorkflowError.writeFailed(destination.lastPathComponent)
            }
        }
        return try await withTaskCancellationHandler {
            try await worker.value
        } onCancel: {
            worker.cancel()
        }
    }
}

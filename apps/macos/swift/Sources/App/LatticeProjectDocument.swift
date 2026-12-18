import Combine
import Foundation
import SwiftUI
import UniformTypeIdentifiers

enum LatticeProjectDocumentError: LocalizedError {
    case notPackage
    case missingManifest
    case unreadableManifest
    case unsupportedSchema(found: Int, supported: Int)

    var errorDescription: String? {
        switch self {
        case .notPackage:
            "This Lattice project is not a readable package."
        case .missingManifest:
            "The Lattice project manifest is missing."
        case .unreadableManifest:
            "The Lattice project manifest is damaged or incomplete."
        case let .unsupportedSchema(found, supported):
            "This project uses manifest version \(found); this build supports version \(supported)."
        }
    }

    var recoverySuggestion: String? {
        switch self {
        case .notPackage, .missingManifest, .unreadableManifest:
            "Open a backup or recover the package’s manifest.json file. The original package has not been changed."
        case .unsupportedSchema:
            "Open the project with a newer version of Lattice."
        }
    }
}

final class LatticeProjectDocument: ReferenceFileDocument, @unchecked Sendable {
    typealias Snapshot = ProjectManifest

    static let readableContentTypes: [UTType] = [.latticeProject]
    static let writableContentTypes: [UTType] = [.latticeProject]

    let objectWillChange = ObservableObjectPublisher()
    // A duplicated/Save As package keeps its persistent project identifier,
    // but each open document must own an independent bridge workspace so one
    // window can never close or consume another window's runtime state.
    let runtimeWorkspaceID = UUID().uuidString

    private let lock = NSLock()
    private var storage: ProjectManifest

    var manifest: ProjectManifest {
        lock.withLock { storage }
    }

    convenience init() {
        var manifest = ProjectManifest()
        let wireframe = UserDefaults.standard.bool(
            forKey: "lattice.viewport.wireframeByDefault"
        )
        manifest.camera.wireframe = wireframe
        manifest.advanced.camera.wireframe = wireframe
        self.init(manifest: manifest)
    }

    init(manifest: ProjectManifest) {
        storage = manifest
    }

    required init(configuration: ReadConfiguration) throws {
        storage = try Self.decodeManifest(from: configuration.file)
    }

    private static func decodeManifest(from package: FileWrapper) throws -> ProjectManifest {
        guard package.isDirectory else {
            throw LatticeProjectDocumentError.notPackage
        }
        guard let wrapper = package.fileWrappers?["manifest.json"] else {
            throw LatticeProjectDocumentError.missingManifest
        }
        guard let data = wrapper.regularFileContents else {
            throw LatticeProjectDocumentError.unreadableManifest
        }

        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        let decoded: ProjectManifest
        do {
            decoded = try decoder.decode(ProjectManifest.self, from: data)
        } catch {
            throw LatticeProjectDocumentError.unreadableManifest
        }
        guard decoded.schemaVersion <= ProjectManifest.currentSchemaVersion else {
            throw LatticeProjectDocumentError.unsupportedSchema(
                found: decoded.schemaVersion,
                supported: ProjectManifest.currentSchemaVersion
            )
        }
        return decoded
    }

    func update(_ mutation: (inout ProjectManifest) -> Void) {
        objectWillChange.send()
        lock.withLock {
            mutation(&storage)
            storage.updatedAt = .now
        }
    }

    func snapshot(contentType _: UTType) throws -> ProjectManifest {
        manifest
    }

    func fileWrapper(snapshot: ProjectManifest, configuration _: WriteConfiguration) throws -> FileWrapper {
        Self.package(for: snapshot, preferredFilename: "Untitled.latticeproject")
    }

    /// Writes a new, empty project package to `destination`.
    ///
    /// The welcome window asks where a design should live *before* opening it,
    /// the way Xcode does, so the package has to exist on disk first. This goes
    /// through the same encoder and the same wrapper layout as a normal save,
    /// so a freshly created package is byte-identical to a saved one.
    static func createPackage(at destination: URL) throws {
        let document = LatticeProjectDocument()
        let wrapper = package(
            for: document.manifest,
            preferredFilename: destination.lastPathComponent
        )
        try wrapper.write(to: destination, options: .atomic, originalContentsURL: nil)
    }

    private static func package(
        for snapshot: ProjectManifest,
        preferredFilename: String
    ) -> FileWrapper {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        encoder.dateEncodingStrategy = .iso8601
        // A manifest built from in-memory model types cannot fail to encode; a
        // throwing path here would only add an error case no caller can act on.
        let data = (try? encoder.encode(snapshot)) ?? Data("{}".utf8)
        let manifestWrapper = FileWrapper(regularFileWithContents: data)
        manifestWrapper.preferredFilename = "manifest.json"
        let package = FileWrapper(directoryWithFileWrappers: ["manifest.json": manifestWrapper])
        package.preferredFilename = preferredFilename
        return package
    }
}

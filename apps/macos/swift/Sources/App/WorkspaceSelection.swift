import Foundation

struct WorkspaceSelection: Codable, Hashable, Identifiable, Sendable {
    enum Kind: String, Codable, CaseIterable, Sendable {
        case design
        case object
        case version
        case evidence
        case export
    }

    let kind: Kind
    let resourceID: String?
    let versionID: String?

    var id: String {
        [kind.rawValue, versionID, resourceID]
            .compactMap { $0 }
            .joined(separator: ":")
    }

    static let design = WorkspaceSelection(kind: .design, resourceID: nil, versionID: nil)

    static func object(_ id: String, versionID: String?) -> WorkspaceSelection {
        WorkspaceSelection(kind: .object, resourceID: id, versionID: versionID)
    }

    static func version(_ id: String) -> WorkspaceSelection {
        WorkspaceSelection(kind: .version, resourceID: id, versionID: id)
    }

    static func evidence(_ id: String, versionID: String) -> WorkspaceSelection {
        WorkspaceSelection(kind: .evidence, resourceID: id, versionID: versionID)
    }

    static func export(_ id: String, versionID: String) -> WorkspaceSelection {
        WorkspaceSelection(kind: .export, resourceID: id, versionID: versionID)
    }
}
enum DesignMapSection: String, CaseIterable, Identifiable, Sendable {
    case design = "Design"
    case objects = "Objects"
    case versions = "Versions"
    case evidence = "Evidence"
    case exports = "Exports"

    var id: String { rawValue }

    var symbolName: String {
        switch self {
        case .design: "shippingbox"
        case .objects: "square.3.layers.3d"
        case .versions: "point.3.connected.trianglepath.dotted"
        case .evidence: "checkmark.seal"
        case .exports: "square.and.arrow.up"
        }
    }
}

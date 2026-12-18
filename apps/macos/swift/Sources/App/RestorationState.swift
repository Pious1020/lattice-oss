import Foundation

struct PaneRestorationState: Codable, Equatable, Sendable {
    var sidebarVisible = true
    var inspectorVisible = false
    var sidebarWidth = 240.0
    var inspectorWidth = 340.0
}

enum StandardOrientation: Int32, Codable, CaseIterable, Identifiable, Sendable {
    case isometric = 0
    case front = 1
    case top = 2
    case right = 3

    var id: Int32 { rawValue }

    var title: String {
        switch self {
        case .isometric: "Isometric"
        case .front: "Front"
        case .top: "Top"
        case .right: "Right"
        }
    }

    var symbolName: String {
        switch self {
        case .isometric: "cube"
        case .front: "square"
        case .top: "square.dashed"
        case .right: "rectangle.portrait"
        }
    }
}

struct ViewportCameraPose: Codable, Equatable, Sendable {
    static let currentVersion = UInt32(LATTICE_CAMERA_STATE_VERSION)

    var version = currentVersion
    var yawRadians: Float
    var pitchRadians: Float
    var targetX: Float
    var targetY: Float
    var targetZ: Float
    var distance: Float

    var isValid: Bool {
        version == Self.currentVersion
            && yawRadians.isFinite
            && pitchRadians.isFinite
            && targetX.isFinite
            && targetY.isFinite
            && targetZ.isFinite
            && distance.isFinite
            && distance > 0
    }
}

struct CameraRestorationState: Codable, Equatable, Sendable {
    var orientation: StandardOrientation = .isometric
    var wireframe = false
    var pose: ViewportCameraPose?
}

struct ForgeRestorationState: Codable, Equatable, Sendable {
    var isExpanded = false
    var startingPoint: StartingPoint = .general
}

enum StartingPoint: String, Codable, CaseIterable, Identifiable, Sendable {
    case general
    case electronicsEnclosure = "electronics_enclosure"
    case adapterPlate = "adapter_plate"

    var id: String { rawValue }

    var title: String {
        switch self {
        case .general: "General"
        case .electronicsEnclosure: "Electronics enclosure"
        case .adapterPlate: "Adapter plate"
        }
    }

    var explanation: String {
        switch self {
        case .general: "Create from the brief without a predefined product family."
        case .electronicsEnclosure: "Use the proven enclosure starting point."
        case .adapterPlate: "Use the proven adapter starting point."
        }
    }
}

struct ResultRevealState: Codable, Equatable, Sendable {
    var submissionID: String?
    var versionID: String?
    var inspectorDismissed = false
    var contextChanged = false
    var revealed = false
}

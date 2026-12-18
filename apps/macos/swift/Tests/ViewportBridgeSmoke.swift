import AppKit
import Darwin
import Foundation
import Metal

@main
@MainActor
enum ViewportBridgeSmoke {
    private static let maximumSTLInputBytes = 256 * 1024 * 1024

    private enum GeometryEvidence: String {
        case restoredSTL = "restored-STL"
        case synthetic = "synthetic"
    }

    private enum RestoredSTLInputError: LocalizedError {
        case unavailable
        case notRegular
        case empty
        case metalUnavailable
        case tooLarge
        case changedWhileReading
        case readFailed

        var errorDescription: String? {
            switch self {
            case .unavailable:
                "The restored STL evidence input could not be opened safely."
            case .notRegular:
                "The restored STL evidence input is not a regular file."
            case .empty:
                "The restored STL evidence input is empty."
            case .metalUnavailable:
                "Restored STL viewport evidence requires an available Metal device."
            case .tooLarge:
                "The restored STL evidence input exceeds the 256 MB STL input limit."
            case .changedWhileReading:
                "The restored STL evidence input changed while it was being read."
            case .readFailed:
                "The restored STL evidence input could not be read safely."
            }
        }
    }

    static func main() async throws {
        await Goal9StateFixtureSuite.run()
        HistoryStateFixtureSuite.run()
        reportPhase("state-fixtures")

        let requiresRestoredSTLEvidence =
            ProcessInfo.processInfo.environment["LATTICE_HISTORY_STL_PATH"] != nil
        guard MTLCreateSystemDefaultDevice() != nil else {
            guard !requiresRestoredSTLEvidence else {
                throw RestoredSTLInputError.metalUnavailable
            }
            print(
                "SKIP: linked Swift viewport runtime smoke (no Metal device); "
                    + "Goal 9 and history state fixtures passed"
            )
            return
        }
        _ = NSApplication.shared

        let selection = WorkspaceSelection.object(
            "smoke-triangle",
            versionID: "smoke-version"
        )
        let restoredPose = ViewportCameraPose(
            yawRadians: 0.35,
            pitchRadians: -0.2,
            targetX: 0,
            targetY: 0,
            targetZ: 0,
            distance: 4
        )
        let model = MetalViewportModel()
        var cameraCallbackCount = 0
        var selectionCallbacks: [WorkspaceSelection?] = []
        model.onCameraChanged = { pose in
            precondition(pose.isValid, "The bridge returned an invalid camera pose")
            cameraCallbackCount += 1
        }
        model.onSelectionChanged = { selected in
            precondition(
                selected == nil || selected == selection,
                "The bridge returned an unknown mesh selection"
            )
            selectionCallbacks.append(selected)
        }
        model.restoreCamera(restoredPose)

        let host = NSView(frame: NSRect(x: 0, y: 0, width: 640, height: 480))
        model.attach(to: host)
        precondition(host.subviews.count == 1, "The borrowed native view was not hosted")
        reportPhase("viewport-attached")

        let (STL, geometryEvidence) = try loadGeometryEvidence()
        reportPhase("geometry-loaded")
        try await model.replaceMeshes(
            [ViewportMeshSource(
                stableID: "smoke-artifact",
                displayName: "triangle.stl",
                data: STL,
                selection: selection
            )],
            identity: "smoke-version"
        )
        precondition(model.hasGeometry, "Prepared geometry did not reach Metal")
        precondition(model.modelIdentity == "smoke-version", "Model identity was not retained")
        reportPhase("geometry-replaced")
        let appliedRestoredPose = requireSceneRestoredPose(
            model.cameraSnapshot(),
            requested: restoredPose,
            message: "The pending restored camera was not applied after geometry insertion"
        )

        let callbacksBeforeCommands = cameraCallbackCount
        model.orbitBy(deltaX: 18, deltaY: -9)
        model.panBy(deltaX: 8, deltaY: -4)
        model.zoomBy(logarithmicDelta: 0.12)
        precondition(
            cameraCallbackCount >= callbacksBeforeCommands + 3,
            "Fixed-step camera commands did not synchronously report state"
        )

        let selectionCallbackCount = selectionCallbacks.count
        model.select(selection, focus: false)
        precondition(
            selectionCallbacks.count == selectionCallbackCount,
            "Programmatic mapped selection fed back into Swift state"
        )
        model.select(.version("smoke-version"), focus: false)
        precondition(
            selectionCallbacks.count == selectionCallbackCount,
            "Programmatic non-mesh selection fed a native deselection back into Swift state"
        )
        model.select(selection, focus: false)
        model.restoreCamera(restoredPose)
        precondition(cameraCallbackCount >= callbacksBeforeCommands + 4)
        requirePose(
            model.cameraSnapshot(),
            equals: appliedRestoredPose,
            message: "Explicit camera restoration did not survive native readback"
        )
        reportPhase("camera-and-selection")

        let identityBeforeInvalidReplacement = model.modelIdentity
        do {
            try await model.replaceMeshes(
                [ViewportMeshSource(
                    stableID: "invalid-replacement",
                    displayName: "invalid.stl",
                    data: Data("not an STL".utf8),
                    selection: selection
                )],
                identity: "invalid-version"
            )
            preconditionFailure("Malformed replacement geometry was unexpectedly accepted")
        } catch {
            precondition(model.hasGeometry, "Invalid replacement removed the prior valid model")
            precondition(
                model.modelIdentity == identityBeforeInvalidReplacement,
                "Invalid replacement changed the prior model identity"
            )
        }
        reportPhase("replacement-rollback")

        model.destroy()
        precondition(host.subviews.isEmpty, "The borrowed native view survived teardown")
        reportPhase("viewport-destroyed")

        try await exerciseRestorationFallback(STL: STL, pose: restoredPose)
        reportPhase("restoration-fallback")
        print(
            "PASS: linked Swift viewport smoke [\(geometryEvidence.rawValue) geometry]; "
                + "camera readback, programmatic selection isolation, rollback, "
                + "restoration fallback, and teardown passed"
        )
    }

    private static func reportPhase(_ phase: String) {
        FileHandle.standardError.write(Data("viewport-smoke-phase: \(phase)\n".utf8))
    }

    private static func loadGeometryEvidence() throws -> (Data, GeometryEvidence) {
        guard let restoredSTLPath = ProcessInfo.processInfo.environment["LATTICE_HISTORY_STL_PATH"]
        else {
            return (
                Data(
                    """
                    solid triangle
                      facet normal 0 0 1
                        outer loop
                          vertex 0 0 0
                          vertex 1 0 0
                          vertex 0 1 0
                        endloop
                      endfacet
                    endsolid triangle
                    """.utf8
                ),
                .synthetic
            )
        }
        guard !restoredSTLPath.isEmpty else {
            throw RestoredSTLInputError.unavailable
        }

        let descriptor = restoredSTLPath.withCString {
            Darwin.open($0, O_RDONLY | O_CLOEXEC | O_NOFOLLOW)
        }
        guard descriptor >= 0 else {
            throw RestoredSTLInputError.unavailable
        }
        defer { _ = Darwin.close(descriptor) }

        var initialStatus = stat()
        guard Darwin.fstat(descriptor, &initialStatus) == 0 else {
            throw RestoredSTLInputError.unavailable
        }
        guard initialStatus.st_mode & S_IFMT == S_IFREG else {
            throw RestoredSTLInputError.notRegular
        }
        guard initialStatus.st_size > 0 else {
            throw RestoredSTLInputError.empty
        }
        guard initialStatus.st_size <= off_t(maximumSTLInputBytes) else {
            throw RestoredSTLInputError.tooLarge
        }

        var STL = Data()
        STL.reserveCapacity(Int(initialStatus.st_size))
        var buffer = [UInt8](repeating: 0, count: 64 * 1024)
        while true {
            let remaining = maximumSTLInputBytes + 1 - STL.count
            guard remaining > 0 else {
                throw RestoredSTLInputError.tooLarge
            }
            let bytesRead = buffer.withUnsafeMutableBytes { rawBuffer -> Int in
                while true {
                    let result = Darwin.read(
                        descriptor,
                        rawBuffer.baseAddress,
                        min(rawBuffer.count, remaining)
                    )
                    if result < 0, errno == EINTR { continue }
                    return result
                }
            }
            guard bytesRead >= 0 else {
                throw RestoredSTLInputError.readFailed
            }
            if bytesRead == 0 { break }
            STL.append(contentsOf: buffer.prefix(bytesRead))
            guard STL.count <= maximumSTLInputBytes else {
                throw RestoredSTLInputError.tooLarge
            }
        }

        var finalStatus = stat()
        guard Darwin.fstat(descriptor, &finalStatus) == 0 else {
            throw RestoredSTLInputError.readFailed
        }
        guard finalStatus.st_mode & S_IFMT == S_IFREG else {
            throw RestoredSTLInputError.notRegular
        }
        guard finalStatus.st_dev == initialStatus.st_dev,
              finalStatus.st_ino == initialStatus.st_ino,
              finalStatus.st_size == initialStatus.st_size,
              finalStatus.st_mtimespec.tv_sec == initialStatus.st_mtimespec.tv_sec,
              finalStatus.st_mtimespec.tv_nsec == initialStatus.st_mtimespec.tv_nsec,
              finalStatus.st_ctimespec.tv_sec == initialStatus.st_ctimespec.tv_sec,
              finalStatus.st_ctimespec.tv_nsec == initialStatus.st_ctimespec.tv_nsec,
              STL.count == Int(initialStatus.st_size)
        else {
            throw RestoredSTLInputError.changedWhileReading
        }
        guard !STL.isEmpty else {
            throw RestoredSTLInputError.empty
        }
        return (STL, .restoredSTL)
    }

    private static func requirePose(
        _ actual: ViewportCameraPose?,
        equals expected: ViewportCameraPose,
        message: String
    ) {
        guard let actual else { preconditionFailure("\(message): no camera state") }
        let tolerance: Float = 0.000_1
        precondition(actual.version == expected.version, "\(message): version")
        precondition(abs(actual.yawRadians - expected.yawRadians) <= tolerance, "\(message): yaw")
        precondition(abs(actual.pitchRadians - expected.pitchRadians) <= tolerance, "\(message): pitch")
        precondition(abs(actual.targetX - expected.targetX) <= tolerance, "\(message): target x")
        precondition(abs(actual.targetY - expected.targetY) <= tolerance, "\(message): target y")
        precondition(abs(actual.targetZ - expected.targetZ) <= tolerance, "\(message): target z")
        precondition(abs(actual.distance - expected.distance) <= tolerance, "\(message): distance")
    }

    @discardableResult
    private static func requireSceneRestoredPose(
        _ actual: ViewportCameraPose?,
        requested: ViewportCameraPose,
        message: String
    ) -> ViewportCameraPose {
        guard let actual else { preconditionFailure("\(message): no camera state") }
        let tolerance: Float = 0.000_1
        precondition(actual.version == requested.version, "\(message): version")
        precondition(abs(actual.yawRadians - requested.yawRadians) <= tolerance, "\(message): yaw")
        precondition(abs(actual.pitchRadians - requested.pitchRadians) <= tolerance, "\(message): pitch")
        precondition(abs(actual.targetX - requested.targetX) <= tolerance, "\(message): target x")
        precondition(abs(actual.targetY - requested.targetY) <= tolerance, "\(message): target y")
        precondition(abs(actual.targetZ - requested.targetZ) <= tolerance, "\(message): target z")
        precondition(
            actual.distance + tolerance >= requested.distance && actual.distance.isFinite,
            "\(message): scene-bounded distance"
        )
        return actual
    }

    private static func exerciseRestorationFallback(
        STL: Data,
        pose: ViewportCameraPose
    ) async throws {
        let fileURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("lattice-viewport-restoration-\(UUID().uuidString).stl")
        try STL.write(to: fileURL, options: .atomic)
        defer { try? FileManager.default.removeItem(at: fileURL) }

        let priorVersionID = "prior-valid-version"
        let priorObject = DesignObjectRecord(
            id: "prior-object",
            name: "Prior triangle",
            kind: "STL model",
            disposition: "Imported",
            quantity: 1,
            material: nil,
            vendor: nil,
            manufacturerPartNumber: nil,
            specification: nil,
            CADFiles: [fileURL.lastPathComponent],
            metadata: [:],
            boundsSummary: nil,
            isVisible: true
        )
        let priorArtifact = ArtifactRecord(
            id: "prior-artifact",
            name: fileURL.lastPathComponent,
            kind: "stl",
            generation: nil,
            availability: .saved,
            byteCount: UInt64(STL.count),
            savedBookmarkData: try SecurityScopedFiles.bookmark(for: fileURL),
            lastError: nil
        )
        let priorVersion = VersionRecord(
            id: priorVersionID,
            displayName: "Prior valid version",
            state: .finished,
            intent: "Imported local STL",
            objects: [priorObject],
            artifacts: [priorArtifact]
        )
        let missingVersion = VersionRecord(
            id: "selected-missing-version",
            displayName: "Selected version",
            state: .missingGeometry,
            intent: "A version without an STL"
        )
        let selected = WorkspaceSelection.version(missingVersion.id)
        let manifest = ProjectManifest(
            versions: [priorVersion, missingVersion],
            selection: selected,
            camera: CameraRestorationState(
                orientation: .isometric,
                wireframe: false,
                pose: pose
            )
        )
        let store = WorkspaceStore(
            document: LatticeProjectDocument(manifest: manifest),
            documentURL: nil
        )
        let host = NSView(frame: NSRect(x: 0, y: 0, width: 640, height: 480))
        store.viewport.attach(to: host)

        await store.selectionDidChange(
            expectedSelection: selected,
            generation: 0,
            requestRemoteDetails: false,
            revealInspector: false
        )
        precondition(
            store.viewport.modelIdentity == priorVersionID,
            "Reopening did not restore the prior valid geometry"
        )
        precondition(
            store.displayedModelVersion?.id == priorVersionID,
            "The structured model alternative did not follow restored geometry"
        )
        precondition(
            store.notice?.message.contains("prior valid model") == true,
            "The fallback model was not disclosed"
        )
        await store.close()
        precondition(host.subviews.isEmpty, "Fallback viewport survived workspace close")
    }
}

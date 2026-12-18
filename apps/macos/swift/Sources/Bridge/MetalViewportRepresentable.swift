import AppKit
import Foundation
import SwiftUI

struct ViewportMeshSource: Sendable {
    let stableID: String
    let displayName: String
    let data: Data
    let selection: WorkspaceSelection?

    init(
        stableID: String,
        displayName: String,
        data: Data,
        selection: WorkspaceSelection? = nil
    ) {
        self.stableID = stableID
        self.displayName = displayName
        self.data = data
        self.selection = selection
    }
}

struct ViewportMeshSourceFailure: LocalizedError, Sendable {
    let stableID: String
    let displayName: String
    let reason: String

    var errorDescription: String? {
        "\(displayName) could not be loaded. \(reason)"
    }
}

enum ViewportPresentationState: Equatable, Sendable {
    case initializing
    case empty
    case preparing(String)
    case ready
    case failed(String)
}

private final class PreparedMeshBox: @unchecked Sendable {
    private let lock = NSLock()
    private var pointer: OpaquePointer?

    init(pointer: OpaquePointer) {
        self.pointer = pointer
    }

    func takeForInsertion() throws -> OpaquePointer {
        try lock.withLock {
            guard let pointer else {
                throw RuntimeServiceError.transferFailed("Prepared geometry was already released.")
            }
            self.pointer = nil
            return pointer
        }
    }

    func destroy() {
        let value = lock.withLock { () -> OpaquePointer? in
            defer { pointer = nil }
            return pointer
        }
        if let value {
            lattice_prepared_mesh_destroy(value)
        }
    }

    deinit {
        destroy()
    }
}

@MainActor
final class MetalViewportModel: ObservableObject {
    @Published private(set) var presentationState: ViewportPresentationState = .initializing
    @Published private(set) var hasGeometry = false
    @Published private(set) var modelIdentity: String?
    @Published private(set) var isKeyboardFocused = false

    private var handle: OpaquePointer?
    private weak var nativeView: NSView?
    private weak var hostView: NSView?
    private var meshIDs: [UInt64] = []
    private var selectionByMeshID: [UInt64: WorkspaceSelection] = [:]
    private var meshIDBySelection: [WorkspaceSelection: UInt64] = [:]
    private var desiredReplacement: UInt64 = 0
    private var desiredSelection: WorkspaceSelection?
    private var desiredSelectionFocus = false
    private var isApplyingDesiredSelection = false
    private var pendingRestoredCameraPose: ViewportCameraPose?
    private var isReplacingMeshes = false
    private var cameraMutationGeneration: UInt64 = 0
    private var isIssuingCameraCommand = false

    var onCameraChanged: (@MainActor (ViewportCameraPose) -> Void)?
    var onSelectionChanged: (@MainActor (WorkspaceSelection?) -> Void)?

    var orientation: StandardOrientation = .isometric {
        didSet {
            guard let handle else { return }
            issueCameraCommand(userInitiated: true) {
                lattice_viewport_set_standard_view(handle, orientation.rawValue)
            }
        }
    }

    var wireframe = false {
        didSet {
            guard let handle else { return }
            lattice_viewport_set_wireframe(handle, wireframe)
        }
    }

    func attach(to host: NSView) {
        hostView = host
        if handle == nil {
            do {
                try createViewport()
            } catch {
                let failure = ViewportPresentationState.failed(Self.scrub(error.localizedDescription))
                if presentationState != failure {
                    presentationState = failure
                }
                return
            }
        }
        guard let nativeView else {
            let failure = ViewportPresentationState.failed("The native Metal view is unavailable.")
            if presentationState != failure {
                presentationState = failure
            }
            return
        }
        if nativeView.superview !== host {
            nativeView.removeFromSuperview()
            nativeView.translatesAutoresizingMaskIntoConstraints = false
            host.addSubview(nativeView)
            NSLayoutConstraint.activate([
                nativeView.leadingAnchor.constraint(equalTo: host.leadingAnchor),
                nativeView.trailingAnchor.constraint(equalTo: host.trailingAnchor),
                nativeView.topAnchor.constraint(equalTo: host.topAnchor),
                nativeView.bottomAnchor.constraint(equalTo: host.bottomAnchor),
            ])
        }
        if presentationState == .initializing {
            presentationState = hasGeometry ? .ready : .empty
        }
    }

    func detach(from host: NSView) {
        guard hostView === host else { return }
        nativeView?.removeFromSuperview()
        hostView = nil
    }

    func destroy() {
        desiredReplacement &+= 1
        nativeView?.removeFromSuperview()
        nativeView = nil
        hostView = nil
        meshIDs.removeAll()
        selectionByMeshID.removeAll()
        meshIDBySelection.removeAll()
        hasGeometry = false
        modelIdentity = nil
        isKeyboardFocused = false
        if let handle {
            lattice_viewport_set_camera_changed_callback(handle, nil, nil)
            lattice_viewport_set_selection_changed_callback(handle, nil, nil)
            lattice_viewport_destroy(handle)
            self.handle = nil
        }
        onCameraChanged = nil
        onSelectionChanged = nil
        presentationState = .initializing
    }

    func fit() {
        guard let handle else { return }
        issueCameraCommand(userInitiated: true) {
            lattice_viewport_fit_all(handle)
        }
    }

    func orbitBy(deltaX: Float, deltaY: Float) {
        guard let handle else { return }
        issueCameraCommand(userInitiated: true) {
            lattice_viewport_orbit_by(handle, deltaX, deltaY)
        }
    }

    func panBy(deltaX: Float, deltaY: Float) {
        guard let handle else { return }
        issueCameraCommand(userInitiated: true) {
            lattice_viewport_pan_by(handle, deltaX, deltaY)
        }
    }

    func zoomBy(logarithmicDelta: Float) {
        guard let handle else { return }
        issueCameraCommand(userInitiated: true) {
            lattice_viewport_zoom_by(handle, logarithmicDelta)
        }
    }

    func restoreCamera(_ pose: ViewportCameraPose?) {
        pendingRestoredCameraPose = pose?.isValid == true ? pose : nil
        guard let handle, hasGeometry, let pendingRestoredCameraPose else { return }
        _ = applyCamera(pendingRestoredCameraPose, to: handle)
        self.pendingRestoredCameraPose = nil
    }

    func cameraSnapshot() -> ViewportCameraPose? {
        currentCameraPose()
    }

    func select(_ selection: WorkspaceSelection?, focus: Bool) {
        desiredSelection = selection
        desiredSelectionFocus = focus
        applyDesiredSelection()
    }

    func setKeyboardFocused(_ focused: Bool) {
        if isKeyboardFocused != focused {
            isKeyboardFocused = focused
        }
    }

    func invalidatePendingReplacement() {
        desiredReplacement &+= 1
    }

    func clear() {
        desiredReplacement &+= 1
        guard let handle else { return }
        lattice_viewport_clear(handle)
        meshIDs.removeAll()
        selectionByMeshID.removeAll()
        meshIDBySelection.removeAll()
        hasGeometry = false
        modelIdentity = nil
        presentationState = .empty
    }

    func replaceMeshes(_ sources: [ViewportMeshSource], identity: String) async throws {
        guard !sources.isEmpty else {
            throw RuntimeServiceError.transferFailed("No STL geometry was supplied.")
        }
        desiredReplacement &+= 1
        let replacement = desiredReplacement
        let cameraGenerationAtStart = cameraMutationGeneration
        presentationState = .preparing(
            sources.count == 1 ? "Preparing \(sources[0].displayName)" : "Preparing \(sources.count) model files"
        )

        let prepared: [PreparedMeshBox]
        do {
            prepared = try await Task.detached(priority: .userInitiated) {
                try sources.map(Self.prepareMesh)
            }.value
        } catch {
            guard replacement == desiredReplacement else { return }
            let message = Self.scrub(error.localizedDescription)
            presentationState = .failed(message)
            throw error
        }
        defer { prepared.forEach { $0.destroy() } }

        // A newer selection/import may have started while STL preparation was
        // off-main. Stale prepared geometry is released without touching the
        // current Metal model or its presentation state.
        guard replacement == desiredReplacement else { return }

        if handle == nil {
            do {
                try createViewport()
            } catch {
                let message = Self.scrub(error.localizedDescription)
                presentationState = .failed(message)
                throw error
            }
        }
        guard let handle else {
            presentationState = .failed("The native Metal viewport is not available.")
            throw RuntimeServiceError.unavailable
        }

        let hadGeometry = hasGeometry
        let cameraChangedDuringPreparation = cameraMutationGeneration != cameraGenerationAtStart
        // Read this after off-main preparation so a gesture performed while the
        // new mesh was decoding wins over the pose captured at request start.
        let cameraBeforeInsertion = hadGeometry || cameraChangedDuringPreparation
            ? currentCameraPose()
            : nil

        var inserted: [UInt64] = []
        var insertedSelectionByMeshID: [UInt64: WorkspaceSelection] = [:]
        var insertedMeshIDBySelection: [WorkspaceSelection: UInt64] = [:]
        var insertingSource: ViewportMeshSource?
        isReplacingMeshes = true
        defer { isReplacingMeshes = false }
        do {
            for (source, mesh) in zip(sources, prepared) {
                insertingSource = source
                var errorPointer: UnsafeMutablePointer<CChar>?
                // The authoritative ABI transfers ownership at function entry
                // and consumes the prepared mesh on both success and failure.
                let pointer = try mesh.takeForInsertion()
                let meshID = lattice_viewport_insert_prepared_mesh(handle, pointer, &errorPointer)
                guard meshID != 0 else {
                    throw RuntimeServiceError.transferFailed(Self.takeBridgeError(&errorPointer))
                }
                if errorPointer != nil {
                    lattice_string_free(errorPointer)
                }
                inserted.append(meshID)
                if let selection = source.selection {
                    insertedSelectionByMeshID[meshID] = selection
                    if insertedMeshIDBySelection[selection] == nil {
                        insertedMeshIDBySelection[selection] = meshID
                    }
                }
            }
        } catch {
            for meshID in inserted {
                _ = lattice_viewport_remove_mesh(handle, meshID)
            }
            let sourceFailure: ViewportMeshSourceFailure
            if let existing = error as? ViewportMeshSourceFailure {
                sourceFailure = existing
            } else if let insertingSource {
                sourceFailure = ViewportMeshSourceFailure(
                    stableID: insertingSource.stableID,
                    displayName: insertingSource.displayName,
                    reason: Self.scrub(error.localizedDescription)
                )
            } else {
                throw error
            }
            let message = Self.scrub(sourceFailure.localizedDescription)
            presentationState = .failed(message)
            throw sourceFailure
        }

        let previous = meshIDs
        meshIDs = inserted
        selectionByMeshID = insertedSelectionByMeshID
        meshIDBySelection = insertedMeshIDBySelection
        for meshID in previous {
            _ = lattice_viewport_remove_mesh(handle, meshID)
        }
        modelIdentity = identity
        hasGeometry = true
        lattice_viewport_set_wireframe(handle, wireframe)
        if let cameraBeforeInsertion {
            _ = applyCamera(cameraBeforeInsertion, to: handle)
        } else if let pendingRestoredCameraPose {
            _ = applyCamera(pendingRestoredCameraPose, to: handle)
            self.pendingRestoredCameraPose = nil
        } else {
            issueCameraCommand(userInitiated: false) {
                lattice_viewport_set_standard_view(handle, orientation.rawValue)
                lattice_viewport_fit_all(handle)
            }
        }
        applyDesiredSelection()
        presentationState = .ready
    }

    nonisolated static func validateMeshes(_ sources: [ViewportMeshSource]) throws {
        guard !sources.isEmpty else {
            throw RuntimeServiceError.transferFailed("No STL geometry was supplied.")
        }
        let prepared = try sources.map(prepareMesh)
        prepared.forEach { $0.destroy() }
    }

    private func createViewport() throws {
        precondition(Thread.isMainThread, "The native viewport must be created on the main thread")
        var errorPointer: UnsafeMutablePointer<CChar>?
        guard let handle = lattice_viewport_create(&errorPointer) else {
            throw RuntimeServiceError.creationFailed(Self.takeBridgeError(&errorPointer))
        }
        guard let rawView = lattice_viewport_native_view(handle) else {
            lattice_viewport_destroy(handle)
            throw RuntimeServiceError.creationFailed("The viewport did not provide its native view.")
        }
        self.handle = handle
        nativeView = Unmanaged<NSView>.fromOpaque(rawView).takeUnretainedValue()
        installCallbacks(on: handle)
        lattice_viewport_set_wireframe(handle, wireframe)
        if pendingRestoredCameraPose == nil {
            issueCameraCommand(userInitiated: false) {
                lattice_viewport_set_standard_view(handle, orientation.rawValue)
            }
        }
    }

    private func installCallbacks(on handle: OpaquePointer) {
        let context = Unmanaged.passUnretained(self).toOpaque()
        lattice_viewport_set_camera_changed_callback(
            handle,
            { statePointer, rawContext in
                guard Thread.isMainThread,
                      let statePointer,
                      let rawContext
                else { return }
                let native = statePointer.pointee
                MainActor.assumeIsolated {
                    let model = Unmanaged<MetalViewportModel>
                        .fromOpaque(rawContext)
                        .takeUnretainedValue()
                    model.receiveCameraState(native)
                }
            },
            context
        )
        lattice_viewport_set_selection_changed_callback(
            handle,
            { meshID, rawContext in
                guard Thread.isMainThread, let rawContext else { return }
                MainActor.assumeIsolated {
                    let model = Unmanaged<MetalViewportModel>
                        .fromOpaque(rawContext)
                        .takeUnretainedValue()
                    model.receiveSelection(meshID: meshID)
                }
            },
            context
        )
    }

    private func receiveCameraState(_ native: LatticeCameraState) {
        guard let pose = Self.cameraPose(from: native) else { return }
        if !isIssuingCameraCommand {
            cameraMutationGeneration &+= 1
        }
        onCameraChanged?(pose)
    }

    private func issueCameraCommand(
        userInitiated: Bool,
        _ command: () -> Void
    ) {
        if userInitiated {
            cameraMutationGeneration &+= 1
        }
        isIssuingCameraCommand = true
        defer { isIssuingCameraCommand = false }
        command()
    }

    private func receiveSelection(meshID: UInt64) {
        guard !isReplacingMeshes, !isApplyingDesiredSelection else { return }
        let selection = meshID == 0 ? nil : selectionByMeshID[meshID]
        desiredSelection = selection
        desiredSelectionFocus = false
        onSelectionChanged?(selection)
    }

    private func applyDesiredSelection() {
        guard let handle, hasGeometry else { return }
        let meshID = desiredSelection.flatMap { meshIDBySelection[$0] } ?? 0
        isApplyingDesiredSelection = true
        defer { isApplyingDesiredSelection = false }
        _ = lattice_viewport_select_mesh(
            handle,
            meshID,
            meshID != 0 && desiredSelectionFocus
        )
    }

    private func currentCameraPose() -> ViewportCameraPose? {
        guard let handle else { return nil }
        var native = LatticeCameraState(
            version: 0,
            yaw_radians: 0,
            pitch_radians: 0,
            target_x: 0,
            target_y: 0,
            target_z: 0,
            distance: 0
        )
        guard lattice_viewport_get_camera_state(handle, &native) else { return nil }
        return Self.cameraPose(from: native)
    }

    private func applyCamera(
        _ pose: ViewportCameraPose,
        to handle: OpaquePointer
    ) -> Bool {
        guard pose.isValid else { return false }
        var native = LatticeCameraState(
            version: pose.version,
            yaw_radians: pose.yawRadians,
            pitch_radians: pose.pitchRadians,
            target_x: pose.targetX,
            target_y: pose.targetY,
            target_z: pose.targetZ,
            distance: pose.distance
        )
        var result = false
        issueCameraCommand(userInitiated: false) {
            result = lattice_viewport_set_camera_state(handle, &native)
        }
        return result
    }

    nonisolated private static func cameraPose(
        from native: LatticeCameraState
    ) -> ViewportCameraPose? {
        let pose = ViewportCameraPose(
            version: native.version,
            yawRadians: native.yaw_radians,
            pitchRadians: native.pitch_radians,
            targetX: native.target_x,
            targetY: native.target_y,
            targetZ: native.target_z,
            distance: native.distance
        )
        return pose.isValid ? pose : nil
    }

    nonisolated private static func prepareMesh(_ source: ViewportMeshSource) throws -> PreparedMeshBox {
        var errorPointer: UnsafeMutablePointer<CChar>?
        let pointer = source.data.withUnsafeBytes { bytes in
            source.displayName.withCString { namePointer in
                lattice_stl_prepare(
                    bytes.bindMemory(to: UInt8.self).baseAddress,
                    bytes.count,
                    namePointer,
                    &errorPointer
                )
            }
        }
        guard let pointer else {
            throw ViewportMeshSourceFailure(
                stableID: source.stableID,
                displayName: source.displayName,
                reason: takeBridgeError(&errorPointer)
            )
        }
        if errorPointer != nil {
            lattice_string_free(errorPointer)
        }
        return PreparedMeshBox(pointer: pointer)
    }

    nonisolated private static func takeBridgeError(
        _ pointer: inout UnsafeMutablePointer<CChar>?
    ) -> String {
        guard let value = pointer else { return "No diagnostic was provided." }
        pointer = nil
        let message = String(cString: value)
        lattice_string_free(value)
        return scrub(message)
    }

    nonisolated private static func scrub(_ value: String) -> String {
        RawBridgeEventEnvelope.scrubbed(value)
    }
}

private final class ViewportHostView: NSView {
    private weak var model: MetalViewportModel?

    init(frame frameRect: NSRect, model: MetalViewportModel) {
        self.model = model
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.backgroundColor = NSColor.windowBackgroundColor.cgColor
        focusRingType = .default
        setAccessibilityElement(true)
        setAccessibilityRole(.group)
        setAccessibilityLabel("Model viewport")
        setAccessibilityHelp("Orbit with a primary drag, pan with an Option-drag, and scroll to zoom. The View menu and structured Model Stage alternative provide fixed-step camera controls.")
        addGestureRecognizer(NSClickGestureRecognizer(target: self, action: #selector(focusStage)))
    }

    @available(*, unavailable)
    required init?(coder _: NSCoder) {
        fatalError("init(coder:) is unavailable")
    }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        layer?.backgroundColor = NSColor.windowBackgroundColor.cgColor
    }

    override func viewWillMove(toWindow newWindow: NSWindow?) {
        if let window {
            stopObservingFocus(in: window)
        }
        super.viewWillMove(toWindow: newWindow)
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        if let window {
            startObservingFocus(in: window)
        }
        synchronizeStageFocus()
    }

    override var acceptsFirstResponder: Bool { true }

    override var focusRingMaskBounds: NSRect {
        bounds.insetBy(dx: 3, dy: 3)
    }

    override func drawFocusRingMask() {
        NSBezierPath(
            roundedRect: focusRingMaskBounds,
            xRadius: 8,
            yRadius: 8
        ).fill()
    }

    override func becomeFirstResponder() -> Bool {
        let accepted = super.becomeFirstResponder()
        if accepted {
            synchronizeStageFocus()
            needsDisplay = true
        }
        return accepted
    }

    override func resignFirstResponder() -> Bool {
        let resigned = super.resignFirstResponder()
        if resigned {
            model?.setKeyboardFocused(false)
            needsDisplay = true
        }
        return resigned
    }

    @objc
    private func focusStage() {
        window?.makeFirstResponder(self)
    }

    @objc
    private func windowFocusChanged(_: Notification) {
        synchronizeStageFocus()
    }

    private func startObservingFocus(in window: NSWindow) {
        for name in [
            NSWindow.didBecomeKeyNotification,
            NSWindow.didResignKeyNotification,
            NSWindow.didUpdateNotification,
        ] {
            NotificationCenter.default.addObserver(
                self,
                selector: #selector(windowFocusChanged(_:)),
                name: name,
                object: window
            )
        }
    }

    private func stopObservingFocus(in window: NSWindow) {
        for name in [
            NSWindow.didBecomeKeyNotification,
            NSWindow.didResignKeyNotification,
            NSWindow.didUpdateNotification,
        ] {
            NotificationCenter.default.removeObserver(self, name: name, object: window)
        }
    }

    private func synchronizeStageFocus() {
        guard let window, window.isKeyWindow,
              let responderView = window.firstResponder as? NSView
        else {
            model?.setKeyboardFocused(false)
            return
        }
        model?.setKeyboardFocused(
            responderView === self || responderView.isDescendant(of: self)
        )
    }
}

struct MetalViewportRepresentable: NSViewRepresentable {
    @ObservedObject var model: MetalViewportModel
    @Environment(\.colorScheme) private var colorScheme

    func makeNSView(context _: Context) -> NSView {
        let host = ViewportHostView(frame: .zero, model: model)
        applyAppearance(to: host)
        model.attach(to: host)
        return host
    }

    func updateNSView(_ nsView: NSView, context _: Context) {
        applyAppearance(to: nsView)
        model.attach(to: nsView)
    }

    private func applyAppearance(to view: NSView) {
        view.appearance = NSAppearance(
            named: colorScheme == .dark ? .darkAqua : .aqua
        )
    }

    static func dismantleNSView(_ nsView: NSView, coordinator _: Void) {
        // The window-owned model destroys its viewport in the window-close path.
        // Removing the borrowed view while the Rust handle is still alive keeps
        // SwiftUI from outliving the native view it hosted.
        for subview in nsView.subviews {
            subview.removeFromSuperview()
        }
    }
}

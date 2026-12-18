import AppKit
import SwiftUI

@MainActor
struct WindowLifecycleObserver: NSViewRepresentable {
    let onClose: @MainActor () -> Void

    init(onClose: @escaping @MainActor () -> Void) {
        self.onClose = onClose
    }

    func makeNSView(context _: Context) -> WindowCloseObservationView {
        WindowCloseObservationView(onClose: onClose)
    }

    func updateNSView(_ nsView: WindowCloseObservationView, context _: Context) {
        nsView.update(onClose: onClose)
        nsView.observeCurrentWindow()
    }

    static func dismantleNSView(
        _ nsView: WindowCloseObservationView,
        coordinator _: Void
    ) {
        nsView.invalidate()
    }
}

@MainActor
final class WindowCloseObservationView: NSView {
    private weak var observedWindow: NSWindow?
    private var onClose: (@MainActor () -> Void)?
    private var didInvoke = false
    private var isInvalidated = false

    init(onClose: @escaping @MainActor () -> Void) {
        self.onClose = onClose
        super.init(frame: .zero)
        isHidden = true
        setAccessibilityElement(false)
    }

    @available(*, unavailable)
    required init?(coder _: NSCoder) {
        fatalError("init(coder:) is unavailable")
    }

    override var intrinsicContentSize: NSSize { .zero }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        observeCurrentWindow()
    }

    func update(onClose: @escaping @MainActor () -> Void) {
        guard !didInvoke, !isInvalidated else { return }
        self.onClose = onClose
    }

    func observeCurrentWindow() {
        guard !didInvoke, !isInvalidated else { return }
        let currentWindow = window
        guard currentWindow !== observedWindow else { return }

        stopObserving()
        observedWindow = currentWindow
        guard let currentWindow else { return }
        NotificationCenter.default.addObserver(
            self,
            selector: #selector(windowWillClose(_:)),
            name: NSWindow.willCloseNotification,
            object: currentWindow
        )
    }

    func invalidate() {
        guard !isInvalidated else { return }
        isInvalidated = true
        stopObserving()
        onClose = nil
    }

    @objc
    private func windowWillClose(_ notification: Notification) {
        guard
            !didInvoke,
            !isInvalidated,
            let closingWindow = notification.object as? NSWindow,
            closingWindow === observedWindow
        else { return }

        didInvoke = true
        stopObserving()
        let action = onClose
        onClose = nil
        action?()
    }

    private func stopObserving() {
        if let observedWindow {
            NotificationCenter.default.removeObserver(
                self,
                name: NSWindow.willCloseNotification,
                object: observedWindow
            )
        }
        observedWindow = nil
    }

    deinit {
        NotificationCenter.default.removeObserver(self)
    }
}

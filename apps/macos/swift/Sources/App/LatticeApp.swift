import AppKit
import SwiftUI

@main
@MainActor
struct LatticeApp: App {
    @NSApplicationDelegateAdaptor(LatticeApplicationDelegate.self)
    private var applicationDelegate

    @StateObject private var session = AppSession.shared
    @AppStorage("lattice.appearance") private var appearance = "system"

    var body: some Scene {
        WindowGroup("Project Hall", id: "project-hall") {
            Group {
                if let fixture = ProcessInfo.processInfo.environment["LATTICE_UI_FIXTURE"], !fixture.isEmpty {
                    if fixture.lowercased() == "welcome" {
                        ProjectHall()
                    } else {
                        Goal9FixtureWorkspaceView(name: fixture)
                    }
                } else {
                    ProjectHall()
                }
            }
            .environmentObject(session)
            .latticeText(.body)
            .environment(\.latticeTextScale, session.textScale)
            .latticeAppSurface()
            .preferredColorScheme(preferredColorScheme)
        }
        .defaultSize(width: 760, height: 460)
        .windowResizability(.contentSize)
        .defaultLaunchBehavior(.presented)

        DocumentGroup(newDocument: { LatticeProjectDocument() }) { configuration in
            StudioView(
                document: configuration.document,
                documentURL: configuration.fileURL
            )
            .environmentObject(session)
            .latticeAppSurface()
            .preferredColorScheme(preferredColorScheme)
        }
        .defaultSize(
            width: LatticeMetrics.windowDefaultWidth,
            height: LatticeMetrics.windowDefaultHeight
        )
        .defaultLaunchBehavior(.suppressed)
        .commands {
            LatticeCommands()
        }

        Settings {
            SettingsView()
                .latticeText(.body)
                .environment(\.latticeTextScale, session.textScale)
                .externalOpenRouting()
                .latticeAppSurface()
                .preferredColorScheme(preferredColorScheme)
        }

        Window("Lattice Help", id: "lattice-help") {
            LatticeHelpView()
                .latticeText(.body)
                .environment(\.latticeTextScale, session.textScale)
                .externalOpenRouting()
                .latticeAppSurface()
                .preferredColorScheme(preferredColorScheme)
        }
        .defaultSize(width: 720, height: 700)
    }

    private var preferredColorScheme: ColorScheme? {
        guard ProcessInfo.processInfo.environment["LATTICE_UI_FIXTURE"] == nil else {
            return nil
        }
        switch appearance {
        case "light": return .light
        case "dark": return .dark
        default: return nil
        }
    }
}

@MainActor
private final class LatticeApplicationDelegate: NSObject, NSApplicationDelegate {
    private var terminationTask: Task<Void, Never>?

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard terminationTask == nil else { return .terminateLater }

        terminationTask = Task {
            // RuntimeService is an actor, so the bounded FFI wait executes away from
            // AppKit's main actor while the application defers termination.
            await AppSession.shared.closeAllWorkspaces()
            try? await RuntimeService.shared.shutdown(timeoutMilliseconds: 5_000)
            sender.reply(toApplicationShouldTerminate: true)
            terminationTask = nil
        }
        return .terminateLater
    }

    func applicationShouldTerminateAfterLastWindowClosed(_: NSApplication) -> Bool {
        true
    }

    func applicationShouldHandleReopen(
        _ sender: NSApplication,
        hasVisibleWindows flag: Bool
    ) -> Bool {
        // Let SwiftUI recreate the launcher when the app has no visible windows.
        guard flag else { return true }
        let documentWindow = sender.windows.first {
            $0.isVisible && $0.title != "Project Hall"
        }
        documentWindow?.makeKeyAndOrderFront(nil)
        return true
    }

}

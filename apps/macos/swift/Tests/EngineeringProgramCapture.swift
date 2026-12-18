import AppKit
import Foundation
import SwiftUI

@main
@MainActor
enum EngineeringProgramCapture {
    private enum CaptureError: LocalizedError {
        case usage
        case renderFailed
        case pngEncodingFailed

        var errorDescription: String? {
            switch self {
            case .usage:
                "usage: EngineeringProgramCapture input.json output.png"
            case .renderFailed:
                "The production EvidenceInspector did not render an image."
            case .pngEncodingFailed:
                "The rendered EvidenceInspector could not be encoded as PNG."
            }
        }
    }

    static func main() throws {
        guard CommandLine.arguments.count == 3 else {
            throw CaptureError.usage
        }
        let input = URL(fileURLWithPath: CommandLine.arguments[1])
        let output = URL(fileURLWithPath: CommandLine.arguments[2])
        let data = try Data(contentsOf: input)
        let project = try JSONDecoder().decode(
            UniversalProjectDocument.self,
            from: data
        )

        _ = NSApplication.shared
        let document = LatticeProjectDocument()
        let store = WorkspaceStore(document: document, documentURL: nil)
        store.designName = "Universal engineering program"
        store.designSummary = "Deterministic native projection fixture"
        store.selection = .design
        store.universalProject = project

        let logicalSize = NSSize(width: 520, height: 2_200)
        let hostingView = NSHostingView(
            rootView: EvidenceInspector(store: store)
                .frame(
                    width: logicalSize.width,
                    height: logicalSize.height,
                    alignment: .top
                )
                .environment(\.colorScheme, .light)
        )
        hostingView.frame = NSRect(origin: .zero, size: logicalSize)
        let window = NSWindow(
            contentRect: hostingView.frame,
            styleMask: [.borderless],
            backing: .buffered,
            defer: false
        )
        window.contentView = hostingView
        window.orderFrontRegardless()
        hostingView.needsLayout = true
        hostingView.layoutSubtreeIfNeeded()
        RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.2))

        guard let representation = NSBitmapImageRep(
            bitmapDataPlanes: nil,
            pixelsWide: 1_040,
            pixelsHigh: 4_400,
            bitsPerSample: 8,
            samplesPerPixel: 4,
            hasAlpha: true,
            isPlanar: false,
            colorSpaceName: .deviceRGB,
            bytesPerRow: 0,
            bitsPerPixel: 0
        ) else {
            throw CaptureError.renderFailed
        }
        representation.size = logicalSize
        hostingView.cacheDisplay(in: hostingView.bounds, to: representation)
        window.orderOut(nil)

        guard let bitmap = representation.bitmapData else {
            throw CaptureError.renderFailed
        }
        var nonwhitePixels = 0
        for row in 0 ..< representation.pixelsHigh {
            let bytes = bitmap + row * representation.bytesPerRow
            for column in 0 ..< representation.pixelsWide {
                let pixel = bytes + column * 4
                if pixel[0] < 245 || pixel[1] < 245 || pixel[2] < 245 {
                    nonwhitePixels += 1
                }
            }
        }
        guard nonwhitePixels > 10_000 else {
            throw CaptureError.renderFailed
        }
        guard let png = representation.representation(
            using: .png,
            properties: [:]
        ) else {
            throw CaptureError.pngEncodingFailed
        }
        try FileManager.default.createDirectory(
            at: output.deletingLastPathComponent(),
            withIntermediateDirectories: true
        )
        try png.write(to: output, options: .atomic)
        print("Captured \(output.path)")
    }
}

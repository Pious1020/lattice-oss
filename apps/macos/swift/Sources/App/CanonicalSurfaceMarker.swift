/// Stable package identity for the supported SwiftUI application surface.
///
/// This is intentionally Swift-owned rather than supplied by the Rust bridge. The
/// package validator checks the exported symbol and marker value so a legacy Rust
/// executable cannot be installed as the canonical Lattice product.
private enum CanonicalSurfaceMarker {
    static let value: StaticString = "lattice.swiftui.canonical.v1"

    static var pointer: UnsafePointer<CChar> {
        UnsafeRawPointer(value.utf8Start).assumingMemoryBound(to: CChar.self)
    }
}

@_cdecl("lattice_swiftui_canonical_surface_marker")
public func lattice_swiftui_canonical_surface_marker() -> UnsafePointer<CChar> {
    CanonicalSurfaceMarker.pointer
}

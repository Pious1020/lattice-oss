# Lattice native macOS design reference

Status: retained HIG research and historical architecture rationale.

This directory records the native presentation principles behind the original
Swift/SwiftUI/AppKit application and Rust-owned Metal viewport. The current
canonical product contract and verification live in `apps/macos/README.md`,
`apps/macos/HANDOFF_SWIFT_UI.md`, and `apps/macos/HANDOFF_RUST_BRIDGE.md`.

The redesign is based on three independent, complete passes over the
owner-supplied Apple HIG export plus current first-party Apple documentation and
WWDC examples:

- `HIG_FOUNDATIONS_CONTRACT.md` covers platform character, materials, layout,
  typography, motion, color, symbols, writing, and accessibility.
- `HIG_WORKFLOWS_CONTRACT.md` covers document, file, drag, loading, feedback,
  undo, navigation, and creation/iteration workflows.
- `HIG_CONTROLS_AND_EXAMPLES.md` covers exact native controls, menus, search,
  sidebar/inspector behavior, progress, current Liquid Glass APIs, and Apple
  examples.
- `RADICAL_ARCHITECTURE.md` records how those reports were resolved for the
  original implementation; its Forge Shelf and legacy Rust app references are
  historical rather than current product guidance.

The owner-supplied HIG export is reference material, not a repository artifact.
Do not copy, commit, or redistribute it.

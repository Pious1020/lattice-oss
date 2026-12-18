# Native engineering-program fixture proof

This is a deterministic fixture render, not a live backend session. It mounts the
production `EvidenceInspector` in a native `NSHostingView`, decodes
`apps/macos/crates/lattice-core/tests/fixtures/engineering_program.json` through
`UniversalProjectDocument`, and injects the generated-CAD capability through its
typed Swift model.

The checked renderer compiles against every production Swift source except the
app entry point, using the same bridge, target, concurrency, and warning flags
as `apps/macos/scripts/test-swift.sh`. The exact capture invocation is:

```sh
apps/macos/scripts/capture-engineering-program.sh \
  apps/macos/crates/lattice-core/tests/fixtures/engineering_program.json \
  apps/macos/proof/ume-engineering-program/native-engineering-program-fixture.png
```

Visual inspection confirmed all four bounded sections render without truncation:
Engineering lifecycle, Evidence truth, Capabilities and acquisition, and Program
controls. The fixture deliberately keeps production release pending and its
release boundary in draft; it does not claim a live release or backend session.
The PNG is 1040 × 4400 pixels and has SHA-256
`afd2d92e5bed815ebb34db9efcb6ae04a41ca1427c455e79674e320c9684587d`.

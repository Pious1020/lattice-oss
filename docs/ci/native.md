# Native macOS CI

`.github/workflows/native.yml` is the first-class macOS lane. It runs on a
macOS 26 runner with explicit permissions, timeout, concurrency, an exact Rust
1.88 toolchain, the Xcode 26.3 line, and an
ephemeral `CARGO_TARGET_DIR` under `RUNNER_TEMP`. All provider keys are removed
from Rust, Swift, package, and localhost fixture commands.

The gate runs Rust formatting, workspace/all-target Clippy with warnings denied,
workspace/all-target tests (including the bridge-owned localhost/viewport smoke
modules exactly once), a release-dylib-linked Swift viewport smoke, and the
package fixture. The linked Swift smoke compiles the real viewport adapter with
warnings-as-errors and complete concurrency checking, then exercises Metal,
selection, camera persistence, replacement rollback, and teardown. The
compile/link gate is always enforced. If the runner exposes no Metal device,
the runtime portion reports an explicit `SKIP` capability result, matching the
existing Rust smoke contract instead of pretending a viewport ran. The
package fixture compiles Swift with warnings-as-errors and complete strict
concurrency, then validates the embedded bridge dylib, architectures, export
and rpath, signatures, document UTI, personal-path rejection, and atomic
rollback/replacement.

The final release-surface check invokes `scripts/ci/repository_hygiene.py` via
its standard-library API over tracked `apps/macos` paths only. It checks actual
credential and personal-path values while allowing source identifiers and
documentation mentions. Cargo falls back to `RUNNER_TEMP`, `TMPDIR`, or `/tmp`,
never a repository-local target directory.

Accessibility (AX) is intentionally outside the hosted result. GitHub-hosted
runners do not provide a trusted interactive AX session, and this repository
does not schedule pull-request code on a persistent self-hosted runner. The
workflow emits an explicit `Accessibility not evaluated` notice and reports no
AX result; the native job's success therefore does not claim that an AX audit
ran.

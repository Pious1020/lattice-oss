#!/bin/zsh
set -euo pipefail

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
REPOSITORY_ROOT=$(git -C "$SCRIPT_DIR/../.." rev-parse --show-toplevel)

# Keep the process cwd at the repository root. The Rust bridge uses it to discover
# and start the repository-local API when no configured endpoint is already healthy.
cd "$REPOSITORY_ROOT"
bundle_path=$("$SCRIPT_DIR/package-app.sh" | tail -n 1)
[[ "$bundle_path" == *.app ]] || {
    echo "package script did not report an application bundle" >&2
    exit 1
}

executable="$bundle_path/Contents/MacOS/Lattice"
[[ -x "$executable" ]] || {
    echo "packaged Lattice executable is missing at $executable" >&2
    exit 1
}

# Distribution packaging deliberately leaves the bundle unsigned for a later signing and
# notarization step. The developer launcher executes that same bundle immediately, and the
# Apple Silicon kernel refuses a Mach-O with no signature at all. Apply an ad-hoc signature
# only at this launch boundary: no identity, key, entitlement, or release claim is added,
# and the next package-app invocation still produces the canonical unsigned artifact.
codesign --force --deep --sign - "$bundle_path"

exec "$executable" "$@"

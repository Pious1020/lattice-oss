#!/bin/zsh
set -euo pipefail

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
MACOS_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
REPOSITORY_ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/../../.." && pwd -P)
CARGO_TARGET_DIR=${CARGO_TARGET_DIR:-"${TMPDIR:-/tmp}/lattice-macos-swift-tests-cargo"}
case "$CARGO_TARGET_DIR" in
    /*) ;;
    *) CARGO_TARGET_DIR="$MACOS_DIR/$CARGO_TARGET_DIR" ;;
esac
export CARGO_TARGET_DIR

scratch_root=${TMPDIR:-/tmp}
mkdir -p "$scratch_root"
scratch_root=$(CDPATH= cd -- "$scratch_root" && pwd -P)
test_root=$(mktemp -d "$scratch_root/lattice-swift-tests.XXXXXX")
test_root=$(CDPATH= cd -- "$test_root" && pwd -P)
cleanup() {
    local exit_status=$?
    trap - EXIT HUP INT TERM
    if [[ -e "$test_root" || -L "$test_root" ]]; then
        if ! python3 "$REPOSITORY_ROOT/scripts/ci/safe_remove.py" \
            --target "$test_root" \
            --allowed-root "$scratch_root" \
            >/dev/null; then
            echo "could not safely remove Swift test root $test_root" >&2
            exit_status=1
        fi
    fi
    exit "$exit_status"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
    cargo build \
    --manifest-path "$MACOS_DIR/Cargo.toml" \
    --package lattice-swift-bridge \
    --lib \
    --locked

SDK_PATH=${SDK_PATH:-$(xcrun --sdk macosx --show-sdk-path)}
case "$(uname -m)" in
    arm64) default_target="arm64-apple-macosx26.0" ;;
    x86_64) default_target="x86_64-apple-macosx26.0" ;;
    *) echo "unsupported Swift test architecture: $(uname -m)" >&2; exit 1 ;;
esac
SWIFT_TARGET=${SWIFT_TARGET:-$default_target}
BRIDGE_HEADER="$MACOS_DIR/crates/lattice-swift-bridge/include/lattice_swift_bridge.h"
bridge="$CARGO_TARGET_DIR/debug/liblattice_swift_bridge.dylib"
[[ -f "$bridge" ]] || { echo "debug bridge was not produced" >&2; exit 1; }

all_sources=("$MACOS_DIR"/swift/Sources/**/*.swift(N.))
testable_sources=(${all_sources:#*/App/LatticeApp.swift})
tests=(
    "$MACOS_DIR/swift/Tests/Goal9StateFixtureSuite.swift"
    "$MACOS_DIR/swift/Tests/HistoryStateFixtureSuite.swift"
    "$MACOS_DIR/swift/Tests/ViewportBridgeSmoke.swift"
)

env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY xcrun swiftc \
    -parse-as-library \
    -warnings-as-errors \
    -strict-concurrency=complete \
    -warn-concurrency \
    -target "$SWIFT_TARGET" \
    -sdk "$SDK_PATH" \
    -import-objc-header "$BRIDGE_HEADER" \
    "${testable_sources[@]}" \
    "${tests[@]}" \
    -L "$CARGO_TARGET_DIR/debug" \
    -llattice_swift_bridge \
    -framework SwiftUI \
    -framework AppKit \
    -framework MetalKit \
    -framework ScreenCaptureKit \
    -Xlinker -rpath \
    -Xlinker "$CARGO_TARGET_DIR/debug" \
    -o "$test_root/ViewportBridgeSmoke"

env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
    "$test_root/ViewportBridgeSmoke"

printf 'Swift tests passed: Goal 9 and history state fixtures, protocol-v1 assistant replay guards, and native Metal viewport smoke\n'

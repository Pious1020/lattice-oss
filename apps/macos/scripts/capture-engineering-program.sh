#!/bin/zsh
set -euo pipefail

if (( $# != 2 )); then
    echo "usage: $0 input.json output.png" >&2
    exit 64
fi

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
MACOS_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
REPOSITORY_ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/../../.." && pwd -P)
input=$1
output=$2
case "$input" in
    /*) ;;
    *) input="$(pwd)/$input" ;;
esac
case "$output" in
    /*) ;;
    *) output="$(pwd)/$output" ;;
esac
[[ -f "$input" ]] || { echo "engineering-program input is missing" >&2; exit 1; }

scratch_root=${TMPDIR:-/tmp}
mkdir -p "$scratch_root"
scratch_root=$(CDPATH= cd -- "$scratch_root" && pwd -P)
capture_root=$(mktemp -d "$scratch_root/lattice-engineering-program-capture.XXXXXX")
capture_root=$(CDPATH= cd -- "$capture_root" && pwd -P)
cleanup() {
    local exit_status=$?
    trap - EXIT HUP INT TERM
    if [[ -e "$capture_root" || -L "$capture_root" ]]; then
        if ! python3 "$REPOSITORY_ROOT/scripts/ci/safe_remove.py" \
            --target "$capture_root" \
            --allowed-root "$scratch_root" \
            >/dev/null; then
            echo "could not safely remove capture root $capture_root" >&2
            exit_status=1
        fi
    fi
    exit "$exit_status"
}
trap cleanup EXIT HUP INT TERM

CARGO_TARGET_DIR=${CARGO_TARGET_DIR:-"$capture_root/cargo-target"}
case "$CARGO_TARGET_DIR" in
    /*) ;;
    *) CARGO_TARGET_DIR="$capture_root/$CARGO_TARGET_DIR" ;;
esac
export CARGO_TARGET_DIR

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
    *) echo "unsupported Swift capture architecture: $(uname -m)" >&2; exit 1 ;;
esac
SWIFT_TARGET=${SWIFT_TARGET:-$default_target}
BRIDGE_HEADER="$MACOS_DIR/crates/lattice-swift-bridge/include/lattice_swift_bridge.h"
bridge="$CARGO_TARGET_DIR/debug/liblattice_swift_bridge.dylib"
[[ -f "$bridge" ]] || { echo "debug bridge was not produced" >&2; exit 1; }

all_sources=("$MACOS_DIR"/swift/Sources/**/*.swift(N.))
testable_sources=(${all_sources:#*/App/LatticeApp.swift})
capture_source="$MACOS_DIR/swift/Tests/EngineeringProgramCapture.swift"
renderer="$capture_root/EngineeringProgramCapture"

env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY xcrun swiftc \
    -parse-as-library \
    -warnings-as-errors \
    -strict-concurrency=complete \
    -warn-concurrency \
    -target "$SWIFT_TARGET" \
    -sdk "$SDK_PATH" \
    -import-objc-header "$BRIDGE_HEADER" \
    "${testable_sources[@]}" \
    "$capture_source" \
    -L "$CARGO_TARGET_DIR/debug" \
    -llattice_swift_bridge \
    -framework SwiftUI \
    -framework AppKit \
    -framework MetalKit \
    -framework ScreenCaptureKit \
    -Xlinker -rpath \
    -Xlinker "$CARGO_TARGET_DIR/debug" \
    -o "$renderer"

env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
    "$renderer" "$input" "$output"

png_signature=$(od -An -tx1 -N8 "$output" | tr -d '[:space:]')
[[ "$png_signature" == 89504e470d0a1a0a ]] || {
    echo "engineering-program capture is not a PNG" >&2
    exit 1
}
metadata=$(sips -g format -g pixelWidth -g pixelHeight "$output" 2>/dev/null)
format=$(sed -n 's/^[[:space:]]*format: //p' <<< "$metadata")
width=$(sed -n 's/^[[:space:]]*pixelWidth: //p' <<< "$metadata")
height=$(sed -n 's/^[[:space:]]*pixelHeight: //p' <<< "$metadata")
[[ "$format" == png && "$width" == 1040 && "$height" == 4400 ]] || {
    echo "engineering-program capture must be a 1040x4400 PNG" >&2
    exit 1
}
printf 'Validated %s (%sx%s)\n' "$output" "$width" "$height"

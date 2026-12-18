#!/bin/zsh
set -euo pipefail

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
MACOS_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
BUNDLE_DIR=${BUNDLE_DIR:-"$MACOS_DIR/dist/Lattice.app"}
case "$BUNDLE_DIR" in
    /*) ;;
    *) BUNDLE_DIR="$MACOS_DIR/$BUNDLE_DIR" ;;
esac
case "$BUNDLE_DIR" in
    /|*.app/) echo "BUNDLE_DIR must name a non-root .app bundle" >&2; exit 1 ;;
    *.app) ;;
    *) echo "BUNDLE_DIR must end in .app" >&2; exit 1 ;;
esac

MACOSX_DEPLOYMENT_TARGET=26.0
export MACOSX_DEPLOYMENT_TARGET

REPOSITORY_ROOT=$(git -C "$MACOS_DIR" rev-parse --show-toplevel)
DEPENDENCY_LICENSES="$MACOS_DIR/Resources/RUST_THIRD_PARTY_LICENSES.json"
DEPENDENCY_NOTICE_TOOL="$REPOSITORY_ROOT/scripts/ci/supply_chain/dependency_notices.py"
if ! python3 "$DEPENDENCY_NOTICE_TOOL" validate \
    "$DEPENDENCY_LICENSES" \
    --ecosystem rust; then
    echo "authoritative Rust dependency license inventory failed validation" >&2
    exit 1
fi
SOURCE_HOME=${HOME:?HOME must be set for reproducible source-path remapping}
rustflags=${RUSTFLAGS:-}
rustflags="${rustflags:+$rustflags }--remap-path-prefix=$REPOSITORY_ROOT=/build/lattice"
rustflags="$rustflags --remap-path-prefix=$SOURCE_HOME=/build/home"

cd "$MACOS_DIR"
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
    cargo fetch \
    --manifest-path Cargo.toml \
    --locked

env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
    CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-1}" \
    RUSTFLAGS="$rustflags" \
    cargo rustc \
    --manifest-path Cargo.toml \
    --package lattice-swift-bridge \
    --lib \
    --release \
    --locked \
    -- \
    -C link-arg=-Wl,-no_adhoc_codesign

if ! python3 "$DEPENDENCY_NOTICE_TOOL" validate \
    "$DEPENDENCY_LICENSES" \
    --ecosystem rust \
    --verify-sources; then
    echo "authoritative Rust dependency license sources failed verification" >&2
    exit 1
fi

TARGET_DIR=${CARGO_TARGET_DIR:-target}
case "$TARGET_DIR" in
    /*) ;;
    *) TARGET_DIR="$MACOS_DIR/$TARGET_DIR" ;;
esac
SOURCE_DYLIB="$TARGET_DIR/release/liblattice_swift_bridge.dylib"
BRIDGE_HEADER="$MACOS_DIR/crates/lattice-swift-bridge/include/lattice_swift_bridge.h"
SWIFT_SOURCES_DIR=${SWIFT_SOURCES_DIR:-"$MACOS_DIR/swift/Sources"}
BRIDGE_INSTALL_NAME="@rpath/liblattice_swift_bridge.dylib"

if [ ! -f "$SOURCE_DYLIB" ]; then
    echo "compiled bridge library was not found at $SOURCE_DYLIB" >&2
    exit 1
fi
if [ ! -f "$BRIDGE_HEADER" ]; then
    echo "authoritative bridge header was not found at $BRIDGE_HEADER" >&2
    exit 1
fi
if [ ! -d "$SWIFT_SOURCES_DIR" ]; then
    echo "Swift source directory was not found at $SWIFT_SOURCES_DIR" >&2
    exit 1
fi

source_dylib_id=$(otool -D "$SOURCE_DYLIB" | sed -n '2p')
if [ "$source_dylib_id" != "$BRIDGE_INSTALL_NAME" ]; then
    echo "bridge install name is '$source_dylib_id'; expected '$BRIDGE_INSTALL_NAME'" >&2
    exit 1
fi

swift_sources=("$SWIFT_SOURCES_DIR"/**/*.swift(N.))
if (( ${#swift_sources[@]} == 0 )); then
    echo "no Swift application sources were found under $SWIFT_SOURCES_DIR" >&2
    exit 1
fi

case "$(uname -m)" in
    arm64) default_swift_target="arm64-apple-macosx26.0" ;;
    x86_64) default_swift_target="x86_64-apple-macosx26.0" ;;
    *) echo "unsupported build architecture: $(uname -m)" >&2; exit 1 ;;
esac
SWIFT_TARGET=${SWIFT_TARGET:-$default_swift_target}
SDK_PATH=${SDK_PATH:-$(xcrun --sdk macosx --show-sdk-path)}
swift_architecture=${SWIFT_TARGET%%-*}
if [[ -z "$swift_architecture" || "$swift_architecture" == "$SWIFT_TARGET" ]]; then
    echo "SWIFT_TARGET must begin with a target architecture: $SWIFT_TARGET" >&2
    exit 1
fi
if ! lipo "$SOURCE_DYLIB" -verify_arch "$swift_architecture" >/dev/null 2>&1; then
    bridge_architectures=$(lipo -archs "$SOURCE_DYLIB")
    echo "SWIFT_TARGET architecture '$swift_architecture' is not present in the host-built bridge ($bridge_architectures)" >&2
    exit 1
fi

bundle_parent=$(dirname -- "$BUNDLE_DIR")
mkdir -p "$bundle_parent"
bundle_parent=$(CDPATH= cd -- "$bundle_parent" && pwd -P)
staging_root=$(mktemp -d "$bundle_parent/.lattice-package.XXXXXX")
staging_root=$(CDPATH= cd -- "$staging_root" && pwd -P)
staged_bundle="$staging_root/Lattice.app"
previous_bundle="$staging_root/Previous-Lattice.app"
uncommitted_bundle="$staging_root/Uncommitted-Lattice.app"
contents_dir="$staged_bundle/Contents"
macos_bin_dir="$contents_dir/MacOS"
frameworks_dir="$contents_dir/Frameworks"
had_previous_bundle=0
replacement_started=0
replacement_committed=0

cleanup() {
    local exit_status=$?
    trap - EXIT HUP INT TERM

    if (( replacement_started && ! replacement_committed )); then
        if [[ -e "$previous_bundle" ]]; then
            if [[ -e "$BUNDLE_DIR" ]]; then
                if ! mv "$BUNDLE_DIR" "$uncommitted_bundle"; then
                    echo "could not move the uncommitted bundle aside during restoration" >&2
                    exit_status=1
                fi
            fi
            if [[ ! -e "$BUNDLE_DIR" ]] && ! mv "$previous_bundle" "$BUNDLE_DIR"; then
                echo "could not restore the previous bundle from $previous_bundle" >&2
                exit_status=1
            fi
        elif (( ! had_previous_bundle )) && [[ ! -e "$staged_bundle" && -e "$BUNDLE_DIR" ]]; then
            if ! mv "$BUNDLE_DIR" "$uncommitted_bundle"; then
                echo "could not remove the uncommitted first bundle" >&2
                exit_status=1
            fi
        fi
    fi

    if [[ -e "$staging_root" || -L "$staging_root" ]]; then
        if ! python3 "$REPOSITORY_ROOT/scripts/ci/safe_remove.py" \
            --target "$staging_root" \
            --allowed-root "$bundle_parent" \
            >/dev/null; then
            echo "could not safely remove package staging root $staging_root" >&2
            exit_status=1
        fi
    fi
    exit "$exit_status"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir -p "$macos_bin_dir" "$frameworks_dir" "$contents_dir/Resources"
install -m 0644 "$SCRIPT_DIR/Info.plist" "$contents_dir/Info.plist"
install -m 0755 "$SOURCE_DYLIB" "$frameworks_dir/liblattice_swift_bridge.dylib"
install -m 0644 \
    "$DEPENDENCY_LICENSES" \
    "$contents_dir/Resources/RUST_THIRD_PARTY_LICENSES.json"

# The icon is generated, not committed as an opaque blob — regenerate it with
# apps/macos/scripts/generate-app-icon.py. Fail closed: Info.plist names
# CFBundleIconFile, so a missing .icns would ship a bundle whose declared icon
# does not exist and silently fall back to the generic application icon.
if [[ ! -f "$SCRIPT_DIR/Lattice.icns" ]]; then
    echo "error: $SCRIPT_DIR/Lattice.icns is missing." >&2
    echo "       Regenerate it with: python apps/macos/scripts/generate-app-icon.py" >&2
    exit 1
fi
install -m 0644 "$SCRIPT_DIR/Lattice.icns" "$contents_dir/Resources/Lattice.icns"

env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY xcrun swiftc \
    -O \
    -whole-module-optimization \
    -warnings-as-errors \
    -strict-concurrency=complete \
    -warn-concurrency \
    -parse-as-library \
    -target "$SWIFT_TARGET" \
    -sdk "$SDK_PATH" \
    -debug-prefix-map "$REPOSITORY_ROOT=/build/lattice" \
    -debug-prefix-map "$SOURCE_HOME=/build/home" \
    -file-prefix-map "$REPOSITORY_ROOT=/build/lattice" \
    -file-prefix-map "$SOURCE_HOME=/build/home" \
    -import-objc-header "$BRIDGE_HEADER" \
    "${swift_sources[@]}" \
    -L "$TARGET_DIR/release" \
    -llattice_swift_bridge \
    -framework SwiftUI \
    -framework AppKit \
    -framework MetalKit \
    -framework ScreenCaptureKit \
    -Xlinker -rpath \
    -Xlinker @executable_path/../Frameworks \
    -Xlinker -no_adhoc_codesign \
    -o "$macos_bin_dir/Lattice"

plutil -lint "$contents_dir/Info.plist" >/dev/null

# This package is intentionally unsigned. The linker is explicitly instructed
# not to synthesize an ad-hoc signature.
"$SCRIPT_DIR/validate-package.sh" "$staged_bundle"

if [[ -e "$BUNDLE_DIR" ]]; then
    had_previous_bundle=1
fi
replacement_started=1
if (( had_previous_bundle )); then
    mv "$BUNDLE_DIR" "$previous_bundle"
fi
mv "$staged_bundle" "$BUNDLE_DIR"

if [[ ${LATTICE_PACKAGE_TEST_FAIL_AFTER_INSTALL:-0} == 1 ]]; then
    echo "injected package failure after installation" >&2
    exit 70
fi
"$SCRIPT_DIR/validate-package.sh" "$BUNDLE_DIR"
replacement_committed=1

printf '%s\n' "$BUNDLE_DIR"

#!/bin/zsh
set -euo pipefail

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
REPOSITORY_ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/../../.." && pwd -P)
scratch_root=${TMPDIR:-/tmp}
mkdir -p "$scratch_root"
scratch_root=$(CDPATH= cd -- "$scratch_root" && pwd -P)
fixture_root=$(mktemp -d "$scratch_root/lattice-package-fixture.XXXXXX")
fixture_root=$(CDPATH= cd -- "$fixture_root" && pwd -P)

cleanup() {
    local exit_status=$?
    trap - EXIT HUP INT TERM
    if [[ -e "$fixture_root" || -L "$fixture_root" ]]; then
        if ! python3 "$REPOSITORY_ROOT/scripts/ci/safe_remove.py" \
            --target "$fixture_root" \
            --allowed-root "$scratch_root" \
            >/dev/null; then
            echo "could not safely remove package fixture root $fixture_root" >&2
            exit_status=1
        fi
    fi
    exit "$exit_status"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

export CARGO_TARGET_DIR="$fixture_root/cargo-target"
export CARGO_HOME="$fixture_root/cargo-home"
export BUNDLE_DIR="$fixture_root/Lattice.app"

package_output=$("$SCRIPT_DIR/package-app.sh")
[[ "${package_output##*$'\n'}" == "$BUNDLE_DIR" ]] || {
    echo "package script did not report the expected fixture bundle" >&2
    exit 1
}

"$SCRIPT_DIR/scan-native-privacy.sh" "$BUNDLE_DIR"
original_bundle_inode=$(stat -f %i "$BUNDLE_DIR")

path_leak_bundle="$fixture_root/PathLeak.app"
cp -R "$BUNDLE_DIR" "$path_leak_bundle"
printf '\n/%s/fixture-owner/private-source.swift\n' Users \
    >>"$path_leak_bundle/Contents/Frameworks/liblattice_swift_bridge.dylib"
if "$SCRIPT_DIR/validate-package.sh" "$path_leak_bundle" \
    >"$fixture_root/path-leak.log" 2>&1; then
    echo "a bundle containing a personal path unexpectedly validated" >&2
    exit 1
fi
grep -F "embedded binaries contain a personal absolute path" \
    "$fixture_root/path-leak.log" >/dev/null || {
    echo "personal-path rejection did not produce the expected diagnostic" >&2
    exit 1
}

credential_leak_bundle="$fixture_root/CredentialLeak.app"
cp -R "$BUNDLE_DIR" "$credential_leak_bundle"
printf '\n%s%sfixtureCredentialValue1234567890\n' sk - \
    >>"$credential_leak_bundle/Contents/Frameworks/liblattice_swift_bridge.dylib"
if "$SCRIPT_DIR/validate-package.sh" "$credential_leak_bundle" \
    >"$fixture_root/credential-leak.log" 2>&1; then
    echo "a bundle containing a credential-shaped value unexpectedly validated" >&2
    exit 1
fi
grep -F "embedded binaries contain a credential-shaped value" \
    "$fixture_root/credential-leak.log" >/dev/null || {
    echo "credential-shaped rejection did not produce the expected diagnostic" >&2
    exit 1
}

license_tamper_bundle="$fixture_root/LicenseTamper.app"
cp -R "$BUNDLE_DIR" "$license_tamper_bundle"
printf '\n' \
    >>"$license_tamper_bundle/Contents/Resources/RUST_THIRD_PARTY_LICENSES.json"
if "$SCRIPT_DIR/validate-package.sh" "$license_tamper_bundle" \
    >"$fixture_root/license-tamper.log" 2>&1; then
    echo "a bundle containing a modified dependency license inventory unexpectedly validated" >&2
    exit 1
fi
grep -F "bundled Rust dependency license inventory differs" \
    "$fixture_root/license-tamper.log" >/dev/null || {
    echo "dependency-license tamper rejection did not produce the expected diagnostic" >&2
    exit 1
}

wrong_surface_bundle="$fixture_root/WrongSurface.app"
cp -R "$BUNDLE_DIR" "$wrong_surface_bundle"
cp "$wrong_surface_bundle/Contents/Frameworks/liblattice_swift_bridge.dylib" \
    "$wrong_surface_bundle/Contents/MacOS/Lattice"
chmod 0755 "$wrong_surface_bundle/Contents/MacOS/Lattice"
if "$SCRIPT_DIR/validate-package.sh" "$wrong_surface_bundle" \
    >"$fixture_root/wrong-surface.log" 2>&1; then
    echo "a bundle with the non-SwiftUI executable unexpectedly validated" >&2
    exit 1
fi
grep -F "SwiftUI canonical-surface marker symbol" \
    "$fixture_root/wrong-surface.log" >/dev/null || {
    echo "wrong executable rejection did not produce the expected marker diagnostic" >&2
    exit 1
}

if LATTICE_PACKAGE_TEST_FAIL_AFTER_INSTALL=1 \
    "$SCRIPT_DIR/package-app.sh" >"$fixture_root/injected-failure.log" 2>&1; then
    echo "injected post-install failure unexpectedly succeeded" >&2
    exit 1
fi
restored_bundle_inode=$(stat -f %i "$BUNDLE_DIR")
[[ "$restored_bundle_inode" == "$original_bundle_inode" ]] || {
    echo "the prior bundle was not restored after an installation failure" >&2
    exit 1
}
"$SCRIPT_DIR/validate-package.sh" "$BUNDLE_DIR"

replacement_output=$("$SCRIPT_DIR/package-app.sh")
[[ "${replacement_output##*$'\n'}" == "$BUNDLE_DIR" ]] || {
    echo "replacement package did not report the expected fixture bundle" >&2
    exit 1
}
replacement_bundle_inode=$(stat -f %i "$BUNDLE_DIR")
[[ "$replacement_bundle_inode" != "$original_bundle_inode" ]] || {
    echo "successful packaging did not replace the previous bundle" >&2
    exit 1
}
"$SCRIPT_DIR/validate-package.sh" "$BUNDLE_DIR"

case "$(uname -m)" in
    arm64) mismatched_target="x86_64-apple-macosx26.0" ;;
    x86_64) mismatched_target="arm64-apple-macosx26.0" ;;
    *) echo "unsupported fixture architecture: $(uname -m)" >&2; exit 1 ;;
esac
if SWIFT_TARGET="$mismatched_target" BUNDLE_DIR="$fixture_root/WrongArch.app" \
    "$SCRIPT_DIR/package-app.sh" >"$fixture_root/wrong-arch.log" 2>&1; then
    echo "mismatched Swift architecture unexpectedly packaged" >&2
    exit 1
fi
grep -F "is not present in the host-built bridge" "$fixture_root/wrong-arch.log" >/dev/null || {
    echo "mismatched Swift architecture did not produce the expected diagnostic" >&2
    exit 1
}
[[ ! -e "$fixture_root/WrongArch.app" ]] || {
    echo "mismatched Swift architecture left a bundle behind" >&2
    exit 1
}

mkdir "$fixture_root/empty-swift-sources"
if SWIFT_SOURCES_DIR="$fixture_root/empty-swift-sources" \
    BUNDLE_DIR="$fixture_root/EmptySources.app" \
    "$SCRIPT_DIR/package-app.sh" >"$fixture_root/empty-sources.log" 2>&1; then
    echo "an empty Swift source directory unexpectedly packaged" >&2
    exit 1
fi
grep -F "no Swift application sources were found" "$fixture_root/empty-sources.log" >/dev/null || {
    echo "empty Swift sources did not produce the expected diagnostic" >&2
    exit 1
}
[[ ! -e "$fixture_root/EmptySources.app" ]] || {
    echo "empty Swift sources left a bundle behind" >&2
    exit 1
}

printf 'Package fixture passed: unsigned native Swift executable, document UTIs, embedded bridge, dependency licenses, rpath, rollback, replacement, native privacy, source/path/credential validation, and architecture validation\n'

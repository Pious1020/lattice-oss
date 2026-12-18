#!/bin/zsh
set -euo pipefail

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
REPOSITORY_ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/../../.." && pwd -P)

if (( $# != 1 )); then
    echo "usage: $0 /path/to/Lattice.app" >&2
    exit 64
fi

bundle_dir=$1
contents_dir="$bundle_dir/Contents"
plist="$contents_dir/Info.plist"
executable="$contents_dir/MacOS/Lattice"
bridge="$contents_dir/Frameworks/liblattice_swift_bridge.dylib"
dependency_licenses="$contents_dir/Resources/RUST_THIRD_PARTY_LICENSES.json"
source_dependency_licenses="$SCRIPT_DIR/../Resources/RUST_THIRD_PARTY_LICENSES.json"
dependency_notice_tool="$REPOSITORY_ROOT/scripts/ci/supply_chain/dependency_notices.py"
bridge_install_name="@rpath/liblattice_swift_bridge.dylib"
frameworks_rpath="@executable_path/../Frameworks"
canonical_marker_symbol="_lattice_swiftui_canonical_surface_marker"
canonical_marker_value="lattice.swiftui.canonical.v1"

fail() {
    echo "package validation failed: $*" >&2
    exit 1
}

[[ -d "$bundle_dir" ]] || fail "bundle not found at $bundle_dir"
[[ -f "$plist" ]] || fail "Info.plist is missing"
[[ -x "$executable" ]] || fail "main executable is missing or not executable"
[[ -x "$bridge" ]] || fail "embedded bridge is missing or not executable"

executable_symbols=$(nm -gj "$executable" 2>/dev/null) || \
    fail "could not inspect the main executable symbols"
print -r -- "$executable_symbols" | grep -Fx "$canonical_marker_symbol" >/dev/null || \
    fail "main executable is missing the SwiftUI canonical-surface marker symbol"
LC_ALL=C strings "$executable" | grep -Fx "$canonical_marker_value" >/dev/null || \
    fail "main executable is missing the SwiftUI canonical-surface marker value"

[[ -f "$dependency_notice_tool" ]] || \
    fail "dependency license inventory validator is missing"
[[ -f "$source_dependency_licenses" ]] || \
    fail "authoritative Rust dependency license inventory is missing"
if ! python3 "$dependency_notice_tool" validate \
    "$source_dependency_licenses" \
    --ecosystem rust \
    --verify-sources; then
    fail "authoritative Rust dependency license sources failed verification"
fi
[[ -f "$dependency_licenses" ]] || \
    fail "Rust dependency license inventory is missing from the bundle"
cmp -s "$source_dependency_licenses" "$dependency_licenses" || \
    fail "bundled Rust dependency license inventory differs from the authoritative source"

embedded_strings=$(mktemp "${TMPDIR:-/tmp}/lattice-package-strings.XXXXXX")
cleanup() {
    rm -f "$embedded_strings"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
strings "$executable" "$bridge" >"$embedded_strings"
personal_home_pattern='/'"Users/"'[^/[:space:]]+'
provider_token_pattern='s''k-[A-Za-z0-9_-]{20,}|AI''za[A-Za-z0-9_-]{20,}|xo''x[baprs]-[A-Za-z0-9-]{20,}'
if LC_ALL=C grep -E "$personal_home_pattern" "$embedded_strings" >/dev/null \
    || LC_ALL=C grep -aE "$personal_home_pattern" "$executable" "$bridge" >/dev/null; then
    fail "embedded binaries contain a personal absolute path"
fi
if LC_ALL=C grep -E "($provider_token_pattern)" \
    "$embedded_strings" >/dev/null \
    || LC_ALL=C grep -aE "($provider_token_pattern)" "$executable" "$bridge" >/dev/null; then
    fail "embedded binaries contain a credential-shaped value"
fi

plutil -lint "$plist" >/dev/null || fail "Info.plist is invalid"

plist_value() {
    /usr/libexec/PlistBuddy -c "Print $1" "$plist" 2>/dev/null
}

assert_plist_value() {
    local path=$1
    local expected=$2
    local actual
    actual=$(plist_value "$path") || fail "missing Info.plist value $path"
    [[ "$actual" == "$expected" ]] || \
        fail "Info.plist $path is '$actual'; expected '$expected'"
}

assert_plist_value :CFBundleExecutable Lattice
assert_plist_value :UTExportedTypeDeclarations:0:UTTypeIdentifier com.lattice.project
assert_plist_value :UTExportedTypeDeclarations:0:UTTypeDescription "Lattice project"
assert_plist_value :UTExportedTypeDeclarations:0:UTTypeConformsTo:0 com.apple.package
assert_plist_value \
    :UTExportedTypeDeclarations:0:UTTypeTagSpecification:public.filename-extension:0 \
    latticeproject

assert_plist_value :CFBundleDocumentTypes:0:CFBundleTypeName "Lattice project"
assert_plist_value :CFBundleDocumentTypes:0:CFBundleTypeRole Editor
assert_plist_value :CFBundleDocumentTypes:0:LSHandlerRank Owner
assert_plist_value :CFBundleDocumentTypes:0:LSItemContentTypes:0 com.lattice.project
assert_plist_value :CFBundleDocumentTypes:0:CFBundleTypeExtensions:0 latticeproject
assert_plist_value :CFBundleDocumentTypes:0:LSTypeIsPackage true

assert_plist_value :CFBundleDocumentTypes:1:CFBundleTypeName "STL model"
assert_plist_value :CFBundleDocumentTypes:1:CFBundleTypeRole Viewer
assert_plist_value :CFBundleDocumentTypes:1:LSHandlerRank Alternate
assert_plist_value :CFBundleDocumentTypes:1:CFBundleTypeExtensions:0 stl

embedded_id=$(otool -D "$bridge" | sed -n '2p')
[[ "$embedded_id" == "$bridge_install_name" ]] || \
    fail "embedded bridge ID is '$embedded_id'; expected '$bridge_install_name'"

bridge_symbols=$(nm -gj "$bridge")
required_bridge_symbols=(
    _lattice_bridge_abi_version
    _lattice_bridge_capabilities_json
    _lattice_runtime_create_with_protocol
    _lattice_runtime_send_json
    _lattice_runtime_drain_events_json
    _lattice_runtime_stage_transfer_for_workspace
    _lattice_runtime_discard_transfer
    _lattice_viewport_create
    _lattice_viewport_native_view
    _lattice_stl_prepare
    _lattice_viewport_insert_prepared_mesh
    _lattice_viewport_get_camera_state
    _lattice_viewport_destroy
)
for symbol in $required_bridge_symbols; do
    print -r -- "$bridge_symbols" | grep -Fx "$symbol" >/dev/null || \
        fail "embedded bridge does not export $symbol"
done

linked_bridges=()
while IFS= read -r linked_bridge; do
    [[ -n "$linked_bridge" ]] && linked_bridges+=("$linked_bridge")
done < <(otool -L "$executable" | awk 'NR > 1 { print $1 }' | grep 'liblattice_swift_bridge\.dylib$' || true)
(( ${#linked_bridges[@]} == 1 )) || \
    fail "main executable must have exactly one bridge load command"
[[ "$linked_bridges[1]" == "$bridge_install_name" ]] || \
    fail "main executable loads '$linked_bridges[1]'; expected '$bridge_install_name'"

rpaths=()
while IFS= read -r rpath; do
    [[ -n "$rpath" ]] && rpaths+=("$rpath")
done < <(otool -l "$executable" | awk '
    $1 == "cmd" && $2 == "LC_RPATH" { in_rpath = 1; next }
    in_rpath && $1 == "path" { print $2; in_rpath = 0 }
')
if (( ${rpaths[(I)$frameworks_rpath]} == 0 )); then
    fail "main executable lacks LC_RPATH $frameworks_rpath"
fi

for architecture in ${(z)$(lipo -archs "$executable")}; do
    lipo "$bridge" -verify_arch "$architecture" >/dev/null || \
        fail "embedded bridge lacks executable architecture $architecture"
done

assert_unsigned_macho() {
    local binary=$1
    if otool -l "$binary" | grep -q 'LC_CODE_SIGNATURE'; then
        fail "unsigned package contains a Mach-O code signature: $binary"
    fi
}

if find "$contents_dir" -type d -name _CodeSignature -print -quit | grep -q .; then
    fail "unsigned package contains a bundle code-signature directory"
fi
assert_unsigned_macho "$executable"
assert_unsigned_macho "$bridge"

printf 'Validated unsigned package %s\n' "$bundle_dir"

#!/bin/zsh
set -euo pipefail

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
MACOS_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)

fail() {
    echo "native privacy scan failed: $*" >&2
    exit 1
}

source_roots=(
    "$MACOS_DIR/Cargo.toml"
    "$MACOS_DIR/crates"
    "$MACOS_DIR/scripts"
    "$MACOS_DIR/swift"
)
personal_home_pattern='/'"Users/"'[[:alnum:]_.-]+(/|$)'
linux_home_pattern='/'"home/"'[[:alnum:]_.-]+(/|$)'
provider_token_pattern='s''k-[A-Za-z0-9_-]{20,}|AI''za[A-Za-z0-9_-]{20,}|xo''x[baprs]-[A-Za-z0-9-]{20,}'

scan_source_pattern() {
    local diagnostic=$1
    local pattern=$2
    local matches
    matches=$(rg -n --hidden \
        --glob '!target/**' \
        --glob '!dist/**' \
        --glob '!*.png' \
        --glob '!*.jpg' \
        --glob '!*.jpeg' \
        --glob '!*.gif' \
        --glob '!*.pdf' \
        --glob '!*.stl' \
        --glob '!*.step' \
        --glob '!*.bin' \
        -e "$pattern" "${source_roots[@]}" || true)
    [[ -z "$matches" ]] || {
        print -r -- "$matches" >&2
        fail "$diagnostic"
    }
}

scan_source_pattern "source contains a personal absolute path" \
    "($personal_home_pattern|$linux_home_pattern)"
scan_source_pattern "source contains a credential-shaped value" \
    "($provider_token_pattern)"

web_import_pattern='import[[:space:]]+Web''Kit|WK''WebView|\\bWeb''GL\\b|\\bElectron\\b|\\bTauri\\b'
web_matches=$(rg -n -e "$web_import_pattern" "$MACOS_DIR/swift/Sources" || true)
[[ -z "$web_matches" ]] || {
    print -r -- "$web_matches" >&2
    fail "native Swift sources contain a web presentation dependency"
}

web_assets=$(find "$MACOS_DIR" \
    \( -path "$MACOS_DIR/target" -o -path "$MACOS_DIR/dist" \) -prune -o \
    -type f \( -name '*.html' -o -name '*.css' -o -name '*.js' -o \
    -name '*.jsx' -o -name '*.ts' -o -name '*.tsx' \) -print)
[[ -z "$web_assets" ]] || {
    print -r -- "$web_assets" >&2
    fail "native app tree contains web presentation assets"
}

if (( $# > 1 )); then
    echo "usage: $0 [Lattice.app]" >&2
    exit 64
fi
if (( $# == 1 )); then
    "$SCRIPT_DIR/validate-package.sh" "$1"
fi

printf 'Native privacy scan passed: no personal paths, credential-shaped values, or web presentation dependencies\n'

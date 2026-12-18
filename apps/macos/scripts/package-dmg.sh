#!/bin/zsh
# Build a local, unsigned Lattice.app and package it in an unsigned DMG.
set -euo pipefail

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
MACOS_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
APP=${BUNDLE_DIR:-"$MACOS_DIR/dist/Lattice.app"}
OUT_DIR=${DMG_DIR:-"$MACOS_DIR/dist"}
case "$APP" in
    /*) ;;
    *) APP="$MACOS_DIR/$APP" ;;
esac
case "$OUT_DIR" in
    /*) ;;
    *) OUT_DIR="$MACOS_DIR/$OUT_DIR" ;;
esac

mkdir -p "$OUT_DIR"
BUNDLE_DIR="$APP" "$SCRIPT_DIR/package-app.sh"
"$SCRIPT_DIR/validate-package.sh" "$APP"

version=$(/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" \
    "$APP/Contents/Info.plist" 2>/dev/null || echo "0.0.0")
dmg="$OUT_DIR/Lattice-$version-unsigned.dmg"
stage=$(mktemp -d "$OUT_DIR/.lattice-dmg.XXXXXX")

cleanup() {
    local exit_status=$?
    trap - EXIT HUP INT TERM
    rm -rf "$stage"
    exit "$exit_status"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

cp -R "$APP" "$stage/Lattice.app"
ln -s /Applications "$stage/Applications"
cat > "$stage/START HERE.txt" <<'INSTRUCTIONS'
LATTICE DESKTOP PREVIEW — READ BEFORE USING

This DMG does not include the Lattice generation server.

To generate geometry, the app must reach a separately running Lattice server.
The default address is:

    http://127.0.0.1:8000

If you have a Lattice source checkout with its dependencies installed, start the
local server from that checkout with:

    uv run --no-sync lattice api --port 8000

Then open Lattice. To use another deployed server, open Lattice Settings
(Command-comma) and enter its HTTPS address under Server.

When no server is reachable, Lattice keeps the local draft, disables Send, and
offers Import STL as the non-generation workflow. It does not generate a sample
or present a request as successful.

INSTALLATION

Drag Lattice.app to the Applications shortcut in this window.

This preview DMG and the app inside it are UNSIGNED and NOT notarized. macOS may
block the first launch of a quarantined copy. Only open a copy received from a
source you trust.
INSTRUCTIONS

rm -f "$dmg"
hdiutil create \
    -srcfolder "$stage" \
    -volname "Lattice $version" \
    -fs HFS+ \
    -format UDZO \
    -imagekey zlib-level=9 \
    -quiet \
    "$dmg"

# Confirm that the compressed image can be read back with a valid checksum.
hdiutil verify -quiet "$dmg"

print -r -- "UNSIGNED and NOT notarized DMG: $dmg"
print -r -- "Size (bytes): $(stat -f %z "$dmg")"

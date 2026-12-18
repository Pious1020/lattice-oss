#!/bin/zsh
set -euo pipefail

if (( $# < 3 || $# > 6 )); then
    echo "usage: $0 Lattice.app fixture output.png [width height [light|dark|accessibility]]" >&2
    exit 64
fi

bundle=$1
fixture=$2
output=$3
width=${4:-}
height=${5:-}
appearance=${6:-}
executable="$bundle/Contents/MacOS/Lattice"
[[ -x "$executable" ]] || { echo "packaged Lattice executable is missing" >&2; exit 1; }
case "$output" in
    /*) ;;
    *) output="$(pwd)/$output" ;;
esac
mkdir -p "$(dirname -- "$output")"

if [[ -n "$width" || -n "$height" ]]; then
    [[ -n "$width" && -n "$height" ]] || {
        echo "width and height must be supplied together" >&2
        exit 64
    }
    [[ "$width" == <-> && "$height" == <-> ]] || {
        echo "width and height must be positive integers" >&2
        exit 64
    }
    (( width >= 1 && width <= 4096 && height >= 1 && height <= 4096 )) || {
        echo "width and height must be from 1 through 4096" >&2
        exit 64
    }
fi

# Screenshot fixtures must always mount the fixture WindowGroup. Persisted
# SwiftUI scene restoration can otherwise reopen only a document window, which
# bypasses Goal9FixtureWorkspaceView and its in-process capture probe.
app_arguments=(-ApplePersistenceIgnoreState YES)
fixture_appearance=""
capture_accessibility=0
case "$appearance" in
    "") ;;
    light) fixture_appearance=light ;;
    dark) fixture_appearance=dark ;;
    accessibility)
        fixture_appearance=light
        capture_accessibility=1
        ;;
    *) echo "appearance must be light, dark, or accessibility" >&2; exit 64 ;;
esac

capture_error="$output.error"
capture_log=$(mktemp "${TMPDIR:-/tmp}/lattice-ui-capture.XXXXXX")
rm -f -- "$output" "$capture_error"

capture_environment=(
    "LATTICE_UI_FIXTURE=$fixture"
    "LATTICE_UI_APPEARANCE=$fixture_appearance"
    "LATTICE_UI_CAPTURE_OUTPUT=$output"
    "LATTICE_UI_CAPTURE_ACCESSIBILITY=$capture_accessibility"
)
if [[ -n "$width" ]]; then
    capture_environment+=(
        "LATTICE_UI_CAPTURE_WIDTH=$width"
        "LATTICE_UI_CAPTURE_HEIGHT=$height"
    )
fi

env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
    "${capture_environment[@]}" \
    "$executable" $app_arguments >"$capture_log" 2>&1 &
pid=$!

cleanup() {
    kill "$pid" >/dev/null 2>&1 || true
    for _ in {1..10}; do
        kill -0 "$pid" >/dev/null 2>&1 || break
        sleep 0.05
    done
    kill -KILL "$pid" >/dev/null 2>&1 || true
    wait "$pid" >/dev/null 2>&1 || true
    rm -f -- "$capture_log" "$capture_error"
}
trap cleanup EXIT HUP INT TERM

for _ in {1..150}; do
    [[ -s "$output" ]] && break
    if [[ -s "$capture_error" ]]; then
        echo "fixture capture failed: $(<"$capture_error")" >&2
        exit 1
    fi
    if ! kill -0 "$pid" >/dev/null 2>&1; then
        echo "fixture app exited before producing a screenshot" >&2
        [[ ! -s "$capture_log" ]] || tail -n 40 "$capture_log" >&2
        exit 1
    fi
    sleep 0.1
done
[[ -s "$output" ]] || {
    echo "fixture app did not produce a screenshot before the bounded deadline" >&2
    [[ ! -s "$capture_log" ]] || tail -n 40 "$capture_log" >&2
    exit 1
}

png_signature=$(od -An -tx1 -N8 "$output" | tr -d '[:space:]')
[[ "$png_signature" == 89504e470d0a1a0a ]] || {
    echo "fixture screenshot is not a PNG" >&2
    exit 1
}
image_metadata=$(sips -g format -g pixelWidth -g pixelHeight "$output" 2>/dev/null) || {
    echo "fixture screenshot metadata could not be read" >&2
    exit 1
}
image_format=$(sed -n 's/^[[:space:]]*format: //p' <<< "$image_metadata")
pixel_width=$(sed -n 's/^[[:space:]]*pixelWidth: //p' <<< "$image_metadata")
pixel_height=$(sed -n 's/^[[:space:]]*pixelHeight: //p' <<< "$image_metadata")
[[ "$image_format" == png && "$pixel_width" == <-> && "$pixel_height" == <-> ]] || {
    echo "fixture screenshot metadata is invalid" >&2
    exit 1
}
(( pixel_width > 1 && pixel_height > 1 )) || {
    echo "fixture screenshot dimensions are empty" >&2
    exit 1
}
printf 'Captured %s\n' "$output"

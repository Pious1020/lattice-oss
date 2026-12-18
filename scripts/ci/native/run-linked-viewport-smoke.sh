#!/bin/zsh
set -euo pipefail

if [[ "$(uname -s)" != Darwin ]]; then
  print -u2 'linked Swift viewport smoke requires Darwin'
  exit 2
fi

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../../.." && pwd)
macos_dir="$repo_root/apps/macos"
target_dir=${CARGO_TARGET_DIR:-"${RUNNER_TEMP:-${TMPDIR:-/tmp}}/lattice-cargo"}
scratch_root=${RUNNER_TEMP:-${TMPDIR:-/tmp}}
history_stl_environment=()
if (( ${+LATTICE_HISTORY_STL_PATH} )); then
  history_stl_path=$LATTICE_HISTORY_STL_PATH
  [[ -n "$history_stl_path" && "$history_stl_path" == /* ]] || {
    print -u2 'restored STL evidence input must be a nonempty absolute path'
    exit 1
  }
  [[ ! -L "$history_stl_path" && -f "$history_stl_path" && -r "$history_stl_path" ]] || {
    print -u2 'restored STL evidence input must be a readable regular file, not a symlink'
    exit 1
  }
  history_stl_size=$(stat -f '%z' "$history_stl_path" 2>/dev/null) || {
    print -u2 'restored STL evidence input size could not be read'
    exit 1
  }
  case "$history_stl_size" in
    ''|*[!0-9]*)
      print -u2 'restored STL evidence input size is invalid'
      exit 1
      ;;
  esac
  (( history_stl_size > 0 && history_stl_size <= 256 * 1024 * 1024 )) || {
    print -u2 'restored STL evidence input must be nonempty and no larger than 256 MB'
    exit 1
  }
  history_stl_environment=("LATTICE_HISTORY_STL_PATH=$history_stl_path")
fi
export CARGO_TARGET_DIR="$target_dir"
export MACOSX_DEPLOYMENT_TARGET=26.0
mkdir -p "$target_dir" "$scratch_root"
scratch_root=$(CDPATH= cd -- "$scratch_root" && pwd -P)

env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  cargo build \
  --manifest-path "$macos_dir/Cargo.toml" \
  --package lattice-swift-bridge \
  --lib \
  --release \
  --locked

bridge="$target_dir/release/liblattice_swift_bridge.dylib"
header="$macos_dir/crates/lattice-swift-bridge/include/lattice_swift_bridge.h"
smoke_source="$macos_dir/swift/Tests/ViewportBridgeSmoke.swift"
fixture_sources=(
  "$macos_dir/swift/Tests/Goal9StateFixtureSuite.swift"
  "$macos_dir/swift/Tests/HistoryStateFixtureSuite.swift"
)
app_entry="$macos_dir/swift/Sources/App/LatticeApp.swift"
for required in "$bridge" "$header" "$smoke_source" "${fixture_sources[@]}" "$app_entry"; do
  [[ -f "$required" ]] || {
    print -u2 "linked viewport input is missing: $required"
    exit 1
  }
done

swift_sources=("$macos_dir"/swift/Sources/**/*.swift(N.))
linked_sources=()
for source in "${swift_sources[@]}"; do
  [[ "$source" == "$app_entry" ]] || linked_sources+=("$source")
done
(( ${#linked_sources[@]} > 0 )) || {
  print -u2 'no Swift viewport sources were found'
  exit 1
}
linked_sources+=("${fixture_sources[@]}")

case "$(uname -m)" in
  arm64) swift_target='arm64-apple-macosx26.0' ;;
  x86_64) swift_target='x86_64-apple-macosx26.0' ;;
  *) print -u2 "unsupported linked smoke architecture: $(uname -m)"; exit 1 ;;
esac
sdk_path=$(xcrun --sdk macosx --show-sdk-path)
smoke_root=$(mktemp -d "$scratch_root/lattice-linked-viewport.XXXXXX")
smoke_root=$(CDPATH= cd -- "$smoke_root" && pwd -P)
smoke_binary="$smoke_root/viewport-smoke"
cleanup() {
  local exit_status=$?
  trap - EXIT HUP INT TERM
  if [[ -e "$smoke_root" || -L "$smoke_root" ]]; then
    if ! python3 "$repo_root/scripts/ci/safe_remove.py" \
      --target "$smoke_root" \
      --allowed-root "$scratch_root" \
      >/dev/null; then
      print -u2 "could not safely remove linked viewport root $smoke_root"
      exit_status=1
    fi
  fi
  exit "$exit_status"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

install -m 0755 "$bridge" "$smoke_root/liblattice_swift_bridge.dylib"

env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  xcrun swiftc \
  -O \
  -whole-module-optimization \
  -warnings-as-errors \
  -strict-concurrency=complete \
  -warn-concurrency \
  -parse-as-library \
  -target "$swift_target" \
  -sdk "$sdk_path" \
  -import-objc-header "$header" \
  "${linked_sources[@]}" \
  "$smoke_source" \
  -L "$target_dir/release" \
  -llattice_swift_bridge \
  -framework SwiftUI \
  -framework AppKit \
  -framework MetalKit \
  -framework ScreenCaptureKit \
  -Xlinker -rpath \
  -Xlinker @executable_path \
  -o "$smoke_binary"

# The binary always runs the provider-free state fixtures first. It performs
# its own Metal capability check afterward so a hosted runner without a GPU can
# report only the viewport portion as unevaluated rather than skipping Swift
# reducer and restoration contracts.
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  "${history_stl_environment[@]}" \
  "$smoke_binary"

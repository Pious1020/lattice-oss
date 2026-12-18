#!/bin/zsh
set -euo pipefail

# This is the single macOS native gate.  Keep provider credentials out of every
# command and keep Cargo's generated hardlinks in the ephemeral runner volume.
if [[ "$(uname -s)" != Darwin ]]; then
  print -u2 'native macOS lane requires Darwin'
  exit 2
fi

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../../.." && pwd)
target_dir=${CARGO_TARGET_DIR:-"${RUNNER_TEMP:-${TMPDIR:-/tmp}}/lattice-cargo"}
scratch_root=${RUNNER_TEMP:-${TMPDIR:-/tmp}}
export CARGO_TARGET_DIR="$target_dir"
export MACOSX_DEPLOYMENT_TARGET=26.0
mkdir -p "$target_dir" "$scratch_root"
cd "$repo_root"

env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  cargo fmt --manifest-path apps/macos/Cargo.toml --all --check
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  cargo clippy --manifest-path apps/macos/Cargo.toml --locked --workspace --all-targets -- -D warnings
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  cargo test --manifest-path apps/macos/Cargo.toml --locked --workspace --all-targets

# Launch the actual repo-local API with isolated durable state, then exercise
# its real health/list-runs contract through the exported Rust bridge. The
# smoke owns and reaps the API process group and never submits model work.
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  scripts/ci/native/run-final-api-smoke.sh

# Exercise the protocol-v3 history surface against an isolated actual API and
# leave the regenerated restore STL as durable evidence for the linked native
# viewport smoke immediately below.
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  scripts/ci/native/run-history-vertical-smoke.sh
export LATTICE_HISTORY_STL_PATH="$scratch_root/lattice-native-history-evidence/restored.stl"
[[ ! -L "$LATTICE_HISTORY_STL_PATH" && -s "$LATTICE_HISTORY_STL_PATH" ]] || {
  print -u2 'native history vertical did not produce a safe restored STL'
  exit 1
}

# Compile the real Swift viewport adapter against the release Rust dylib and
# execute its deterministic Metal/selection/rollback smoke as a linked binary.
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  scripts/ci/native/run-linked-viewport-smoke.sh
unset LATTICE_HISTORY_STL_PATH

# The package script performs strict Swift `swiftc` warnings-as-errors and
# complete-concurrency typecheck, then delegates architecture/export (`lipo`),
# dylib embedding, rpath (`otool`), codesigning (`codesign`), UTI (`plutil`),
# and atomic rollback/replacement validation to validate-package.sh.
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  TMPDIR="$scratch_root" \
  apps/macos/scripts/test-package-fixture.sh

# Keep the deterministic fake-backend lifecycle, actual API, and native
# viewport smoke sources visibly wired in this single native gate.
for smoke in backend_owned_smoke final_api_smoke history_vertical_smoke viewport_smoke; do
  test -f "apps/macos/crates/lattice-swift-bridge/tests/$smoke.rs"
done

# Inspect tracked native source values without treating harmless provider-key
# identifier mentions or deliberate negative fixtures as leaked credentials.
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  python3 scripts/ci/repository_hygiene.py --path apps/macos

print 'PASS: native macOS Rust/Swift/package/localhost gates'

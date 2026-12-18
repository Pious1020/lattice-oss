#!/bin/zsh
set -euo pipefail

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
REPOSITORY_ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/../../.." && pwd -P)
scratch_root=${TMPDIR:?TMPDIR must name the test scratch directory}
mkdir -p "$scratch_root"
scratch_root=$(CDPATH= cd -- "$scratch_root" && pwd -P)
fixture_root=$(mktemp -d "$scratch_root/lattice-run-app-fixture.XXXXXX")
fixture_root=$(CDPATH= cd -- "$fixture_root" && pwd -P)

cleanup() {
    local exit_status=$?
    trap - EXIT HUP INT TERM
    if [[ -e "$fixture_root" || -L "$fixture_root" ]]; then
        if ! python3 "$REPOSITORY_ROOT/scripts/ci/safe_remove.py" \
            --target "$fixture_root" \
            --allowed-root "$scratch_root" \
            >/dev/null; then
            echo "could not safely remove run-app fixture root $fixture_root" >&2
            exit_status=1
        fi
    fi
    exit "$exit_status"
}
trap cleanup EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

fixture_repository="$fixture_root/repository"
fixture_scripts="$fixture_repository/apps/macos/scripts"
fixture_bin="$fixture_root/bin"
fixture_bundle="$fixture_root/Lattice.app"
mkdir -p "$fixture_scripts" "$fixture_bin"
cp "$SCRIPT_DIR/run-app.sh" "$fixture_scripts/run-app.sh"
chmod 0755 "$fixture_scripts/run-app.sh"

cat >"$fixture_scripts/package-app.sh" <<'PACKAGE'
#!/bin/zsh
set -euo pipefail
bundle=${FIXTURE_BUNDLE:?}
mkdir -p "$bundle/Contents/MacOS"
cat >"$bundle/Contents/MacOS/Lattice" <<'EXECUTABLE'
#!/bin/zsh
set -euo pipefail
bundle=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
[[ -f "$bundle/.adhoc-signed" ]] || {
    echo "kernel rejected unsigned development bundle" >&2
    exit 87
}
printf 'launched\n' >"${FIXTURE_LAUNCH_RECEIPT:?}"
EXECUTABLE
chmod 0755 "$bundle/Contents/MacOS/Lattice"
printf '%s\n' "$bundle"
PACKAGE
chmod 0755 "$fixture_scripts/package-app.sh"

# The copied launcher asks Git for the repository root. Keep the fixture hermetic instead
# of creating a repository merely to answer one path query.
cat >"$fixture_bin/git" <<'GIT'
#!/bin/zsh
set -euo pipefail
printf '%s\n' "${FIXTURE_REPOSITORY:?}"
GIT
chmod 0755 "$fixture_bin/git"

# A real ad-hoc signature changes the Mach-O. This fixture records the same boundary as a
# marker so the fake executable can model the kernel's admission rule without compiling.
cat >"$fixture_bin/codesign" <<'CODESIGN'
#!/bin/zsh
set -euo pipefail
bundle=${argv[-1]}
printf '%s\n' "$*" >"${FIXTURE_CODESIGN_RECEIPT:?}"
touch "$bundle/.adhoc-signed"
CODESIGN
chmod 0755 "$fixture_bin/codesign"

export FIXTURE_REPOSITORY="$fixture_repository"
export FIXTURE_BUNDLE="$fixture_bundle"
export FIXTURE_LAUNCH_RECEIPT="$fixture_root/launched.txt"
export FIXTURE_CODESIGN_RECEIPT="$fixture_root/codesign.txt"
export PATH="$fixture_bin:$PATH"

"$fixture_scripts/run-app.sh"

[[ -f "$FIXTURE_LAUNCH_RECEIPT" ]] || {
    echo "development launcher did not execute the packaged app" >&2
    exit 1
}
[[ -f "$FIXTURE_CODESIGN_RECEIPT" ]] || {
    echo "development launcher did not ad-hoc sign the app before execution" >&2
    exit 1
}
grep -F -- "--sign -" "$FIXTURE_CODESIGN_RECEIPT" >/dev/null || {
    echo "development launcher did not request an ad-hoc signature" >&2
    exit 1
}
grep -F -- "$fixture_bundle" "$FIXTURE_CODESIGN_RECEIPT" >/dev/null || {
    echo "development launcher signed something other than the packaged app" >&2
    exit 1
}

printf 'Run-app fixture passed: unsigned package was ad-hoc signed before execution\n'

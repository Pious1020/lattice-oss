#!/usr/bin/env bash
# Run the test suites against a WORKTREE's source, using the main tree's venv.
#
# WHY THIS EXISTS
# Agents are isolated in git worktrees so they cannot edit the shared tree during a
# gate. That isolation silently costs them the ability to test their own work, and the
# failure mode is far worse than "no tests ran".
#
# Every package is installed editable against an ABSOLUTE path into the main tree:
#
#   .venv/lib/python3.12/site-packages/_editable_impl_lattice_design_planner.pth
#     -> /Users/.../lattice-universal-engineering-production-closure/packages/design-planner
#
# A worktree has no `.venv`, so `scripts/run_tests.sh` fails there outright. That is the
# LUCKY outcome. The tempting "fix" is to symlink the main venv in -- and then every test
# passes against main-tree source while the worktree's edits sit unread. A green run
# proving nothing is the exact false green this repo's discipline exists to prevent.
#
# The fix is ordering, not a second venv. PYTHONPATH entries are placed on sys.path
# BEFORE the .pth entries that site-packages contributes, so pointing PYTHONPATH at the
# worktree's package directories shadows the editable installs.
#
# VERIFIED 2026-08-02, and verified in the only way that counts -- by breaking the
# worktree copy and watching the run notice:
#   33 passed                  baseline
#   appended `raise RuntimeError(...)` to the WORKTREE spatial_placement.py
#   1 error during collection  <- the worktree source is what executed
#   restored                   33 passed
#
# `scripts/run_tests.sh` does not scrub PYTHONPATH, so the scrubbed-environment
# guarantees it provides are unaffected by this.
#
# THIS DOES NOT MAKE A WORKTREE RUN A GATE. A gate verdict is a full-suite run in the
# main tree with the tree fingerprint held constant across it. This is for an agent to
# check its own work before handing a diff back.

set -euo pipefail

if [ "$#" -lt 2 ]; then
  echo "usage: $0 WORKTREE_ROOT TEST_PATH [TEST_PATH...] [-- PYTEST_ARGS...]" >&2
  echo "" >&2
  echo "TEST_PATHs are relative to WORKTREE_ROOT." >&2
  exit 2
fi

WORKTREE_ROOT=$(cd "$1" && pwd)
shift

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
VENV_PYTHON="$REPO_ROOT/.venv/bin/python"

if [ ! -x "$VENV_PYTHON" ]; then
  echo "no interpreter at $VENV_PYTHON" >&2
  exit 2
fi
if [ ! -d "$WORKTREE_ROOT/packages" ]; then
  echo "$WORKTREE_ROOT has no packages/ directory; is it a worktree of this repo?" >&2
  exit 2
fi
if [ "$WORKTREE_ROOT" = "$REPO_ROOT" ]; then
  # Shadowing the main tree with itself is a no-op that reads as if isolation happened.
  echo "WORKTREE_ROOT is the main tree; use scripts/run_tests.sh instead" >&2
  exit 2
fi

# Shadow every package the worktree carries. Derived from the worktree's own directory
# listing rather than a checked-in list, because a second copy of the package set is one
# more thing that has to agree and will eventually not.
SHADOW=""
for package in "$WORKTREE_ROOT"/packages/*/; do
  SHADOW="${SHADOW}${package%/}:"
done
if [ -z "$SHADOW" ]; then
  echo "$WORKTREE_ROOT/packages is empty" >&2
  exit 2
fi

# Resolve test paths against the worktree so a caller cannot accidentally name main-tree
# files and have them run under a worktree-shadowed path.
TARGETS=()
PYTEST_ARGS=()
seen_separator=0
for argument in "$@"; do
  if [ "$argument" = "--" ]; then
    seen_separator=1
    continue
  fi
  if [ "$seen_separator" -eq 1 ]; then
    PYTEST_ARGS+=("$argument")
  elif [ "${argument#-}" != "$argument" ]; then
    PYTEST_ARGS+=("$argument")
  else
    TARGETS+=("$WORKTREE_ROOT/$argument")
  fi
done

if [ "${#TARGETS[@]}" -eq 0 ]; then
  echo "no test paths given" >&2
  exit 2
fi

for target in "${TARGETS[@]}"; do
  if [ ! -e "$target" ]; then
    echo "no such path in the worktree: $target" >&2
    exit 2
  fi
done

echo "worktree: $WORKTREE_ROOT"
echo "venv:     $VENV_PYTHON"
echo "shadowed: $(printf '%s' "$SHADOW" | tr ':' '\n' | grep -c .) packages"

# Delegate to the real runner so the scrubbed environment stays in one place. It reads
# PYTHONPATH from this process, and does not scrub it.
#
# Run from the MAIN tree, not the worktree: `run_tests.sh` invokes `.venv/bin/python`
# relative to its working directory, and a worktree has no `.venv`. The test paths are
# already absolute, and PYTHONPATH decides which SOURCE is imported -- so the working
# directory chooses the interpreter while the shadow chooses the code, which is exactly
# the split this script needs.
export PYTHONPATH="${SHADOW}${PYTHONPATH:-}"
cd "$REPO_ROOT"
exec "$REPO_ROOT/scripts/run_tests.sh" "${TARGETS[@]}" "${PYTEST_ARGS[@]}"

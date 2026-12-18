#!/usr/bin/env bash
# Run the test suites with a SCRUBBED environment.
#
# WHY THIS EXISTS
# Three separate times in one night a "test failure" turned out to be a variable from a
# sourced `.env.local` leaking into the run:
#
#   LATTICE_MAX_RUN_COST_USD   -> LedgerStateError: configured budget cap differs from
#                                 the durable ledger
#   ZAI_API_KEY                -> MissingZAIKeyError, masking the real assertion under it
#   GEMINI_API_KEY             -> provider-selection tests picking a live provider
#
# Each cost a diagnosis cycle before the cause was found, and each time the fix was to
# remember to scrub by hand. Remembering is not a mechanism. The tests are meant to run
# against defaults, so the defaults are what they get.
#
# Live runs still source `.env.local` deliberately -- they need real providers. This is
# for test suites only, and the two must not share a shell.

set -euo pipefail

# Every variable that has been observed to change test behaviour. Adding one here is
# cheaper than the diagnosis cycle it prevents.
SCRUBBED=(
  CEREBRAS_API_KEY
  GEMINI_API_KEY
  LATTICE_AUTHORING_MAX_TOKENS
  LATTICE_AUTHORING_MODEL
  LATTICE_AUTHORING_PROVIDER
  LATTICE_AUTHORING_THINKING
  LATTICE_MAX_RUN_COST_USD
  LATTICE_STRONG_MODEL
  LATTICE_TEXT_PROVIDER
  ZAI_API_KEY
)

args=()
for name in "${SCRUBBED[@]}"; do
  args+=(-u "$name")
done

if [ "$#" -eq 0 ]; then
  echo "usage: scripts/run_tests.sh <pytest args...>" >&2
  echo "example: scripts/run_tests.sh packages/design-planner/tests -q" >&2
  exit 2
fi

# `-o addopts=""` because the repo sets `-q` in addopts, and a second -q suppresses the
# summary line that carries the pass/fail COUNT. Reading an exit code instead of the
# count has already produced one false "green" tonight.
#
# Parallel xdist is the default for the full suite. Callers that provide their own
# `-n`/`--numprocesses` keep control, and `LATTICE_TEST_SERIAL=1` disables xdist for
# debugging or reproduction of an order-sensitive failure.
xdist_args=()
if [ "${LATTICE_TEST_SERIAL:-0}" != "1" ]; then
  has_numprocesses=0
  for arg in "$@"; do
    case "$arg" in
      -n|--numprocesses|-n[0-9]*|-n=*|--numprocesses=*)
        has_numprocesses=1
        break
        ;;
    esac
  done
  if [ "$has_numprocesses" -eq 0 ]; then
    xdist_args=(-n 4 --dist loadfile)
  fi
fi

# ZERO COLLECTED IS NOT A PASS, AND IT LOOKS LIKE ONE IN A TAIL.
#
# pytest exits 5 and prints "no tests ran" when a selector matches nothing. That line
# is one of several and is easy to skim past. Measured over one session, this class of
# mistake produced four separate readings of a count that measured nothing:
#   - `-k NAME` without the `--` separator, so the runner took NAME as a path
#   - a path that did not exist, collapsing the whole selection
#   - a `-k` filter read as if it were a whole-lane result
#   - a `sed` that reduced every line of two failure lists to the same constant
# The first two exit 5 and are caught here. The other two ran tests and are not --
# no runner flag can catch a caller misreading a result it did produce.
#
# `exec` is dropped so the status can be inspected. The exit code is re-raised
# unchanged, so callers and CI see exactly what pytest returned.
set +e
env "${args[@]}" .venv/bin/python -m pytest -o addopts="" -p no:randomly "${xdist_args[@]+"${xdist_args[@]}"}" "$@"
pytest_status=$?
set -e
if [ "$pytest_status" -eq 5 ]; then
  echo "" >&2
  echo "!!!! NO TESTS RAN -- this count measures NOTHING !!!!" >&2
  echo "!!!! pytest exit 5: every selector matched zero tests." >&2
  echo "!!!! Check the paths exist and that the selector spells a real test." >&2
  echo "!!!! NOTE: this script passes arguments straight to pytest, so write" >&2
  echo "!!!!   -k NAME  directly. A '--' here makes pytest read -k as a FILENAME." >&2
  echo "!!!! The '--' separator belongs to run_tests_worktree.sh, which parses" >&2
  echo "!!!!   its own arguments. Measured: the two runners differ, and copying" >&2
  echo "!!!!   the worktree form to this one collects zero tests." >&2
fi
exit "$pytest_status"

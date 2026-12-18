#!/usr/bin/env bash
# Fingerprint the surface a test run can actually IMPORT.
#
# WHY THIS EXISTS
# A gate's count is trusted only if the tested state did not move under it, and the
# check for that was `git diff | shasum` over every tracked file. That is stricter than
# the guarantee needs and, measured over one session, unworkable: three separate gates
# were invalidated by edits to markdown that no test imports. A rule broken three times
# is not a discipline, it is a mis-specification.
#
# What the guarantee actually needs is that nothing the run IMPORTS changed. So this
# hashes exactly that surface: Python, plus the hash-bound prompt assets and their
# manifest, which the authoring path reads at runtime and pins by digest.
#
# Docs are deliberately excluded. If a doc edit could change a test outcome, the doc is
# not a doc and belongs above this line.
set -euo pipefail
cd "$(dirname "$0")/.."
git diff -- '*.py' '*.txt' '*.json' | shasum | cut -d' ' -f1

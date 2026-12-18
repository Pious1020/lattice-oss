# Repository hygiene

Run `uv run python scripts/ci/repository_hygiene.py` from the repository root.  The
check is read-only and scans tracked files for POSIX and Windows personal
absolute paths,
provider secret assignments/values, generated Cargo targets, caches, run
artifacts, locks, and model-governance ledgers.  Variable-name mentions alone
are not findings.

Known historical personal-path references are not silently ignored.  An owner
may provide a reviewed newline-delimited, SHA-256-bound path baseline with
`--personal-path-baseline /path/to/baseline`; without that explicit baseline,
the command fails and reports the exact tracked files requiring a decision.
Each non-comment entry uses `<file sha256>  <repository-relative path>`, so any
change to an approved file makes the baseline stale and restores the failure.
This preserves truthful CI status while history and unrelated owner files are
being cleaned in a later, separately scoped change.

Native and other lanes can repeat `--path` to restrict the scan to tracked
files below one or more release-surface paths, for example
`--path apps/macos --path packages/cad-runner`.

By default the scanner follows the source-distribution/release surface and
excludes only explicit local/generated prefixes (`.codex`, `artifacts`,
`runs`, `tmp`, and `dist`). The tracked `lattice_ops` architecture archive and
GitHub workflow sources remain in the default scan even though source archives
omit them.
Use `--all-tracked` for a broader historical audit.  Product and package docs
are intentionally still scanned.  `.gitignore` prevents new local copies from
being tracked; the rules are intentionally non-destructive.

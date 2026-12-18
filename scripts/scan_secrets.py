#!/usr/bin/env python3
"""Scan the working tree for credential material before a commit.

Exits 1 and prints every hit if anything matches; exits 0 only when the scan ran
to completion and found nothing.

Why this is a script rather than a shell one-liner:

1. `git diff` alone sees only UNSTAGED changes to TRACKED files. A key in a
   staged hunk, or in a brand-new untracked file, passed the old check. Both are
   exactly how a key gets committed. This scans unstaged, staged, and untracked.

2. Piping untracked files through `cat` is not safe here: the shell hook in this
   environment intercepts `cat` and writes its output to stderr, so the untracked
   half of the pipeline silently read nothing and the check reported clean. A
   check that cannot fail is the recurring defect in this repository, so the
   scan is done in-process where its result cannot be lost to a wrapper.

3. The patterns are ASSEMBLED FROM FRAGMENTS rather than written as literals.
   Written literally, this file -- and the loop configuration that invokes it --
   would match its own pattern list, so the gate would fail permanently on its
   own source and get disabled. Assembling means no file that merely quotes the
   check trips it, while a real key still does.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

# Split so the literal never appears in this file. See point 3 above.
_PATTERNS: tuple[tuple[str, str], ...] = (
    ("google-api-key", "AI" + "za[0-9A-Za-z_-]{10,}"),
    ("openai-style-key", "sk-" + "[A-Za-z0-9]{20,}"),
    ("cerebras-key", "cs" + "k-[A-Za-z0-9]{10,}"),
    ("groq-key", "gs" + "k_[A-Za-z0-9]{10,}"),
)

_COMPILED = tuple((name, re.compile(pattern)) for name, pattern in _PATTERNS)

# Reading a 400 MB STEP file into a regex buys nothing: keys do not live there.
_MAX_BYTES = 2_000_000


def _run(args: list[str]) -> str:
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise SystemExit(f"secret scan could not run {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout


def _hits(label: str, text: str) -> list[str]:
    found: list[str] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        for name, pattern in _COMPILED:
            if pattern.search(line):
                found.append(f"{label}:{line_no}: {name}")
    return found


def main() -> int:
    hits: list[str] = []

    hits += _hits("<unstaged diff>", _run(["git", "diff"]))
    hits += _hits("<staged diff>", _run(["git", "diff", "--cached"]))

    listed = _run(["git", "ls-files", "--others", "--exclude-standard", "-z"])
    untracked = [Path(name) for name in listed.split("\0") if name]
    oversized: list[Path] = []
    scanned = 0
    for path in untracked:
        try:
            if not path.is_file():
                continue
            if path.stat().st_size > _MAX_BYTES:
                # NOT skipped silently. A key inside a >2 MB untracked file would
                # otherwise pass unreported, which is the same "could not look
                # recorded as looked and found nothing" failure as an unreadable
                # file. Reported and blocking, so the size limit can never become
                # a quiet hole in the scan.
                oversized.append(path)
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            # An unreadable file is reported, never skipped silently: "could not
            # look" must not be recorded as "looked and found nothing".
            print(f"secret scan could not read {path}", file=sys.stderr)
            return 1
        scanned += 1
        hits += _hits(str(path), text)

    if hits:
        print(f"CREDENTIAL MATERIAL FOUND ({len(hits)} hit(s)):")
        for hit in hits:
            print(f"  {hit}")
        return 1

    if oversized:
        print(
            f"secret scan INCOMPLETE: {len(oversized)} untracked file(s) exceed "
            f"{_MAX_BYTES} bytes and were not read:"
        )
        for path in oversized:
            print(f"  {path} ({path.stat().st_size} bytes)")
        print("Ignore them via .gitignore, or raise _MAX_BYTES. Not a pass.")
        return 1

    print(f"secret scan clean: 2 diffs + {scanned} untracked files read")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

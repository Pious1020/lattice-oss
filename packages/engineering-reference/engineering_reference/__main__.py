"""Build the checked-in engineering reference corpus."""

from __future__ import annotations

import json

from .build import build_corpus


def main() -> None:
    report = build_corpus()
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()

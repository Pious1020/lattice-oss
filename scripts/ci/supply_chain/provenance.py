#!/usr/bin/env python3
"""Write an honest in-toto-style provenance statement (no SLSA claim)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path


def sha(path: Path) -> str:
    if not path.exists():
        raise FileNotFoundError(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def version(command: str) -> str:
    """Return an observed tool version, failing closed when it is unavailable."""

    return subprocess.check_output([command, "--version"], text=True).strip()


def display_path(path: Path) -> str:
    """Use stable repository-relative or basename labels in the statement."""

    resolved = path.resolve(strict=False)
    try:
        return resolved.relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return resolved.name


def hashes(paths: list[Path]) -> dict[str, str]:
    result: dict[str, str] = {}
    for path in sorted(paths, key=lambda item: display_path(item)):
        label = display_path(path)
        if label in result:
            raise ValueError(f"duplicate provenance input label: {label}")
        result[label] = sha(path)
    return result


def parse_toolchain(items: list[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in items:
        name, separator, observed = item.partition("=")
        if not separator or not name or not observed or name in result:
            raise ValueError(f"invalid toolchain value: {item!r}")
        result[name] = observed
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--command", action="append", default=[])
    parser.add_argument("--lockfile", action="append", type=Path, default=[])
    parser.add_argument("--artifact", action="append", type=Path, default=[])
    parser.add_argument("--sbom", action="append", type=Path, default=[])
    parser.add_argument("--audit-report", action="append", type=Path, default=[])
    parser.add_argument("--toolchain", action="append", default=[])
    args = parser.parse_args()
    commit = (
        os.environ.get("GITHUB_SHA")
        or subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    )
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("provenance commit must be a full Git object ID")
    payload = {
        "format": "lattice-provenance-v1",
        "claim": "build provenance; SLSA level not claimed",
        "commit": commit,
        "runner": {
            key: os.environ.get(key, "unknown")
            for key in (
                "GITHUB_RUN_ID",
                "GITHUB_RUN_ATTEMPT",
                "GITHUB_JOB",
                "GITHUB_EVENT_NAME",
                "GITHUB_REF",
                "GITHUB_REPOSITORY",
                "GITHUB_SERVER_URL",
                "GITHUB_WORKFLOW",
                "ImageOS",
                "ImageVersion",
                "RUNNER_ARCH",
                "RUNNER_ENVIRONMENT",
                "RUNNER_NAME",
                "RUNNER_OS",
            )
        },
        "toolchain": {
            "python": version(sys.executable),
            "uv": version("uv"),
            "rustc": version("rustc"),
            "cargo": version("cargo"),
            **parse_toolchain(args.toolchain),
        },
        "commands": args.command,
        "lockfiles": hashes(args.lockfile),
        "artifacts": hashes(args.artifact),
        "sboms": hashes(args.sbom),
        "auditReports": hashes(args.audit_report),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Conservative, non-destructive checks for repository hygiene.

The command reports findings and never deletes files.  A known personal-path
finding may be deferred only with an explicit newline-delimited baseline file
(`--personal-path-baseline`); an absent baseline is a failure, never a green
substitute for cleanup.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PERSONAL_POSIX = re.compile(r"(?<![A-Za-z0-9_.-])/(?:Users|home)/([^/\s'\"`]+)(?:/[^\s'\"`]*)?")
PERSONAL_WINDOWS = re.compile(
    r"(?i)(?:[A-Z]:)?[\\/]+Users[\\/]+([^\\/\s'\"`]+)(?:[\\/]+[^\s'\"`]*)?"
)
CREDENTIAL_NAMES = (
    "ANTHROPIC_API_KEY",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "LATTICE_API_BEARER_TOKEN",
    "ONSHAPE_ACCESS_KEY",
    "ONSHAPE_SECRET_KEY",
    "OPENAI_API_KEY",
    "ZAI_API_KEY",
)
SECRET_ASSIGNMENT = re.compile(
    r"(?i)(?<![A-Za-z0-9_])['\"]?(?:" + "|".join(CREDENTIAL_NAMES) + r")['\"]?"
    r"[ \t]*\]?[ \t]*(?:=|:)[ \t]*['\"]?([^\s'\"`,}\]]+)"
)
SECRET_VALUE = re.compile(r"(?:sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,})")
EXPORT_IGNORED_PREFIXES = (
    ".codex/",
    "artifacts/",
    "runs/",
    "tmp/",
    "dist/",
)
CACHE_PARTS = {
    ".cache",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    "__pycache__",
    "node_modules",
    "target",
}
GENERATED_PARTS = {"artifacts", "dist", "runs"}
LEDGER = re.compile(r"(?:model[-_]?governance|governance[-_]?ledger)", re.I)
PLACEHOLDER_USERS = {
    "...",
    "example",
    "<user>",
    "<username>",
    "$USER",
    "%USERNAME%",
    "runner",
    "username",
}
PLACEHOLDER_USERS_LOWER = {item.lower() for item in PLACEHOLDER_USERS}
SYNTHETIC_VALUES = {
    "example",
    "fake",
    "fixture",
    "not-a-real-key",
    "placeholder",
    "replace-me",
    "sk-fixture-token-placeholder",
    "sk-test-key-placeholder",
    "test",
    "test-value",
}
DEPENDENCY_LOCKFILES = {
    "Cargo.lock",
    "Pipfile.lock",
    "bun.lock",
    "bun.lockb",
    "package-lock.json",
    "pip-audit-tool.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "python-build-tool.lock",
    "uv-tool.lock",
    "uv.lock",
    "yarn.lock",
}


def _is_synthetic(value: str) -> bool:
    normalized = value.strip("'\" ").lower()
    return (
        normalized in SYNTHETIC_VALUES
        or normalized.startswith(("$", "%"))
        or (len(normalized) > 3 and len(set(normalized)) == 1)
    )


def tracked() -> list[str]:
    out = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    return [item for item in out.decode().split("\0") if item]


def select_tracked(paths: list[str], requested: list[Path] | None) -> list[str]:
    if not requested:
        return paths
    prefixes: list[str] = []
    for requested_path in requested:
        if requested_path.is_absolute():
            try:
                requested_path = requested_path.resolve(strict=False).relative_to(ROOT.resolve())
            except ValueError as exc:
                raise ValueError(f"scan path is outside the repository: {requested_path}") from exc
        if ".." in requested_path.parts:
            raise ValueError(f"scan path escapes the repository: {requested_path}")
        prefix = requested_path.as_posix().strip("/")
        prefixes.append("" if prefix == "." else prefix)
    for prefix in prefixes:
        if not any(not prefix or rel == prefix or rel.startswith(prefix + "/") for rel in paths):
            raise ValueError(f"scan path did not match any tracked file: {prefix}")
    return [
        rel
        for rel in paths
        if any(not prefix or rel == prefix or rel.startswith(prefix + "/") for prefix in prefixes)
    ]


def findings(paths: list[str] | None = None, *, all_tracked: bool = False) -> dict[str, list[str]]:
    paths = paths if paths is not None else tracked()
    if not all_tracked:
        paths = [path for path in paths if not path.startswith(EXPORT_IGNORED_PREFIXES)]
    result = {
        name: [] for name in ("personal_paths", "credentials", "generated_or_cache", "ledgers")
    }
    for rel in paths:
        p = ROOT / rel
        if not p.is_file():
            continue
        rel_path = Path(rel)
        parts = set(rel_path.parts)
        if (
            rel_path.name in {".DS_Store", ".coverage"}
            or rel_path.suffix == ".pyc"
            or parts & CACHE_PARTS
            or parts & GENERATED_PARTS
        ):
            result["generated_or_cache"].append(rel)
        if LEDGER.search(rel) or (
            rel.endswith(".lock") and Path(rel).name not in DEPENDENCY_LOCKFILES
        ):
            result["ledgers"].append(rel)
        try:
            text = p.read_text(errors="ignore")
        except OSError:
            continue
        personal_matches = PERSONAL_POSIX.findall(text) + PERSONAL_WINDOWS.findall(text)
        if any(
            username.lower() not in PLACEHOLDER_USERS_LOWER
            and "fixture" not in username.lower()
            and not username.startswith("[")
            for username in personal_matches
        ):
            result["personal_paths"].append(rel)
        assignments = [m.group(1) for m in SECRET_ASSIGNMENT.finditer(text)]
        candidates = assignments + SECRET_VALUE.findall(text)
        suspicious = [
            value for value in candidates if len(value) >= 16 and not _is_synthetic(value)
        ]
        if suspicious:
            result["credentials"].append(rel)
    return result


def file_sha256(relative_path: str) -> str:
    return hashlib.sha256((ROOT / relative_path).read_bytes()).hexdigest()


def load_personal_path_baseline(path: Path) -> dict[str, str]:
    """Load approvals formatted as ``<sha256>  <repository-relative path>``."""

    result: dict[str, str] = {}
    for line_number, raw in enumerate(path.read_text().splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        digest, separator, relative_path = line.partition("  ")
        candidate = Path(relative_path)
        if (
            not separator
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or not relative_path
            or candidate.is_absolute()
            or ".." in candidate.parts
            or relative_path in result
        ):
            raise ValueError(f"invalid personal-path baseline entry at line {line_number}")
        result[relative_path] = digest
    return result


def matching_personal_path_baseline(
    personal_paths: list[str], baseline: dict[str, str]
) -> set[str]:
    return {
        relative_path
        for relative_path in personal_paths
        if baseline.get(relative_path) == file_sha256(relative_path)
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--personal-path-baseline", type=Path)
    parser.add_argument(
        "--all-tracked",
        action="store_true",
        help="also audit export-ignored operational/history paths",
    )
    parser.add_argument(
        "--path",
        action="append",
        type=Path,
        help="restrict scanning to tracked files below this path (repeatable)",
    )
    args = parser.parse_args()
    selected = None
    if args.path:
        try:
            selected = select_tracked(tracked(), args.path)
        except ValueError as exc:
            parser.error(str(exc))
        if not selected:
            parser.error("--path did not match any tracked file")
    result = findings(selected, all_tracked=args.all_tracked)
    baseline: dict[str, str] = {}
    if args.personal_path_baseline:
        try:
            baseline = load_personal_path_baseline(args.personal_path_baseline)
        except ValueError as exc:
            parser.error(str(exc))
    deferred = matching_personal_path_baseline(result["personal_paths"], baseline)
    result["personal_paths"] = [p for p in result["personal_paths"] if p not in deferred]
    for category, paths in result.items():
        for path in paths:
            print(f"FAIL {category}: {path}")
    if deferred:
        print(f"DEFERRED personal_paths (explicit baseline): {', '.join(sorted(deferred))}")
    if (
        not result["personal_paths"]
        and not result["credentials"]
        and not result["generated_or_cache"]
        and not result["ledgers"]
    ):
        print("PASS repository hygiene")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

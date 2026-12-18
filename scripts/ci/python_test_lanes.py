#!/usr/bin/env python3
"""Partition tracked Python tests into nonoverlapping semantic CI lanes."""

from __future__ import annotations

import argparse
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
LANES = (
    "fast",
    "api-security-api-a",
    "api-security-api-b",
    "api-security-orchestration-a",
    "api-security-orchestration-b",
    "api-security-orchestration-c",
    "deterministic-release",
    "cad-integration",
    "containment",
)

API_SECURITY_PACKAGES = {
    "agent-orchestrator",
    "assembly-composer",
    "design-planner",
    "generation-loop",
    "model-router",
    "research-tools",
    "tool-runtime",
}
# The measured recovery/process integration tests before this boundary account
# for most API time; keep the remaining API tests in a separate pytest process.
API_B_START = PurePosixPath("apps/api/tests/test_remote_design_history_api.py")
# Keep the measured CAD/metrology-heavy groups out of the orchestration core.
# New orchestrator modules sort deterministically into one of these boundaries.
ORCHESTRATION_B_START = PurePosixPath(
    "packages/agent-orchestrator/tests/test_generated_cad_reference_impeller.py"
)
ORCHESTRATION_C_START = PurePosixPath(
    "packages/agent-orchestrator/tests/test_split_verifier_ledger.py"
)
RELEASE_PACKAGES = {"evals", "onshape", "package-builder"}
CAD_PACKAGES = {
    "advanced-cad",
    "cad-feature-tools",
    "cad-generation",
    "cad-ir",
    "cad-runner",
    "engineering-workspaces",
    "geometry-evidence",
    "recipe-library",
    "validator",
    "virtual-cad",
}
CONTAINMENT_FILES = {
    PurePosixPath("packages/cad-runner/cad_runner/staging/test_lifecycle.py"),
    PurePosixPath("packages/cad-runner/tests/test_compiler_entry.py"),
    PurePosixPath("packages/cad-runner/tests/test_compiler_hardening.py"),
    PurePosixPath("packages/cad-runner/tests/test_compiler_isolation.py"),
    PurePosixPath("packages/cad-runner/tests/test_compiler_protocol_fuzz.py"),
    PurePosixPath("packages/cad-runner/tests/test_containment.py"),
    PurePosixPath("packages/cad-runner/tests/test_source_policy.py"),
    PurePosixPath("packages/cad-runner/tests/test_subprocess_entry.py"),
}
DARWIN_CONTAINMENT_FILES = {
    PurePosixPath("packages/cad-runner/tests/test_containment.py"),
}


def tracked_test_files() -> tuple[PurePosixPath, ...]:
    """Return tracked pytest modules from the configured repository test roots."""

    output = subprocess.check_output(
        ["git", "ls-files", "-z", "tests", "packages", "apps"],
        cwd=ROOT,
    )
    paths = []
    for raw in output.split(b"\0"):
        if not raw:
            continue
        path = PurePosixPath(raw.decode())
        if path.suffix == ".py" and (
            path.name.startswith("test_") or path.name.endswith("_test.py")
        ):
            paths.append(path)
    return tuple(sorted(paths, key=str))


def classify(path: PurePosixPath) -> str:
    """Assign one logical lane to a tracked pytest module."""

    if path in CONTAINMENT_FILES:
        return "containment"
    if path.parts[:2] == ("apps", "api"):
        return (
            "api-security-api-b"
            if path >= API_B_START
            else "api-security-api-a"
        )
    if path.parts and path.parts[0] == "packages" and len(path.parts) > 1:
        package = path.parts[1]
        if package == "agent-orchestrator":
            if path >= ORCHESTRATION_C_START:
                return "api-security-orchestration-c"
            if path >= ORCHESTRATION_B_START:
                return "api-security-orchestration-b"
            return "api-security-orchestration-a"
        if package in API_SECURITY_PACKAGES:
            return "api-security-orchestration-a"
        if package in RELEASE_PACKAGES:
            return "deterministic-release"
        if package in CAD_PACKAGES:
            return "cad-integration"
    if (
        path.parts
        and path.parts[0] == "tests"
        and path.parts[:2]
        != (
            "tests",
            "ci_contracts",
        )
    ):
        return "cad-integration"
    return "fast"


def lane_files(
    lane: str,
    *,
    platform: str | None = None,
    files: Iterable[PurePosixPath] | None = None,
) -> tuple[PurePosixPath, ...]:
    if lane not in LANES:
        raise ValueError(f"unknown lane: {lane}")
    selected = tuple(path for path in (files or tracked_test_files()) if classify(path) == lane)
    if lane == "containment" and platform == "darwin":
        selected = tuple(
            path
            for path in selected
            if path in DARWIN_CONTAINMENT_FILES or "darwin" in path.name.lower()
        )
    return selected


def validate_partition(files: Iterable[PurePosixPath] | None = None) -> None:
    discovered = tuple(files or tracked_test_files())
    assigned = {lane: lane_files(lane, files=discovered) for lane in LANES}
    flattened = [path for lane in LANES for path in assigned[lane]]
    if len(flattened) != len(set(flattened)):
        raise RuntimeError("a tracked pytest module is assigned to more than one logical lane")
    missing = sorted(set(discovered) - set(flattened), key=str)
    if missing:
        raise RuntimeError("unassigned tracked pytest modules: " + ", ".join(map(str, missing)))
    empty = [lane for lane, paths in assigned.items() if not paths]
    if empty:
        raise RuntimeError("empty CI lanes: " + ", ".join(empty))
    for lane, paths in assigned.items():
        if not lane.startswith("api-security-"):
            continue
        basenames: dict[str, list[PurePosixPath]] = {}
        for path in paths:
            basenames.setdefault(path.name, []).append(path)
        collisions = {
            name: duplicates
            for name, duplicates in basenames.items()
            if len(duplicates) > 1
        }
        if collisions:
            details = ", ".join(
                f"{name}: {', '.join(map(str, duplicates))}"
                for name, duplicates in sorted(collisions.items())
            )
            raise RuntimeError(f"duplicate pytest basenames in {lane}: {details}")


def run_lane(lane: str, platform: str | None) -> None:
    paths = lane_files(lane, platform=platform)
    if not paths:
        raise RuntimeError(f"no tests selected for {lane} ({platform or 'all'})")
    if lane == "containment" and platform == "linux":
        darwin_files = set(DARWIN_CONTAINMENT_FILES)
        common_paths = tuple(path for path in paths if path not in darwin_files)
        if common_paths:
            subprocess.run(
                [sys.executable, "-m", "pytest", "-q", *(str(path) for path in common_paths)],
                cwd=ROOT,
                check=True,
            )
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                *(str(path) for path in paths if path in darwin_files),
                "-k",
                "not darwin",
            ],
            cwd=ROOT,
            check=True,
        )
        return
    command = [sys.executable, "-m", "pytest", "-q", *(str(path) for path in paths)]
    if lane == "containment" and platform == "darwin":
        command.extend(("-k", "darwin"))
    subprocess.run(command, cwd=ROOT, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("list", "run", "validate"))
    parser.add_argument("lane", choices=LANES, nargs="?")
    parser.add_argument("--platform", choices=("linux", "darwin"))
    args = parser.parse_args()
    if args.command == "validate":
        if args.lane or args.platform:
            parser.error("validate does not accept a lane or platform")
        validate_partition()
        return
    if not args.lane:
        parser.error(f"{args.command} requires a lane")
    if args.platform and args.lane != "containment":
        parser.error("--platform is only valid for the containment lane")
    if args.command == "list":
        for path in lane_files(args.lane, platform=args.platform):
            print(path)
        return
    run_lane(args.lane, args.platform)


if __name__ == "__main__":
    main()

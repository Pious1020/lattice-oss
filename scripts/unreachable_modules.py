"""Report modules no shipped entrypoint can reach.

WHY THIS EXISTS

This repository's demonstrated failure mode is beautiful, tested, unused machinery. Measured
2026-08-04: `capability_acquisition.py` and `assembly_graph/stack_up.py` each have exactly
one importer and zero live-path callers -- the importer is a package `__init__` re-export in
one case and a standalone script nothing invokes in the other. Seven analytic capabilities
(`sketch.spline`, `solid.loft`, `solid.sweep`, `solid.thread`, `solid.revolve`,
`solid.pattern`, `section_analysis`) have real execution bodies and are unreachable from the
generated-CAD path.

Counting importers does not find any of that: a module re-exported by its own package
`__init__` has an importer and no caller. So this walks the TRANSITIVE import closure from
the entrypoints that actually ship, and reports what falls outside it.

Two root sets are reported, because neither alone is honest.

`declared` is `[project.scripts]` across the workspace plus the app `main.py` files. A
script nothing invokes is exactly the machinery this is looking for, so `scripts/` is not a
root here.

`with-scripts` adds `scripts/`. That matters because `scripts/bench_assemblies.py` IS the
fleet's live entrypoint -- `design_planner.dimensional_allocation` is reachable only through
it, and 483 measured solids in the retained fleet carry allocations it validated. Reporting
only `declared` would call a provably live module dead.

The GAP between the two is the interesting category: reachable only by running a script by
hand, never by a shipped entrypoint.

Relative imports are resolved against the importing module's package. An earlier probe that
skipped `node.level` reported 573 unreachable modules of 741; resolving levels correctly
brought that to 322. The number is meaningless without that resolution.

Usage:
    .venv/bin/python scripts/unreachable_modules.py            # print the count and the list
    .venv/bin/python scripts/unreachable_modules.py --count    # print only the count
"""

from __future__ import annotations

import argparse
import ast
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
PACKAGES = REPO / "packages"
APPS = REPO / "apps"


# A RECIPE IS DATA, NOT A MODULE. `select_few_shot_recipes` finds these with rglob and
# reads their text; importing one would execute it, which is the opposite of what a corpus
# of worked examples is for. They can never acquire a caller, so counting them measures
# nothing this script exists to measure -- and 185 of them (178 normalized, 7 authored
# exemplars) sat in the count, a third of the total, until 2026-08-06.
_DATA_DIRECTORIES = ("/recipe_library/corpus/",)


def _is_source(path: pathlib.Path) -> bool:
    text = str(path)
    return (
        path.suffix == ".py"
        and "/tests/" not in text
        and not path.name.startswith("test_")
        and "__pycache__" not in text
        and not any(marker in text for marker in _DATA_DIRECTORIES)
    )


def _module_name(path: pathlib.Path, root: pathlib.Path) -> str:
    parts = path.relative_to(root).parts
    dotted = ".".join(parts).removesuffix(".py")
    return dotted.removesuffix(".__init__")


SCRIPTS = REPO / "scripts"


def _package_root(path: pathlib.Path) -> pathlib.Path:
    """The directory a module's dotted name is relative to."""
    if PACKAGES in path.parents:
        return PACKAGES / path.relative_to(PACKAGES).parts[0]
    if SCRIPTS in path.parents:
        return SCRIPTS
    if path.parent == REPO:
        return REPO
    return APPS


def _imports(path: pathlib.Path) -> list[str]:
    """Every module this file imports, with relative imports resolved."""
    try:
        tree = ast.parse(path.read_text())
    except (OSError, SyntaxError):
        return []
    package = ".".join(_module_name(path, _package_root(path)).split(".")[:-1])
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                segments = package.split(".") if package else []
                if node.level > 1:
                    segments = segments[: len(segments) - (node.level - 1)]
                target = ".".join([s for s in segments if s] + ([node.module] if node.module else []))
            else:
                target = node.module or ""
            if target:
                found.append(target)
    return found


def _entrypoint_modules() -> set[str]:
    """`[project.scripts]` targets across the workspace, plus the API app."""
    roots: set[str] = set()
    for manifest in [REPO / "pyproject.toml", *PACKAGES.glob("*/pyproject.toml")]:
        try:
            text = manifest.read_text()
        except OSError:
            continue
        block = re.search(r"\[project\.scripts\](.*?)(\n\[|\Z)", text, re.S)
        if not block:
            continue
        for line in block.group(1).splitlines():
            match = re.search(r'=\s*"([^":]+)', line)
            if match:
                roots.add(match.group(1))
    # apps/api/api/main.py is dotted from the apps/ root, so the name carries the app twice.
    roots.update(
        ".".join(path.relative_to(APPS).parts).removesuffix(".py")
        for path in APPS.rglob("main.py")
        if _is_source(path)
    )
    return roots


def analyse(*, include_scripts: bool) -> tuple[dict[str, pathlib.Path], set[str], list[str]]:
    modules: dict[str, pathlib.Path] = {}
    for path in PACKAGES.rglob("*.py"):
        if _is_source(path):
            modules[_module_name(path, _package_root(path))] = path
    for path in APPS.rglob("*.py"):
        if _is_source(path):
            modules[_module_name(path, APPS)] = path
    for path in SCRIPTS.rglob("*.py"):
        if _is_source(path):
            modules[_module_name(path, SCRIPTS)] = path
    # Repo-root modules are live path too: `make_assembly.py` is what the fleet bench drives,
    # and it is the only importer of `design_planner.dimensional_allocation`. Omitting the
    # root reported that module dead while 483 measured solids carried allocations it
    # validated.
    for path in REPO.glob("*.py"):
        if _is_source(path):
            modules[_module_name(path, REPO)] = path

    edges: dict[str, list[str]] = {name: _imports(path) for name, path in modules.items()}

    # NO blanket package-to-submodule expansion. A package `__init__` that re-exports a
    # submodule already produces an explicit edge when its own imports are parsed, and
    # treating every sibling as reached is precisely what makes this gate vacuous: it was
    # marking `assembly_graph.stack_up` reachable, a module measured to have no live caller.

    reached: set[str] = set()
    roots = set(_entrypoint_modules())
    if include_scripts:
        roots.update(
            _module_name(path, SCRIPTS)
            for path in SCRIPTS.rglob("*.py")
            if _is_source(path)
        )
    roots.update(_module_name(path, REPO) for path in REPO.glob("*.py") if _is_source(path))
    queue = [root for root in roots if root in modules]
    while queue:
        current = queue.pop()
        if current in reached:
            continue
        reached.add(current)
        for target in edges.get(current, []):
            if target in modules and target not in reached:
                queue.append(target)

    unreachable = sorted(name for name in modules if name not in reached)
    return modules, reached, unreachable


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", action="store_true", help="print only the two counts")
    parser.add_argument(
        "--roots",
        choices=("declared", "with-scripts"),
        default="with-scripts",
        help="which root set to list modules for (default: with-scripts)",
    )
    arguments = parser.parse_args()

    modules, _, strict = analyse(include_scripts=False)
    _, reached, loose = analyse(include_scripts=True)

    if arguments.count:
        print(f"declared={len(strict)} with-scripts={len(loose)}")
        return 0

    print(f"modules                              {len(modules)}")
    print(f"unreachable from declared entrypoints{len(strict):>6}")
    print(f"unreachable even including scripts/  {len(loose):>6}")
    print(f"reachable ONLY by running a script   {len(strict) - len(loose):>6}")
    print()
    listed = strict if arguments.roots == "declared" else loose
    for name in listed:
        print(f"  {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

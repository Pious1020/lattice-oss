"""Static and runtime barriers against production-owned measurement code."""

from __future__ import annotations

import ast
import importlib.abc
import sys
from pathlib import Path


# Distribution names intentionally are not used here: these are import roots.
BANNED_IMPORT_ROOTS = frozenset(
    {
        "advanced_cad",
        "agent_orchestrator",
        "assembly_composer",
        "assembly_graph",
        "bom",
        "cad_feature_tools",
        "cad_generation",
        "cad_ir",
        "cad_runner",
        "cadquery",
        "common",
        "design_intent",
        "design_planner",
        "design_state",
        "dfma",
        "engineering_workspaces",
        "evals",
        "generation_loop",
        "geometry_evidence",
        "model_router",
        "onshape",
        "package_builder",
        "recipe_library",
        "research_tools",
        "tool_runtime",
        "validator",
        "virtual_cad",
    }
)


class ProductionImportDenied(ImportError):
    """Raised when scorer code attempts to load production implementation code."""


class _ProductionImportBlocker(importlib.abc.MetaPathFinder):
    _lattice_scorer_guard = True

    def find_spec(self, fullname: str, path=None, target=None):  # noqa: ANN001
        del path, target
        root = fullname.partition(".")[0]
        if root in BANNED_IMPORT_ROOTS:
            raise ProductionImportDenied(
                f"production import root {root!r} is forbidden in the acceptance scorer"
            )
        return None


def install_runtime_guard() -> None:
    """Install an import finder before any parser implementation is imported."""

    if not any(getattr(item, "_lattice_scorer_guard", False) for item in sys.meta_path):
        sys.meta_path.insert(0, _ProductionImportBlocker())


def assert_runtime_clean() -> None:
    """Reject a process that preloaded a forbidden implementation package."""

    loaded = sorted({name.partition(".")[0] for name in sys.modules} & BANNED_IMPORT_ROOTS)
    if loaded:
        raise ProductionImportDenied(f"forbidden production modules already loaded: {loaded}")


def scan_source_tree(source_root: Path) -> tuple[str, ...]:
    """Return deterministic violations for imports and literal dynamic imports."""

    violations: list[str] = []
    for path in sorted(source_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            roots: list[str] = []
            if isinstance(node, ast.Import):
                roots.extend(alias.name.partition(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                roots.append(node.module.partition(".")[0])
            elif isinstance(node, ast.Call):
                dynamic = _literal_dynamic_import(node)
                if dynamic is not None:
                    roots.append(dynamic.partition(".")[0])
            for root in roots:
                if root in BANNED_IMPORT_ROOTS:
                    relative = path.relative_to(source_root)
                    violations.append(f"{relative}:{node.lineno}: forbidden import {root}")
    return tuple(violations)


def _literal_dynamic_import(node: ast.Call) -> str | None:
    if not node.args or not isinstance(node.args[0], ast.Constant):
        return None
    value = node.args[0].value
    if not isinstance(value, str):
        return None
    if isinstance(node.func, ast.Name) and node.func.id == "__import__":
        return value
    if (
        isinstance(node.func, ast.Attribute)
        and node.func.attr == "import_module"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "importlib"
    ):
        return value
    return None

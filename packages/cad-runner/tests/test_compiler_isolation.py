from __future__ import annotations

import ast
from pathlib import Path

import pytest


CAD_RUNNER_PACKAGE = Path(__file__).resolve().parents[1] / "cad_runner"
COMPILER_MODULES = {
    name: CAD_RUNNER_PACKAGE / f"{name}.py"
    for name in ("compiler", "compiler_artifacts", "compiler_entry")
}
FORBIDDEN_IMPORT_FRAGMENTS = {
    "cad_runner.driver",
    "cad_runner.interference",
    "cad_runner.reference_geometry",
    "cad_runner.runner",
    "cad_runner.verifier",
    "verifier",
}
FORBIDDEN_MEASUREMENT_CALLS = {
    "Area",
    "BoundingBox",
    "Center",
    "CenterOfMass",
    "Length",
    "Solids",
    "Volume",
    "area",
    "boundingBox",
    "centerOfMass",
    "isValid",
    "length",
    "solids",
    "volume",
}


def _tree(module_name: str) -> ast.Module:
    return ast.parse(
        COMPILER_MODULES[module_name].read_text(encoding="utf-8"),
        filename=str(COMPILER_MODULES[module_name]),
    )


def _imports(tree: ast.AST) -> set[str]:
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
    return imported


@pytest.mark.parametrize("module_name", sorted(COMPILER_MODULES))
def test_compiler_modules_never_import_verifier_or_measurement_runner(
    module_name: str,
) -> None:
    imported = _imports(_tree(module_name))

    assert not {
        name
        for name in imported
        if any(fragment in name for fragment in FORBIDDEN_IMPORT_FRAGMENTS)
    }


def test_parent_and_artifact_modules_never_import_geometry_libraries() -> None:
    imported = _imports(_tree("compiler")) | _imports(_tree("compiler_artifacts"))

    assert not {
        name
        for name in imported
        if name == "cadquery" or name.startswith(("cadquery.", "OCP"))
    }


@pytest.mark.parametrize("module_name", sorted(COMPILER_MODULES))
def test_compiler_modules_make_no_geometry_measurement_calls(
    module_name: str,
) -> None:
    calls = [
        node.func.attr
        for node in ast.walk(_tree(module_name))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    ]

    assert not (set(calls) & FORBIDDEN_MEASUREMENT_CALLS)


def test_contained_entry_has_exactly_two_raw_export_calls() -> None:
    tree = _tree("compiler_entry")
    export_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "export_geometry"
    ]
    exporter_snapshots = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "export_geometry"
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "export"
    ]
    constants = {
        node.targets[0].id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    }

    assert len(export_calls) == 2
    assert len(exporter_snapshots) == 1
    assert constants["_STEP_NAME"] == "raw_geometry.step"
    assert constants["_STL_NAME"] == "raw_geometry.stl"


def test_parent_hardcodes_untrusted_recipe_containment_mode() -> None:
    run_calls = [
        node
        for node in ast.walk(_tree("compiler"))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_run_contained"
    ]

    assert len(run_calls) == 1
    trust_keywords = [
        keyword.value
        for keyword in run_calls[0].keywords
        if keyword.arg == "trust_mode"
    ]
    assert len(trust_keywords) == 1
    assert isinstance(trust_keywords[0], ast.Constant)
    assert trust_keywords[0].value == "untrusted_recipe"


def test_package_initializer_contains_no_eager_runner_or_verifier_imports() -> None:
    tree = ast.parse(
        (CAD_RUNNER_PACKAGE / "__init__.py").read_text(encoding="utf-8"),
        filename=str(CAD_RUNNER_PACKAGE / "__init__.py"),
    )

    assert not {
        name
        for name in _imports(tree)
        if name in {"cad_runner.runner", "cad_runner.verifier_validator"}
        or name.endswith((".runner", ".verifier_validator"))
    }

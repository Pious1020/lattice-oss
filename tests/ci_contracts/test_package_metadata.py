from pathlib import Path
import tomllib


ROOT = Path(__file__).parents[2]
WORKSPACE_MANIFEST = ROOT / "apps/macos/Cargo.toml"
REPOSITORY_LICENSE = ROOT / "LICENSE"


def _read_toml(path: Path) -> dict:
    return tomllib.loads(path.read_text())


def _workspace_member_manifests() -> tuple[Path, ...]:
    workspace = _read_toml(WORKSPACE_MANIFEST)["workspace"]
    return tuple(
        sorted(
            WORKSPACE_MANIFEST.parent / member / "Cargo.toml"
            for member in workspace["members"]
        )
    )


def _python_project_manifests() -> tuple[Path, ...]:
    return (
        ROOT / "pyproject.toml",
        ROOT / "apps/api/pyproject.toml",
        *tuple(sorted((ROOT / "packages").glob("*/pyproject.toml"))),
    )


def test_every_python_distribution_is_apache_licensed_and_nonpublishable():
    manifests = _python_project_manifests()
    assert len(manifests) == 31
    for manifest in manifests:
        document = _read_toml(manifest)
        assert document["project"]["license"] == "Apache-2.0", manifest
        assert document["tool"]["lattice"]["package"]["publish"] is False, manifest


def test_integration_packages_declare_their_direct_runtime_boundaries():
    expected = {
        ROOT / "pyproject.toml": {
            "lattice-advanced-cad",
            "lattice-cad-feature-tools",
            "lattice-dfma",
            "lattice-engineering-workspaces",
            "lattice-geometry-evidence",
            "lattice-research-tools",
            "lattice-tool-runtime",
        },
        ROOT / "apps/api/pyproject.toml": {
            "lattice-agent-orchestrator",
            "lattice-cad-runner",
            "lattice-common",
            "lattice-design-state",
            "lattice-model-router",
            "lattice-package-builder",
            "lattice-research-tools",
            "lattice-tool-runtime",
            "lattice-validator",
            "pydantic",
        },
        ROOT / "packages/agent-orchestrator/pyproject.toml": {
            "lattice-advanced-cad",
            "lattice-cad-feature-tools",
            "lattice-dfma",
            "lattice-engineering-workspaces",
            "lattice-recipe-library",
            "lattice-research-tools",
            "lattice-tool-runtime",
        },
        ROOT / "packages/assembly-composer/pyproject.toml": {
            "lattice-assembly-graph",
            "pydantic",
        },
        ROOT / "packages/assembly-graph/pyproject.toml": {"lattice-bom"},
        ROOT / "packages/cad-ir/pyproject.toml": {"pydantic"},
        ROOT / "packages/cad-runner/pyproject.toml": {"cadquery", "cadquery-ocp"},
        ROOT / "packages/design-state/pyproject.toml": {
            "lattice-bom",
            "lattice-common",
        },
        ROOT / "packages/evals/pyproject.toml": {
            "cadquery",
            "lattice-bom",
            "lattice-cad-runner",
            "lattice-design-state",
            "lattice-validator",
        },
        ROOT / "packages/onshape/pyproject.toml": {"lattice-common"},
        ROOT / "packages/validator/pyproject.toml": {
            "lattice-assembly-graph",
            "lattice-common",
        },
    }
    for manifest, required in expected.items():
        raw = _read_toml(manifest)["project"]["dependencies"]
        names = {item.split("[", 1)[0].split(";", 1)[0].split(">", 1)[0] for item in raw}
        assert required <= names, manifest


def test_cargo_workspace_uses_repository_license_file():
    workspace = _read_toml(WORKSPACE_MANIFEST)["workspace"]["package"]
    assert "license" not in workspace
    assert (WORKSPACE_MANIFEST.parent / workspace["license-file"]).resolve() == (
        REPOSITORY_LICENSE.resolve()
    )
    assert "Apache License" in REPOSITORY_LICENSE.read_text()


def test_every_native_crate_is_nonpublishable_and_inherits_license_file():
    manifests = _workspace_member_manifests()
    assert manifests
    assert manifests == tuple(sorted((ROOT / "apps/macos/crates").glob("*/Cargo.toml")))

    for manifest in manifests:
        package = _read_toml(manifest)["package"]
        assert package["publish"] is False, manifest
        assert "license" not in package, manifest
        assert package["license-file"] == {"workspace": True}, manifest

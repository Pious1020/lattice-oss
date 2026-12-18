from pathlib import Path
import subprocess

import pytest

from scripts.ci import repository_hygiene as hygiene


def _personal_path(username: str, suffix: str = "project") -> str:
    return "/" + f"Users/{username}/{suffix}"


def _secret_assignment(name: str, value: str) -> str:
    return f"{name}='{value}'\n"


def test_secret_scan_ignores_variable_name_but_catches_assignment(tmp_path, monkeypatch):
    safe = tmp_path / "safe.py"
    safe.write_text("name = 'ZAI_API_KEY'\n")
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)
    assert hygiene.findings(["safe.py"])["credentials"] == []
    realistic = "sk-" + "a" * 24
    safe.write_text(f"ZAI_API_KEY='{realistic}'\n")
    assert hygiene.findings(["safe.py"])["credentials"] == ["safe.py"]
    for assignment in (
        f'"OPENAI_API_KEY": "{realistic}"',
        f"ANTHROPIC_API_KEY: {realistic}",
        f'os.environ["ZAI_API_KEY"] = "{realistic}"',
    ):
        safe.write_text(assignment)
        assert hygiene.findings(["safe.py"])["credentials"] == ["safe.py"]
    safe.write_text("NOT_OPENAI_API_KEY=variedCredentialValue987654321\n")
    assert hygiene.findings(["safe.py"])["credentials"] == []


def test_personal_path_placeholders_are_ignored_but_real_user_is_flagged(tmp_path, monkeypatch):
    sample = tmp_path / "sample.txt"
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)
    for username in (
        "...",
        "example",
        "<user>",
        "$USER",
        "%USERNAME%",
        "runner",
        "fixture-owner",
        "[...]",
    ):
        sample.write_text(_personal_path(username) + "\n")
        assert hygiene.findings(["sample.txt"])["personal_paths"] == []
    sample.write_text(_personal_path("alice") + "\n")
    assert hygiene.findings(["sample.txt"])["personal_paths"] == ["sample.txt"]
    sample.write_text("C:" + "\\" + "Users" + r"\alice\project")
    assert hygiene.findings(["sample.txt"])["personal_paths"] == ["sample.txt"]
    sample.write_text("/untrusted/home/bin\n")
    assert hygiene.findings(["sample.txt"])["personal_paths"] == []


def test_dependency_lockfiles_are_not_ledgers(tmp_path, monkeypatch):
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)
    lockfiles = (
        "Cargo.lock",
        "uv.lock",
        "uv-tool.lock",
        "pip-audit-tool.lock",
        "python-build-tool.lock",
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
    )
    for name in lockfiles:
        (tmp_path / name).write_text("lock\n")
    assert hygiene.findings(list(lockfiles))["ledgers"] == []
    (tmp_path / "runtime.lock").write_text("lock\n")
    assert hygiene.findings(["runtime.lock"])["ledgers"] == ["runtime.lock"]


def test_architecture_archive_is_scanned_even_when_export_ignored(tmp_path, monkeypatch):
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)
    (tmp_path / "lattice_ops").mkdir()
    (tmp_path / "lattice_ops" / "history.md").write_text(_personal_path("alice", "private"))
    assert hygiene.findings(["lattice_ops/history.md"])["personal_paths"] == [
        "lattice_ops/history.md"
    ]
    assert hygiene.findings(["lattice_ops/history.md"], all_tracked=True)["personal_paths"] == [
        "lattice_ops/history.md"
    ]
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "workflow.yml").write_text(_personal_path("alice", "private"))
    assert hygiene.findings([".github/workflow.yml"])["personal_paths"] == [
        ".github/workflow.yml"
    ]


def test_path_selection_is_repeatable_tracked_only_and_absolute_safe(tmp_path, monkeypatch):
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)
    paths = ["apps/macos/a.swift", "apps/api/a.py", "apps/macos/target/generated"]
    selected = hygiene.select_tracked(paths, [Path("apps/macos"), Path("apps/api")])
    assert selected == ["apps/macos/a.swift", "apps/api/a.py", "apps/macos/target/generated"]
    assert hygiene.select_tracked(paths, [tmp_path / "apps/macos"]) == [
        "apps/macos/a.swift",
        "apps/macos/target/generated",
    ]
    assert hygiene.select_tracked(paths, [Path(".")]) == paths
    with pytest.raises(ValueError, match="outside the repository"):
        hygiene.select_tracked(paths, [tmp_path.parent / "elsewhere"])
    with pytest.raises(ValueError, match="did not match"):
        hygiene.select_tracked(paths, [Path("apps/macos"), Path("missing")])


def test_empty_provider_assignment_does_not_capture_the_next_line(tmp_path, monkeypatch):
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)
    sample = tmp_path / ".env.example"
    sample.write_text("ZAI_" + "API_KEY=\nLATTICE_STRONG_MODEL=glm-5.2\n")
    assert hygiene.findings([".env.example"])["credentials"] == []


def test_repository_specific_bearer_and_onshape_secrets_are_scanned(tmp_path, monkeypatch):
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)
    sample = tmp_path / "sample.env"
    for name in (
        "AWS_SECRET_ACCESS_KEY",
        "GITHUB_TOKEN",
        "LATTICE_API_BEARER_TOKEN",
        "ONSHAPE_SECRET_KEY",
    ):
        sample.write_text(f"{name}=variedCredentialValue987654321\n")
        assert hygiene.findings(["sample.env"])["credentials"] == ["sample.env"]


def test_personal_path_baseline_is_bound_to_the_exact_file_digest(tmp_path, monkeypatch):
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)
    sample = tmp_path / "docs/example.md"
    sample.parent.mkdir()
    sample.write_text(_personal_path("alice", "private") + "\n")
    relative = "docs/example.md"
    baseline_path = tmp_path / "baseline.txt"
    baseline_path.write_text(f"{hygiene.file_sha256(relative)}  {relative}\n")
    baseline = hygiene.load_personal_path_baseline(baseline_path)
    assert hygiene.matching_personal_path_baseline([relative], baseline) == {relative}
    sample.write_text(
        _personal_path("alice", "private") + "\n" + _personal_path("bob", "new") + "\n"
    )
    assert hygiene.matching_personal_path_baseline([relative], baseline) == set()
    baseline_path.write_text(f"{'0' * 64}  ../outside\n")
    with pytest.raises(ValueError, match="invalid personal-path baseline"):
        hygiene.load_personal_path_baseline(baseline_path)


def test_generated_targets_and_common_cache_families_are_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)
    paths = [
        "apps/macos/target/debug/object.o",
        "pkg/.mypy_cache/state",
        "pkg/__pycache__/module.pyc",
        "web/node_modules/pkg/index.js",
    ]
    for rel in paths:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("generated")
    assert hygiene.findings(paths)["generated_or_cache"] == paths


def test_synthetic_secret_candidates_are_ignored_but_varied_realistic_key_is_caught(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(hygiene, "ROOT", tmp_path)
    sample = tmp_path / "sample.txt"
    sample.write_text("ZAI_API_KEY='sk-" + "a" * 24 + "'\n")
    assert hygiene.findings(["sample.txt"])["credentials"] == ["sample.txt"]
    sample.write_text(_secret_assignment("ZAI_API_KEY", "sk-test-key-placeholder"))
    assert hygiene.findings(["sample.txt"])["credentials"] == []
    sample.write_text(_secret_assignment("ZAI_API_KEY", "sk-fixture-token-placeholder"))
    assert hygiene.findings(["sample.txt"])["credentials"] == []
    sample.write_text(_secret_assignment("ZAI_API_KEY", "sk-" + "test-liveCredential1234567890"))
    assert hygiene.findings(["sample.txt"])["credentials"] == ["sample.txt"]
    sample.write_text("ZAI_API_KEY='sk-" + "abc123XYZ987" * 2 + "'\n")
    assert hygiene.findings(["sample.txt"])["credentials"] == ["sample.txt"]


def test_gitattributes_has_source_distribution_exclusions():
    text = (hygiene.ROOT / ".gitattributes").read_text()
    for pattern in (
        "**/target/ export-ignore",
        "**/.DS_Store export-ignore",
        "/runs/ export-ignore",
        "/lattice_ops/ export-ignore",
    ):
        assert pattern in text
    for pattern in (
        "*.py text eol=lf",
        "*.sh text eol=lf",
        "*.bash text eol=lf",
        "*.zsh text eol=lf",
        "*.yml text eol=lf",
    ):
        assert pattern in text
    attrs = subprocess.check_output(
        [
            "git",
            "check-attr",
            "export-ignore",
            "--",
            "apps/macos/target/",
            "lattice_ops/",
            "packages/recipe-library/recipe_library/corpus/raw/build123d/LICENSE",
        ],
        cwd=hygiene.ROOT,
        text=True,
    )
    assert "apps/macos/target/: export-ignore: set" in attrs
    assert "lattice_ops/: export-ignore: set" in attrs
    assert "raw/build123d/LICENSE: export-ignore: unspecified" in attrs


def test_dependency_lockfiles_remain_trackable():
    text = (hygiene.ROOT / ".gitignore").read_text()
    assert "**/*.lock" not in text
    for name in ("Cargo.lock", "package-lock.json", "yarn.lock", "pnpm-lock.yaml"):
        assert name not in text
        result = subprocess.run(
            ["git", "check-ignore", "--no-index", "--quiet", name],
            cwd=hygiene.ROOT,
            check=False,
        )
        assert result.returncode == 1, name
    assert ".env.*" in text and "!.env.example" in text and "/tmp/" in text


def test_legal_notice_preserves_third_party_terms():
    text = (hygiene.ROOT / "THIRD_PARTY_NOTICES.md").read_text()
    for name, license_name in (
        ("build123d", "Apache-2.0"),
        ("cadquery-contrib", "MIT"),
        ("cadquery-core", "Apache-2.0"),
        ("cq_gears", "Apache-2.0"),
        ("cq_warehouse", "Apache-2.0"),
    ):
        row = next(line for line in text.splitlines() if line.startswith(f"| {name} |"))
        assert license_name in row and "PROVENANCE.json" in row
    assert "three.js" in text
    assert "0.128.0" in text
    assert "apps/web/vendor/THREE-R128-LICENSE.txt" in text


def test_security_policy_provides_a_private_reporting_route():
    text = (hygiene.ROOT / "SECURITY.md").read_text()
    assert "/security/advisories/new" in text
    assert "before opening a public issue" in text

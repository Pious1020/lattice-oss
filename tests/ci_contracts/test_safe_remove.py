from __future__ import annotations

import os
from pathlib import Path
import pwd
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/ci/safe_remove.py"




@pytest.fixture
def outside_tmp(tmp_path: Path) -> Path:
    resolved = tmp_path.resolve()
    with pytest.raises(ValueError):
        resolved.relative_to(ROOT)
    return resolved


def _run(
    *arguments: str,
    cwd: Path = ROOT,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *arguments],
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_cli_requires_explicit_target_and_allowed_root(outside_tmp: Path):
    target = outside_tmp / "target"
    target.mkdir()

    missing_target = _run("--allowed-root", str(outside_tmp), "--dry-run")
    missing_root = _run("--target", str(target), "--dry-run")

    assert missing_target.returncode == 2
    assert "the following arguments are required: --target" in missing_target.stderr
    assert missing_root.returncode == 2
    assert "the following arguments are required: --allowed-root" in missing_root.stderr


@pytest.mark.parametrize("target", ["", "relative/path"])
def test_empty_and_relative_targets_are_refused(outside_tmp: Path, target: str):
    result = _run("--target", target, "--allowed-root", str(outside_tmp), "--dry-run")

    assert result.returncode == 2
    assert "target must" in result.stderr


def test_ambiguous_paths_are_refused(outside_tmp: Path):
    allowed_root = outside_tmp / "allowed"
    target = allowed_root / "target"
    target.mkdir(parents=True)
    ambiguous_target = f"{allowed_root}/../allowed/target"
    ambiguous_root = f"{allowed_root}/"

    target_result = _run(
        "--target",
        ambiguous_target,
        "--allowed-root",
        str(allowed_root),
        "--dry-run",
    )
    root_result = _run(
        "--target",
        str(target),
        "--allowed-root",
        ambiguous_root,
        "--dry-run",
    )

    assert target_result.returncode == 2
    assert "must be normalized" in target_result.stderr
    assert root_result.returncode == 2
    assert "must be normalized" in root_result.stderr
    assert target.is_dir()


def test_overridden_home_cannot_authorize_real_home_deletion(outside_tmp: Path):
    passwd_home = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    environment = os.environ.copy()
    environment["HOME"] = str(outside_tmp)

    result = _run(
        "--target",
        str(passwd_home),
        "--allowed-root",
        str(passwd_home.parent),
        "--dry-run",
        env=environment,
    )

    assert result.returncode == 2
    assert "protected actual passwd home" in result.stderr
    assert passwd_home.is_dir()

    if passwd_home.parent != Path("/"):
        ancestor_result = _run(
            "--target",
            str(passwd_home.parent),
            "--allowed-root",
            str(passwd_home.parent.parent),
            "--dry-run",
            env=environment,
        )
        assert ancestor_result.returncode == 2
        assert "protected actual passwd home" in ancestor_result.stderr


def test_root_repository_cwd_and_allowed_root_are_refused(outside_tmp: Path):
    allowed_root = outside_tmp / "allowed"
    working_directory = outside_tmp / "working"
    allowed_root.mkdir()
    working_directory.mkdir()

    root_result = _run("--target", "/", "--allowed-root", "/", "--dry-run")
    repository_result = _run(
        "--target",
        str(ROOT),
        "--allowed-root",
        str(ROOT.parent),
        "--dry-run",
    )
    cwd_result = _run(
        "--target",
        str(working_directory),
        "--allowed-root",
        str(outside_tmp),
        "--dry-run",
        cwd=working_directory,
    )
    allowed_root_result = _run(
        "--target",
        str(allowed_root),
        "--allowed-root",
        str(allowed_root),
        "--dry-run",
    )

    assert root_result.returncode == 2
    assert "protected filesystem root" in root_result.stderr
    assert repository_result.returncode == 2
    assert "protected repository root" in repository_result.stderr
    assert cwd_result.returncode == 2
    assert "protected current working directory" in cwd_result.stderr
    assert allowed_root_result.returncode == 2
    assert "strict lexical descendant" in allowed_root_result.stderr
    assert allowed_root.is_dir()
    assert working_directory.is_dir()


def test_sibling_and_symlinked_parent_escapes_are_refused(outside_tmp: Path):
    allowed_root = outside_tmp / "allowed"
    sibling = outside_tmp / "sibling"
    victim = sibling / "victim"
    allowed_root.mkdir()
    victim.mkdir(parents=True)
    (allowed_root / "jump").symlink_to(sibling, target_is_directory=True)

    sibling_result = _run(
        "--target",
        str(victim),
        "--allowed-root",
        str(allowed_root),
        "--dry-run",
    )
    symlinked_parent_result = _run(
        "--target",
        str(allowed_root / "jump" / "victim"),
        "--allowed-root",
        str(allowed_root),
        "--dry-run",
    )

    assert sibling_result.returncode == 2
    assert "strict lexical descendant" in sibling_result.stderr
    assert symlinked_parent_result.returncode == 2
    assert "escapes the allowed root" in symlinked_parent_result.stderr
    assert victim.is_dir()


def test_symlink_to_protected_directory_only_unlinks_the_symlink(outside_tmp: Path):
    allowed_root = outside_tmp / "allowed"
    allowed_root.mkdir()
    link = allowed_root / "repository-link"
    link.symlink_to(ROOT, target_is_directory=True)
    protected_marker = ROOT / "README.md"
    assert protected_marker.is_file()

    result = _run(
        "--target",
        str(link),
        "--allowed-root",
        str(allowed_root),
    )

    assert result.returncode == 0, result.stderr
    assert not os.path.lexists(link)
    assert protected_marker.is_file()


def test_valid_temp_file_and_subtree_are_deleted(outside_tmp: Path):
    allowed_root = outside_tmp / "allowed"
    subtree = allowed_root / "job" / "nested"
    subtree.mkdir(parents=True)
    (subtree / "artifact.txt").write_text("temporary")
    file_target = allowed_root / "single.tmp"
    file_target.write_text("temporary")

    file_result = _run(
        "--target",
        str(file_target),
        "--allowed-root",
        str(allowed_root),
    )
    tree_result = _run(
        "--target",
        str(allowed_root / "job"),
        "--allowed-root",
        str(allowed_root),
    )

    assert file_result.returncode == 0, file_result.stderr
    assert tree_result.returncode == 0, tree_result.stderr
    assert not file_target.exists()
    assert not (allowed_root / "job").exists()
    assert allowed_root.is_dir()


def test_dry_run_validates_but_preserves_target(outside_tmp: Path):
    allowed_root = outside_tmp / "allowed"
    target = allowed_root / "job"
    target.mkdir(parents=True)
    (target / "artifact.txt").write_text("temporary")

    result = _run(
        "--target",
        str(target),
        "--allowed-root",
        str(allowed_root),
        "--dry-run",
    )

    assert result.returncode == 0, result.stderr
    assert "DRY-RUN: would remove" in result.stdout
    assert (target / "artifact.txt").read_text() == "temporary"

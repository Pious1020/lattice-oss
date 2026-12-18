"""Focused unit tests for isolated compilation workspace staging."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cad_runner.staging.lifecycle as lifecycle_module
from cad_runner.staging.lifecycle import (
    StagingCleanupError,
    StagingLimits,
    StagingManager,
    StagingQuotaError,
    StagingSecurityError,
    StagingStateError,
)


class StagingManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary_directory.cleanup)

        self.test_root = Path(self._temporary_directory.name)
        self.stage_root = self.test_root / "stages"
        self.source_root = self.test_root / "dependencies"
        self.source_root.mkdir()

    def make_manager(self, **kwargs: object) -> StagingManager:
        manager = StagingManager(self.stage_root, **kwargs)
        self.addCleanup(manager.cleanup)
        return manager

    @staticmethod
    def mode(path: Path) -> int:
        return stat.S_IMODE(path.stat().st_mode)

    def test_limits_reject_negative_and_boolean_values(self) -> None:
        invalid_limits = (
            {"max_bytes": -1},
            {"max_files": -1},
            {"max_directories": -1},
            {"max_file_bytes": -1},
            {"max_depth": -1},
            {"min_free_bytes": -1},
            {"max_files": True},
        )

        for values in invalid_limits:
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    StagingLimits(**values)

    def test_manager_rejects_invalid_cleanup_configuration(self) -> None:
        invalid_options = (
            {"cleanup_attempts": 1.5},
            {"cleanup_retry_seconds": float("nan")},
            {"cleanup_retry_seconds": True},
            {"raise_on_cleanup_error": 1},
        )

        for options in invalid_options:
            with self.subTest(options=options):
                with self.assertRaises(ValueError):
                    StagingManager(self.stage_root, **options)

        with self.assertRaises(TypeError):
            StagingManager(self.stage_root, limits=object())

        for staging_root in ("", "nul\x00root"):
            with self.subTest(staging_root=staging_root):
                with self.assertRaises(ValueError):
                    StagingManager(staging_root)

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits are required")
    def test_create_makes_unique_restricted_stages(self) -> None:
        first = self.make_manager()
        second = self.make_manager()

        first_path = first.create("same-run")
        second_path = second.create("same-run")

        self.assertNotEqual(first_path, second_path)
        self.assertEqual(first_path.parent, self.stage_root)
        self.assertEqual(second_path.parent, self.stage_root)
        self.assertTrue(first_path.name.startswith("stage_same-run"))
        self.assertTrue(second_path.name.startswith("stage_same-run"))
        self.assertEqual(self.mode(first_path), 0o700)
        self.assertEqual(self.mode(second_path), 0o700)

        script = first.write_adapted_script("entrypoint.py", "print('safe')\n")
        self.assertEqual(self.mode(script), 0o600)

    def test_create_sanitizes_a_traversal_shaped_run_id(self) -> None:
        manager = self.make_manager()

        stage = manager.create("../../evil/run")

        self.assertEqual(stage.parent, self.stage_root)
        self.assertTrue(stage.name.startswith("stage_evil_run_"))
        self.assertFalse((self.test_root / "evil").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits are required")
    def test_create_rejects_a_non_sticky_world_writable_stage_root(self) -> None:
        self.stage_root.mkdir()
        self.stage_root.chmod(0o777)
        manager = self.make_manager()

        with self.assertRaises(StagingSecurityError):
            manager.create("unsafe-root")

        self.assertEqual(list(self.stage_root.iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits are required")
    def test_create_allows_a_sticky_shared_stage_root(self) -> None:
        self.stage_root.mkdir()
        self.stage_root.chmod(0o1777)
        manager = self.make_manager()

        stage = manager.create("sticky-root")

        self.assertEqual(stage.parent, self.stage_root)
        self.assertEqual(self.mode(stage), 0o700)
        self.assertTrue(manager.cleanup().removed)

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits are required")
    def test_create_rejects_a_stage_root_below_an_unsafe_ancestor(self) -> None:
        unsafe_parent = self.test_root / "unsafe-parent"
        unsafe_parent.mkdir()
        unsafe_parent.chmod(0o777)
        nested_stage_root = unsafe_parent / "stages"
        nested_stage_root.mkdir(mode=0o700)
        manager = StagingManager(nested_stage_root)
        self.addCleanup(manager.cleanup)

        with self.assertRaises(StagingSecurityError):
            manager.create("unsafe-ancestor")

        self.assertEqual(list(nested_stage_root.iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits are required")
    def test_environment_redirects_writable_paths_and_scrubs_python_injection(
        self,
    ) -> None:
        manager = self.make_manager(extra_environment={"LATTICE_STAGE": "1"})
        stage = manager.create("environment")
        base_environment = {
            "PATH": "/usr/bin",
            "KEEP_ME": "present",
            "HOME": "/real/home",
            "PYTHONHOME": "/external/python-home",
            "PYTHONPATH": "/external/python-path",
            "PYTHONSTARTUP": "/external/startup.py",
            "PYTHONUSERBASE": "/external/user-base",
        }
        original_environment = dict(base_environment)

        environment = manager.environment(
            base_environment, {"LATTICE_RUN": "isolated"}
        )

        self.assertEqual(base_environment, original_environment)
        self.assertEqual(environment["PATH"], "/usr/bin")
        self.assertEqual(environment["KEEP_ME"], "present")
        self.assertEqual(environment["LATTICE_STAGE"], "1")
        self.assertEqual(environment["LATTICE_RUN"], "isolated")
        self.assertEqual(Path(environment["LATTICE_STAGE_DIR"]), stage)
        self.assertEqual(environment["LATTICE_STAGE_RUN_ID"], "environment")
        self.assertEqual(environment["PYTHONNOUSERSITE"], "1")
        for key in (
            "PYTHONHOME",
            "PYTHONPATH",
            "PYTHONSTARTUP",
            "PYTHONUSERBASE",
        ):
            self.assertNotIn(key, environment)

        redirected = {
            "HOME": stage / "home",
            "TMPDIR": stage / "tmp",
            "TEMP": stage / "tmp",
            "TMP": stage / "tmp",
            "XDG_CACHE_HOME": stage / "cache",
            "XDG_CONFIG_HOME": stage / "config",
            "XDG_DATA_HOME": stage / "data",
            "XDG_STATE_HOME": stage / "state",
            "PYTHONPYCACHEPREFIX": stage / "pycache",
        }
        for key, expected_path in redirected.items():
            with self.subTest(key=key):
                self.assertEqual(Path(environment[key]), expected_path)
                self.assertTrue(expected_path.is_dir())
                self.assertEqual(self.mode(expected_path), 0o700)

    def test_environment_rejects_overrides_of_isolated_keys(self) -> None:
        manager = self.make_manager()
        manager.create("environment-overrides")

        for key in ("HOME", "TMPDIR", "PYTHONPATH", "PYTHONHOME"):
            with self.subTest(key=key):
                with self.assertRaises(StagingSecurityError):
                    manager.environment({}, {key: "/outside"})

        with self.assertRaises(StagingSecurityError):
            StagingManager(
                self.stage_root,
                extra_environment={"PYTHONPATH": "/outside"},
            )

    def test_default_environment_does_not_inherit_host_secrets_or_injection(
        self,
    ) -> None:
        manager = self.make_manager()
        manager.create("minimal-environment")
        host_environment = {
            "PATH": "/untrusted/home/bin:/usr/bin",
            "LANG": "C.UTF-8",
            "OPENAI_API_KEY": "must-not-leak",
            "LD_PRELOAD": "/outside/inject.so",
            "DYLD_INSERT_LIBRARIES": "/outside/inject.dylib",
            "BASH_ENV": "/outside/bashrc",
            "NODE_OPTIONS": "--require=/outside/inject.js",
        }

        with mock.patch.dict(os.environ, host_environment, clear=True):
            environment = manager.environment()

        self.assertEqual(environment["PATH"], os.defpath)
        self.assertEqual(environment["LANG"], "C.UTF-8")
        for key in (
            "OPENAI_API_KEY",
            "LD_PRELOAD",
            "DYLD_INSERT_LIBRARIES",
            "BASH_ENV",
            "NODE_OPTIONS",
        ):
            with self.subTest(key=key):
                self.assertNotIn(key, environment)

    def test_environment_rejects_loader_shell_and_language_injection_extras(
        self,
    ) -> None:
        manager = self.make_manager()
        manager.create("injection-environment")

        for key in (
            "LD_PRELOAD",
            "DYLD_INSERT_LIBRARIES",
            "BASH_ENV",
            "NODE_OPTIONS",
        ):
            with self.subTest(key=key):
                with self.assertRaises(StagingSecurityError):
                    manager.environment({}, {key: "/outside"})

    def test_environment_directory_quota_failure_is_atomic(self) -> None:
        manager = self.make_manager(max_directories=6)
        stage = manager.create("environment-directory-quota")

        with self.assertRaises(StagingQuotaError):
            manager.environment({})

        self.assertEqual(list(stage.iterdir()), [])

    def test_environment_directory_creation_failure_rolls_back_new_paths(
        self,
    ) -> None:
        manager = self.make_manager()
        stage = manager.create("environment-directory-rollback")
        original_ensure_directory = manager._ensure_directory
        calls = 0

        def fail_on_third_directory(directory: Path) -> Path:
            nonlocal calls
            calls += 1
            if calls == 3:
                raise PermissionError("simulated directory failure")
            return original_ensure_directory(directory)

        with mock.patch.object(
            manager,
            "_ensure_directory",
            side_effect=fail_on_third_directory,
        ):
            with self.assertRaises(PermissionError):
                manager.environment({})

        self.assertEqual(list(stage.iterdir()), [])

    def test_environment_rejects_a_preexisting_file_without_partial_setup(
        self,
    ) -> None:
        manager = self.make_manager()
        stage = manager.create("environment-file-collision")
        collision = stage / "cache"
        collision.write_bytes(b"must-survive")

        with self.assertRaises(StagingSecurityError):
            manager.environment({})

        self.assertEqual(list(stage.iterdir()), [collision])
        self.assertEqual(collision.read_bytes(), b"must-survive")

    def test_copy_dependency_copies_only_the_requested_file(self) -> None:
        requested = self.source_root / "fixture_util.py"
        requested.write_text("VALUE = 1\n", encoding="utf-8")
        sibling = self.source_root / "unrequested_secret.py"
        sibling.write_text("SECRET = True\n", encoding="utf-8")
        manager = self.make_manager()
        stage = manager.create("minimal-copy")

        copied = manager.copy_dependency(requested)

        self.assertEqual(copied, stage / requested.name)
        self.assertEqual(copied.read_bytes(), requested.read_bytes())
        self.assertFalse((stage / sibling.name).exists())

    def test_copy_dependency_rejects_an_empty_source_instead_of_copying_cwd(
        self,
    ) -> None:
        manager = self.make_manager()
        stage = manager.create("empty-source")

        with self.assertRaises(ValueError):
            manager.copy_dependency("")

        self.assertEqual(list(stage.iterdir()), [])

    def test_copy_dependency_copies_exact_requested_directory_tree(self) -> None:
        package = self.source_root / "fixture_package"
        nested = package / "nested"
        nested.mkdir(parents=True)
        (package / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
        (nested / "utility.py").write_text("UTILITY = 2\n", encoding="utf-8")
        adjacent = self.source_root / "not_requested.py"
        adjacent.write_text("SECRET = True\n", encoding="utf-8")
        manager = self.make_manager()
        stage = manager.create("directory-copy")

        copied = manager.copy_dependency(package, "vendor/fixture_package")

        self.assertEqual(copied, stage / "vendor" / "fixture_package")
        self.assertEqual(
            (copied / "__init__.py").read_text(encoding="utf-8"), "VALUE = 1\n"
        )
        self.assertEqual(
            (copied / "nested" / "utility.py").read_text(encoding="utf-8"),
            "UTILITY = 2\n",
        )
        self.assertFalse((stage / adjacent.name).exists())

    def test_copy_dependency_allows_a_nested_safe_destination(self) -> None:
        requested = self.source_root / "fixture_util.py"
        requested.write_text("VALUE = 1\n", encoding="utf-8")
        manager = self.make_manager()
        stage = manager.create("nested-copy")

        copied = manager.copy_dependency(requested, "vendor/fixture_util.py")

        self.assertEqual(copied, stage / "vendor" / "fixture_util.py")
        self.assertEqual(copied.read_text(encoding="utf-8"), "VALUE = 1\n")

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits are required")
    def test_copy_dependency_restricts_copied_files_and_created_directories(
        self,
    ) -> None:
        requested = self.source_root / "fixture_util.py"
        requested.write_text("VALUE = 1\n", encoding="utf-8")
        requested.chmod(0o666)
        manager = self.make_manager()
        stage = manager.create("copy-permissions")

        copied = manager.copy_dependency(requested, "vendor/lib/fixture_util.py")

        self.assertEqual(self.mode(copied), 0o600)
        self.assertEqual(self.mode(stage / "vendor"), 0o700)
        self.assertEqual(self.mode(stage / "vendor" / "lib"), 0o700)

    def test_copy_dependency_rejects_escape_destinations_without_partial_files(
        self,
    ) -> None:
        requested = self.source_root / "fixture_util.py"
        requested.write_text("VALUE = 1\n", encoding="utf-8")
        manager = self.make_manager()
        stage = manager.create("safe-copy")

        for destination in ("../escape.py", self.test_root / "absolute.py"):
            with self.subTest(destination=destination):
                with self.assertRaises(StagingSecurityError):
                    manager.copy_dependency(requested, destination)

        self.assertEqual(list(stage.rglob("*")), [])
        self.assertFalse((self.test_root / "escape.py").exists())
        self.assertFalse((self.test_root / "absolute.py").exists())

    def test_write_rejects_escape_destinations_without_partial_files(self) -> None:
        manager = self.make_manager()
        stage = manager.create("safe-write")

        for destination in (
            "",
            ".",
            "../escape.py",
            "nested/../../escape.py",
            "nul\x00.py",
            self.test_root / "absolute.py",
        ):
            with self.subTest(destination=destination):
                with self.assertRaises(StagingSecurityError):
                    manager.write_adapted_script(destination, b"malicious")

        self.assertEqual(list(stage.rglob("*")), [])
        self.assertFalse((self.test_root / "escape.py").exists())
        self.assertFalse((self.test_root / "absolute.py").exists())

    def test_staging_never_overwrites_an_existing_destination(self) -> None:
        requested = self.source_root / "fixture_util.py"
        requested.write_text("DEPENDENCY = 1\n", encoding="utf-8")
        manager = self.make_manager()
        stage = manager.create("exclusive-destination")
        existing = manager.write_adapted_script("entrypoint.py", b"original")

        with self.assertRaises(StagingSecurityError):
            manager.write_adapted_script("entrypoint.py", b"replacement")
        with self.assertRaises(StagingSecurityError):
            manager.copy_dependency(requested, "entrypoint.py")

        self.assertEqual(existing.read_bytes(), b"original")
        self.assertEqual(list(stage.iterdir()), [existing])

    @unittest.skipUnless(hasattr(os, "symlink"), "symbolic links are unavailable")
    def test_copy_dependency_rejects_a_symbolic_link_source(self) -> None:
        real_source = self.source_root / "real.py"
        real_source.write_text("VALUE = 1\n", encoding="utf-8")
        linked_source = self.source_root / "linked.py"
        linked_source.symlink_to(real_source)
        manager = self.make_manager()
        stage = manager.create("symlink-source")

        with self.assertRaises(StagingSecurityError):
            manager.copy_dependency(linked_source)

        self.assertEqual(list(stage.rglob("*")), [])

    @unittest.skipUnless(hasattr(os, "symlink"), "symbolic links are unavailable")
    def test_copy_dependency_rejects_internal_directory_symlinks_atomically(
        self,
    ) -> None:
        package = self.source_root / "fixture_package"
        package.mkdir()
        real_source = package / "real.py"
        real_source.write_text("VALUE = 1\n", encoding="utf-8")
        (package / "linked.py").symlink_to(real_source)
        manager = self.make_manager()
        stage = manager.create("directory-symlink")

        with self.assertRaises(StagingSecurityError):
            manager.copy_dependency(package)

        self.assertEqual(list(stage.rglob("*")), [])

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO files are unavailable")
    def test_copy_dependency_rejects_special_files_atomically(self) -> None:
        package = self.source_root / "fixture_package"
        package.mkdir()
        os.mkfifo(package / "pipe")
        manager = self.make_manager()
        stage = manager.create("special-source")

        with self.assertRaises(StagingSecurityError):
            manager.copy_dependency(package)

        self.assertEqual(list(stage.iterdir()), [])

    @unittest.skipUnless(hasattr(os, "symlink"), "symbolic links are unavailable")
    def test_copy_dependency_safely_canonicalizes_a_symlinked_ancestor(self) -> None:
        real_parent = self.source_root / "real-parent"
        real_parent.mkdir()
        requested = real_parent / "fixture_util.py"
        requested.write_text("VALUE = 1\n", encoding="utf-8")
        alias_parent = self.source_root / "alias-parent"
        alias_parent.symlink_to(real_parent, target_is_directory=True)
        manager = self.make_manager()
        stage = manager.create("canonical-source")

        copied = manager.copy_dependency(alias_parent / requested.name)

        self.assertEqual(copied, stage / requested.name)
        self.assertEqual(copied.read_bytes(), requested.read_bytes())

    def test_copy_dependency_rejects_source_metadata_changes_after_planning(
        self,
    ) -> None:
        requested = self.source_root / "fixture_util.py"
        requested.write_bytes(b"AAAA")
        manager = self.make_manager()
        stage = manager.create("changed-source")
        original_copy = manager._copy_regular_file

        def mutate_before_copy(
            source: lifecycle_module._SourceFile,
            destination: Path,
        ) -> None:
            source_stat = requested.stat()
            requested.write_bytes(b"BBBB")
            os.utime(
                requested,
                ns=(source_stat.st_atime_ns, source_stat.st_mtime_ns + 1_000_000_000),
            )
            original_copy(source, destination)

        with mock.patch.object(
            manager,
            "_copy_regular_file",
            side_effect=mutate_before_copy,
        ):
            with self.assertRaises(StagingSecurityError):
                manager.copy_dependency(requested)

        self.assertEqual(list(stage.iterdir()), [])

    @unittest.skipUnless(hasattr(os, "symlink"), "symbolic links are unavailable")
    def test_write_and_copy_reject_a_symlinked_destination_parent(self) -> None:
        requested = self.source_root / "fixture_util.py"
        requested.write_text("VALUE = 1\n", encoding="utf-8")
        external_directory = self.test_root / "external"
        external_directory.mkdir()
        manager = self.make_manager()
        stage = manager.create("symlink-destination")
        (stage / "linked-parent").symlink_to(
            external_directory, target_is_directory=True
        )

        with self.assertRaises(StagingSecurityError):
            manager.write_adapted_script("linked-parent/written.py", b"malicious")
        with self.assertRaises(StagingSecurityError):
            manager.copy_dependency(requested, "linked-parent/copied.py")

        self.assertEqual(list(external_directory.iterdir()), [])

    def test_write_enforces_byte_quota_without_leaving_a_partial_file(self) -> None:
        manager = self.make_manager(max_bytes=4)
        stage = manager.create("write-quota")

        with self.assertRaises(StagingQuotaError):
            manager.write_adapted_script("too-large.py", b"12345")

        self.assertFalse((stage / "too-large.py").exists())
        allowed = manager.write_adapted_script("allowed.py", b"1234")
        self.assertEqual(allowed.read_bytes(), b"1234")

    def test_copy_enforces_byte_quota_without_leaking_quota_or_partial_data(
        self,
    ) -> None:
        too_large = self.source_root / "too-large.dat"
        too_large.write_bytes(b"12345")
        allowed_source = self.source_root / "allowed.dat"
        allowed_source.write_bytes(b"1234")
        manager = self.make_manager(max_bytes=4)
        stage = manager.create("copy-quota")

        with self.assertRaises(StagingQuotaError):
            manager.copy_dependency(too_large)

        self.assertFalse((stage / too_large.name).exists())
        allowed = manager.copy_dependency(allowed_source)
        self.assertEqual(allowed.read_bytes(), b"1234")

    def test_directory_copy_checks_aggregate_quota_before_creating_destination(
        self,
    ) -> None:
        package = self.source_root / "fixture_package"
        package.mkdir()
        (package / "first.dat").write_bytes(b"123")
        (package / "second.dat").write_bytes(b"456")
        manager = self.make_manager(max_bytes=5)
        stage = manager.create("directory-quota")

        with self.assertRaises(StagingQuotaError):
            manager.copy_dependency(package)

        self.assertEqual(list(stage.rglob("*")), [])

    def test_directory_copy_bounds_empty_directory_inode_usage(self) -> None:
        package = self.source_root / "fixture_package"
        (package / "first").mkdir(parents=True)
        (package / "second").mkdir()
        manager = self.make_manager(max_directories=2)
        stage = manager.create("directory-count-quota")

        with self.assertRaises(StagingQuotaError):
            manager.copy_dependency(package)

        self.assertEqual(list(stage.iterdir()), [])

    def test_directory_copy_enforces_combined_destination_depth(self) -> None:
        package = self.source_root / "fixture_package"
        nested = package / "nested"
        nested.mkdir(parents=True)
        (nested / "utility.py").write_text("VALUE = 1\n", encoding="utf-8")
        manager = self.make_manager(max_depth=3)
        stage = manager.create("directory-depth-quota")

        with self.assertRaises(StagingQuotaError):
            manager.copy_dependency(package, "vendor/package")

        self.assertEqual(list(stage.iterdir()), [])

    def test_existing_workspace_depth_is_checked_before_new_writes(self) -> None:
        manager = self.make_manager(max_depth=1)
        stage = manager.create("existing-depth-quota")
        (stage / "one" / "two").mkdir(parents=True)

        with self.assertRaises(StagingQuotaError):
            manager.write_adapted_script("entrypoint.py", b"pass\n")

        self.assertFalse((stage / "entrypoint.py").exists())

    def test_byte_quota_is_cumulative_across_successful_writes(self) -> None:
        manager = self.make_manager(max_bytes=6)
        stage = manager.create("cumulative-quota")
        manager.write_adapted_script("first.py", b"1234")

        with self.assertRaises(StagingQuotaError):
            manager.write_adapted_script("second.py", b"789")

        self.assertEqual((stage / "first.py").read_bytes(), b"1234")
        self.assertFalse((stage / "second.py").exists())

    def test_existing_oversized_file_blocks_additional_staging(self) -> None:
        manager = self.make_manager(max_bytes=10, max_file_bytes=4)
        stage = manager.create("existing-file-quota")
        (stage / "external-output.dump").write_bytes(b"12345")

        with self.assertRaises(StagingQuotaError):
            manager.write_adapted_script("entrypoint.py", b"1")

        self.assertFalse((stage / "entrypoint.py").exists())

    def test_minimum_free_space_limit_is_checked_before_writing(self) -> None:
        manager = self.make_manager(max_bytes=10, min_free_bytes=3)
        stage = manager.create("free-space-quota")

        disk_usage = SimpleNamespace(total=10, used=6, free=4)
        with mock.patch.object(
            lifecycle_module.shutil, "disk_usage", return_value=disk_usage
        ):
            with self.assertRaises(StagingQuotaError):
                manager.write_adapted_script("reserve-violation.py", b"12")

        self.assertFalse((stage / "reserve-violation.py").exists())

    @unittest.skipUnless(hasattr(os, "statvfs"), "statvfs is unavailable")
    def test_free_space_reserve_accounts_for_filesystem_block_rounding(self) -> None:
        manager = self.make_manager(max_bytes=10, min_free_bytes=4096)
        stage = manager.create("block-rounded-quota")
        disk_usage = SimpleNamespace(total=16384, used=8193, free=8191)
        filesystem = SimpleNamespace(f_frsize=4096, f_bsize=4096)

        with mock.patch.object(
            lifecycle_module.shutil,
            "disk_usage",
            return_value=disk_usage,
        ), mock.patch.object(
            lifecycle_module.os,
            "statvfs",
            return_value=filesystem,
        ):
            with self.assertRaises(StagingQuotaError):
                manager.write_adapted_script("one-byte.py", b"1")

        self.assertFalse((stage / "one-byte.py").exists())

    def test_file_count_limit_rejects_the_next_file_without_residue(self) -> None:
        manager = self.make_manager(max_files=1)
        stage = manager.create("file-limit")
        manager.write_adapted_script("first.py", b"first")

        with self.assertRaises(StagingQuotaError):
            manager.write_adapted_script("second.py", b"second")

        self.assertTrue((stage / "first.py").is_file())
        self.assertFalse((stage / "second.py").exists())

    @unittest.skipUnless(hasattr(os, "symlink"), "symbolic links are unavailable")
    def test_existing_symlinks_count_toward_the_workspace_entry_limit(self) -> None:
        manager = self.make_manager(max_files=1)
        stage = manager.create("symlink-entry-limit")
        external = self.test_root / "external.txt"
        external.write_text("keep", encoding="utf-8")
        (stage / "first-link").symlink_to(external)
        (stage / "second-link").symlink_to(external)

        with self.assertRaises(StagingQuotaError):
            manager.write_adapted_script("entrypoint.py", b"pass\n")

        self.assertFalse((stage / "entrypoint.py").exists())
        self.assertEqual(external.read_text(encoding="utf-8"), "keep")

    def test_cleanup_removes_dynamic_files_directories_and_symlinks(self) -> None:
        manager = self.make_manager()
        stage = manager.create("complete-cleanup")
        manager.write_adapted_script("dynamic/entrypoint.py", b"pass\n")
        manager.write_adapted_script("geometry/result.dump", b"geometry")
        manager.write_adapted_script("objects/cache.tmp", b"temporary")

        external_sentinel = self.test_root / "must-survive.txt"
        external_sentinel.write_text("keep", encoding="utf-8")
        if hasattr(os, "symlink"):
            (stage / "external-link").symlink_to(external_sentinel)

        manager.cleanup()

        self.assertFalse(stage.exists())
        self.assertTrue(external_sentinel.is_file())
        self.assertEqual(list(self.stage_root.iterdir()), [])

        manager.cleanup()
        self.assertEqual(list(self.stage_root.iterdir()), [])

    def test_cleanup_report_records_a_transient_failure_and_retry(self) -> None:
        manager = self.make_manager(
            cleanup_attempts=3,
            cleanup_retry_seconds=0,
        )
        stage = manager.create("cleanup-retry")
        manager.write_adapted_script("entrypoint.py", b"pass\n")
        original_remove = manager._remove_workspace
        call_count = 0

        def fail_once(path: Path) -> None:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise PermissionError("transient lock")
            original_remove(path)

        with mock.patch.object(manager, "_remove_workspace", side_effect=fail_once):
            report = manager.cleanup()

        self.assertTrue(report.removed)
        self.assertEqual(report.stage_path, stage)
        self.assertEqual(report.attempts, 2)
        self.assertEqual(len(report.errors), 1)
        self.assertIn("PermissionError", report.errors[0])
        self.assertIsNone(report.error)
        self.assertEqual(manager.last_cleanup_report, report)
        self.assertFalse(stage.exists())

    def test_cleanup_does_not_sleep_when_an_error_follows_successful_removal(
        self,
    ) -> None:
        manager = self.make_manager(
            cleanup_attempts=3,
            cleanup_retry_seconds=10,
        )
        stage = manager.create("cleanup-no-delay")
        manager.write_adapted_script("entrypoint.py", b"pass\n")
        original_remove = manager._remove_workspace

        def remove_then_report_error(path: Path) -> None:
            original_remove(path)
            raise PermissionError("late transient error")

        with mock.patch.object(
            manager,
            "_remove_workspace",
            side_effect=remove_then_report_error,
        ), mock.patch.object(lifecycle_module.time, "sleep") as sleep:
            report = manager.cleanup()

        self.assertTrue(report.removed)
        self.assertEqual(report.attempts, 1)
        self.assertEqual(len(report.errors), 1)
        sleep.assert_not_called()
        self.assertFalse(stage.exists())

    def test_creation_and_cleanup_emit_workspace_lifecycle_logs(self) -> None:
        manager = self.make_manager()

        with self.assertLogs(lifecycle_module.LOGGER, level="INFO") as captured:
            stage = manager.create("logged-lifecycle")
            report = manager.cleanup()

        self.assertTrue(report.removed)
        self.assertFalse(stage.exists())
        messages = "\n".join(captured.output)
        self.assertIn("created staging workspace stage_logged-lifecycle_", messages)
        self.assertIn("removed staging workspace stage_logged-lifecycle_", messages)

    def test_cleanup_report_exposes_unremoved_residue(self) -> None:
        manager = self.make_manager(
            cleanup_attempts=2,
            cleanup_retry_seconds=0,
        )
        stage = manager.create("cleanup-residue")
        manager.write_adapted_script("entrypoint.py", b"pass\n")

        with mock.patch.object(
            manager,
            "_remove_workspace",
            side_effect=PermissionError("persistent lock"),
        ):
            report = manager.cleanup()

        self.assertFalse(report.removed)
        self.assertEqual(report.stage_path, stage)
        self.assertEqual(report.attempts, 2)
        self.assertEqual(len(report.errors), 2)
        self.assertIsInstance(report.error, StagingCleanupError)
        self.assertTrue(stage.exists())
        self.assertEqual(manager.last_cleanup_report, report)
        with self.assertRaises(StagingStateError):
            manager.write_adapted_script("late-write.py", b"unsafe")
        with self.assertRaises(StagingStateError):
            manager.create("reused-after-cleanup")

        recovery = manager.cleanup()
        self.assertTrue(recovery.removed)
        self.assertFalse(stage.exists())

    def test_cleanup_can_raise_for_unremoved_residue_on_demand(self) -> None:
        manager = self.make_manager(
            cleanup_attempts=1,
            cleanup_retry_seconds=0,
        )
        stage = manager.create("strict-cleanup")

        with mock.patch.object(
            manager,
            "_remove_workspace",
            side_effect=PermissionError("persistent lock"),
        ):
            with self.assertRaises(StagingCleanupError) as raised:
                manager.cleanup(raise_on_error=True)

        self.assertEqual(raised.exception.stage_path, stage)
        self.assertTrue(stage.exists())

    def test_successfully_cleaned_manager_rejects_further_operations(self) -> None:
        source = self.source_root / "fixture_util.py"
        source.write_text("VALUE = 1\n", encoding="utf-8")
        manager = self.make_manager()
        manager.create("one-shot")
        first_report = manager.cleanup()

        self.assertTrue(first_report.removed)
        with self.assertRaises(StagingStateError):
            _ = manager.stage_path
        with self.assertRaises(StagingStateError):
            manager.create("second-run")
        with self.assertRaises(StagingStateError):
            manager.environment({})
        with self.assertRaises(StagingStateError):
            manager.write_adapted_script("entrypoint.py", b"pass\n")
        with self.assertRaises(StagingStateError):
            manager.copy_dependency(source)

        repeated_report = manager.cleanup()
        self.assertTrue(repeated_report.removed)
        self.assertEqual(repeated_report.attempts, 0)

    def test_externally_removed_workspace_cannot_be_resurrected(self) -> None:
        manager = self.make_manager()
        stage = manager.create("externally-removed")
        stage.rmdir()

        with self.assertRaises(StagingStateError):
            manager.create("replacement")

        self.assertEqual(list(self.stage_root.iterdir()), [])
        report = manager.cleanup()
        self.assertTrue(report.removed)
        self.assertEqual(report.attempts, 0)

    def test_cleanup_before_create_is_safe_and_leaves_no_stage_root(self) -> None:
        manager = self.make_manager()

        manager.cleanup()
        manager.cleanup()

        self.assertFalse(self.stage_root.exists())

    def test_exit_handler_removes_the_complete_workspace(self) -> None:
        manager = self.make_manager()
        stage = manager.create("exit-cleanup")
        manager.write_adapted_script("geometry/result.dump", b"geometry")

        manager._cleanup_at_exit()

        self.assertFalse(stage.exists())
        self.assertEqual(list(self.stage_root.iterdir()), [])
        self.assertTrue(manager.last_cleanup_report.removed)

    @unittest.skipUnless(os.name == "posix", "read-only mode bits are required")
    def test_cleanup_removes_read_only_files_and_directories(self) -> None:
        manager = self.make_manager()
        stage = manager.create("read-only-cleanup")
        read_only_file = manager.write_adapted_script(
            "nested/read-only.py", b"pass\n"
        )
        nested_directory = read_only_file.parent
        read_only_file.chmod(0o400)
        nested_directory.chmod(0o500)
        stage.chmod(0o500)

        manager.cleanup()

        self.assertFalse(stage.exists())
        self.assertEqual(list(self.stage_root.iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "POSIX mode bits are required")
    def test_cleanup_never_chmods_the_stage_root_to_remove_a_stage(self) -> None:
        manager = self.make_manager()
        stage = manager.create("root-boundary")
        manager.write_adapted_script("entrypoint.py", b"pass\n")
        self.stage_root.chmod(0o500)
        self.addCleanup(self.stage_root.chmod, 0o700)
        expected_error = PermissionError("simulated root removal failure")
        handler = lifecycle_module._remove_error_handler(stage)

        with self.assertRaises(PermissionError) as raised:
            handler(
                os.rmdir,
                os.fspath(stage),
                (PermissionError, expected_error, None),
            )

        self.assertIs(raised.exception, expected_error)
        self.assertTrue(stage.exists())
        self.assertEqual(self.mode(self.stage_root), 0o500)

        self.stage_root.chmod(0o700)
        report = manager.cleanup()
        self.assertTrue(report.removed)
        self.assertFalse(stage.exists())

    def test_context_manager_cleans_up_after_normal_exit(self) -> None:
        with StagingManager(self.stage_root) as manager:
            children = list(self.stage_root.iterdir())
            self.assertEqual(len(children), 1)
            stage = children[0]
            manager.write_adapted_script("entrypoint.py", b"pass\n")
            self.assertTrue(stage.is_dir())

        self.assertFalse(stage.exists())
        self.assertEqual(list(self.stage_root.iterdir()), [])

    def test_context_manager_cleans_up_when_the_body_raises(self) -> None:
        class ExpectedFailure(RuntimeError):
            pass

        with self.assertRaises(ExpectedFailure):
            with StagingManager(self.stage_root) as manager:
                stage = next(self.stage_root.iterdir())
                manager.write_adapted_script("entrypoint.py", b"pass\n")
                raise ExpectedFailure("compile step failed")

        self.assertFalse(stage.exists())
        self.assertEqual(list(self.stage_root.iterdir()), [])

    def test_context_manager_does_not_mask_a_body_error_with_cleanup_failure(
        self,
    ) -> None:
        class ExpectedFailure(RuntimeError):
            pass

        manager = self.make_manager(
            cleanup_attempts=1,
            cleanup_retry_seconds=0,
            raise_on_cleanup_error=True,
        )
        with mock.patch.object(
            manager,
            "_remove_workspace",
            side_effect=PermissionError("persistent lock"),
        ):
            with self.assertRaises(ExpectedFailure):
                with manager:
                    stage = manager.stage_path
                    raise ExpectedFailure("compile step failed")

        self.assertTrue(stage.exists())


if __name__ == "__main__":  # pragma: no cover
    unittest.main()

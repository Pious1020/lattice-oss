from __future__ import annotations

import hashlib
import os
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
import recipe_library.script_store_lock as script_store_lock_module
import recipe_library.maintenance as maintenance_module
from recipe_library.database import IngestedRecipe, RecipeDatabase
from recipe_library.maintenance import (
    DEFAULT_REPORT_DETAIL_LIMIT,
    reconcile_script_store,
)
from recipe_library.script_store_lock import ScriptStoreLockError


def _recipe(description: str, source_code: str) -> IngestedRecipe:
    recipe_id = hashlib.sha256((description + source_code).encode("utf-8")).hexdigest()
    return IngestedRecipe(
        id=recipe_id,
        intent_description=description,
        tags="test",
        parameter_schema={},
        source_code=source_code,
    )


def _make_stale(path: Path, *, seconds: float = 120) -> None:
    modified_ns = time.time_ns() - int(seconds * 1_000_000_000)
    os.utime(path, ns=(modified_ns, modified_ns), follow_symlinks=False)


def test_audit_reports_exact_bytes_missing_corrupt_orphan_and_temp(tmp_path: Path) -> None:
    database_path = tmp_path / "recipes.db"
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    valid = _recipe("valid unicode", "result = 'café'\n")
    missing = _recipe("missing", "result = 2\n")
    corrupt = _recipe("corrupt", "result = 3\n")
    orphan_id = "f" * 64
    orphan_path = scripts / f"recipe_{orphan_id}.py"
    temp_path = scripts / f".recipe_{orphan_id}.py.deadbeef.tmp"
    unexpected_path = scripts / "README.txt"

    (scripts / f"recipe_{valid.id}.py").write_bytes(valid.source_code.encode("utf-8"))
    (scripts / f"recipe_{corrupt.id}.py").write_bytes(
        corrupt.source_code.encode("utf-8") + b"\n"
    )
    orphan_path.write_text("result = 4\n", encoding="utf-8")
    temp_path.write_text("partial", encoding="utf-8")
    unexpected_path.write_text("not a recipe", encoding="utf-8")

    with RecipeDatabase(database_path) as database:
        database.insert_many((valid, missing, corrupt))
        report = reconcile_script_store(database, orphan_grace_seconds=0)

    assert report.dry_run is True
    assert report.database_rows == 3
    assert report.filesystem_entries == 5
    assert report.valid_scripts == 1
    assert [issue.recipe_id for issue in report.missing] == [missing.id]
    assert [issue.recipe_id for issue in report.corrupt] == [corrupt.id]
    assert {issue.path for issue in report.orphans} == {orphan_path, unexpected_path}
    assert [issue.path for issue in report.temporary] == [temp_path]
    assert [issue.path for issue in report.prune_candidates] == [orphan_path]
    assert report.pruned == ()
    assert orphan_path.exists()
    assert dict(report.remaining_issue_counts) == {
        "missing": 1,
        "corrupt": 1,
        "orphans": 2,
        "temporary": 1,
    }
    assert report.as_dict()["healthy"] is False


def test_prune_removes_only_stale_canonical_orphans(tmp_path: Path) -> None:
    database_path = tmp_path / "recipes.db"
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    valid = _recipe("database owned", "result = 1\n")
    valid_path = scripts / f"recipe_{valid.id}.py"
    stale_path = scripts / f"recipe_{'a' * 64}.py"
    recent_path = scripts / f"recipe_{'b' * 64}.py"
    temp_path = scripts / f".recipe_{'c' * 64}.py.worker.tmp"
    malformed_path = scripts / "recipe_not-a-digest.py"
    valid_path.write_text(valid.source_code, encoding="utf-8")
    stale_path.write_text("stale", encoding="utf-8")
    recent_path.write_text("recent", encoding="utf-8")
    temp_path.write_text("temporary", encoding="utf-8")
    malformed_path.write_text("unexpected", encoding="utf-8")
    for path in (valid_path, stale_path, temp_path, malformed_path):
        _make_stale(path)

    with RecipeDatabase(database_path) as database:
        database.insert_many((valid,))
        report = reconcile_script_store(
            database,
            orphan_grace_seconds=60,
            dry_run=False,
        )

    assert report.pruned == (stale_path,)
    assert report.prune_skipped == ()
    assert not stale_path.exists()
    assert valid_path.read_text(encoding="utf-8") == valid.source_code
    assert recent_path.exists()
    assert temp_path.exists()
    assert malformed_path.exists()
    assert report.healthy is False
    assert report.remaining_issue_counts["orphans"] == 2
    assert report.remaining_issue_counts["temporary"] == 1


def test_successful_destructive_prune_is_healthy_without_erasing_audit_counts(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "recipes.db"
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    stale_paths = tuple(
        scripts / f"recipe_{character * 64}.py" for character in ("a", "b")
    )
    for path in stale_paths:
        path.write_text("stale\n", encoding="utf-8")
        _make_stale(path)

    with RecipeDatabase(database_path) as database:
        report = reconcile_script_store(
            database,
            orphan_grace_seconds=60,
            dry_run=False,
            report_detail_limit=0,
        )

    assert dict(report.counts) == {
        "missing": 0,
        "corrupt": 0,
        "orphans": 2,
        "temporary": 0,
        "prune_candidates": 2,
        "pruned": 2,
        "prune_skipped": 0,
    }
    assert report.orphans == ()
    assert report.pruned == ()
    assert dict(report.remaining_issue_counts) == {
        "missing": 0,
        "corrupt": 0,
        "orphans": 0,
        "temporary": 0,
    }
    assert report.healthy is True
    assert report.as_dict()["remaining_issue_counts"] == {
        "missing": 0,
        "corrupt": 0,
        "orphans": 0,
        "temporary": 0,
    }
    assert not any(path.exists() for path in stale_paths)


class _RecordingEmptyDatabase:
    def __init__(self, path: Path, events: list[tuple[str, str]]) -> None:
        self.path = path
        self.events = events
        self.get_counts: dict[str, int] = {}

    def initialize(self) -> None:
        return None

    def list_recipes_after(
        self,
        *,
        after_id: str | None = None,
        limit: int = 100,
        provenance: str | None = None,
    ) -> tuple[IngestedRecipe, ...]:
        return ()

    def get(self, recipe_id: str) -> IngestedRecipe | None:
        count = self.get_counts.get(recipe_id, 0) + 1
        self.get_counts[recipe_id] = count
        phase = "audit-get" if count == 1 else f"prune-get-{count - 1}"
        self.events.append((phase, recipe_id))
        return None


def test_destructive_prune_holds_one_lock_through_all_final_checks_and_unlinks(
    tmp_path: Path,
    monkeypatch,
) -> None:
    events: list[tuple[str, str]] = []
    database = _RecordingEmptyDatabase(tmp_path / "recipes.db", events)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    recipe_ids = ("a" * 64, "b" * 64)
    for recipe_id in recipe_ids:
        path = scripts / f"recipe_{recipe_id}.py"
        path.write_text("stale", encoding="utf-8")
        _make_stale(path)

    @contextmanager
    def recording_lock(database_path: str | Path, *, required: bool):
        assert Path(database_path) == database.path
        assert required is True
        events.append(("lock-enter", ""))
        try:
            yield
        finally:
            events.append(("lock-exit", ""))

    real_unlink = os.unlink

    def recording_unlink(path: str, *, dir_fd: int | None = None) -> None:
        events.append(("unlink", path))
        real_unlink(path, dir_fd=dir_fd)

    monkeypatch.setattr(maintenance_module, "script_store_lock", recording_lock)
    monkeypatch.setattr(maintenance_module.os, "unlink", recording_unlink)

    report = reconcile_script_store(
        database,
        orphan_grace_seconds=60,
        dry_run=False,
    )

    expected_events = [("audit-get", recipe_id) for recipe_id in recipe_ids]
    expected_events.append(("lock-enter", ""))
    for recipe_id in recipe_ids:
        expected_events.extend(
            (
                ("prune-get-1", recipe_id),
                ("prune-get-2", recipe_id),
                ("unlink", f"recipe_{recipe_id}.py"),
            )
        )
    expected_events.append(("lock-exit", ""))
    assert events == expected_events
    assert report.pruned == tuple(
        scripts / f"recipe_{recipe_id}.py" for recipe_id in recipe_ids
    )


def test_destructive_prune_locks_custom_script_store_parent(
    tmp_path: Path,
    monkeypatch,
) -> None:
    events: list[tuple[str, str]] = []
    database_parent = tmp_path / "database"
    database_parent.mkdir()
    database = _RecordingEmptyDatabase(database_parent / "recipes.db", events)
    store_parent = tmp_path / "custom-store"
    scripts = store_parent / "scripts"
    scripts.mkdir(parents=True)
    orphan_path = scripts / f"recipe_{'c' * 64}.py"
    orphan_path.write_text("stale", encoding="utf-8")
    _make_stale(orphan_path)
    observed_lock_keys: list[Path] = []

    @contextmanager
    def recording_lock(lock_key: str | Path, *, required: bool):
        observed_lock_keys.append(Path(lock_key))
        assert required is True
        assert script_store_lock_module.script_store_lock_path(lock_key) == (
            store_parent.resolve() / ".script-store.lock"
        )
        yield

    monkeypatch.setattr(maintenance_module, "script_store_lock", recording_lock)

    report = reconcile_script_store(
        database,
        scripts_directory=scripts,
        orphan_grace_seconds=60,
        dry_run=False,
    )

    assert observed_lock_keys == [store_parent.resolve() / database.path.name]
    assert script_store_lock_module.script_store_lock_path(database.path) != (
        store_parent.resolve() / ".script-store.lock"
    )
    assert report.pruned == (orphan_path,)
    assert not orphan_path.exists()


def test_destructive_prune_releases_lock_when_candidate_processing_raises(
    tmp_path: Path,
    monkeypatch,
) -> None:
    events: list[tuple[str, str]] = []
    database = _RecordingEmptyDatabase(tmp_path / "recipes.db", events)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    orphan_path = scripts / f"recipe_{'c' * 64}.py"
    orphan_path.write_text("stale", encoding="utf-8")
    _make_stale(orphan_path)

    @contextmanager
    def recording_lock(database_path: str | Path, *, required: bool):
        assert Path(database_path) == database.path
        assert required is True
        events.append(("lock-enter", ""))
        try:
            yield
        finally:
            events.append(("lock-exit", ""))

    def failing_prune(*args, **kwargs):
        events.append(("prune-error", ""))
        raise RuntimeError("injected prune failure")

    monkeypatch.setattr(maintenance_module, "script_store_lock", recording_lock)
    monkeypatch.setattr(maintenance_module, "_prune_one", failing_prune)

    with pytest.raises(RuntimeError, match="injected prune failure"):
        reconcile_script_store(
            database,
            orphan_grace_seconds=60,
            dry_run=False,
        )

    assert events[-3:] == [
        ("lock-enter", ""),
        ("prune-error", ""),
        ("lock-exit", ""),
    ]
    assert orphan_path.exists()


def test_dry_run_does_not_acquire_script_store_lock(
    tmp_path: Path,
    monkeypatch,
) -> None:
    events: list[tuple[str, str]] = []
    database = _RecordingEmptyDatabase(tmp_path / "recipes.db", events)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    orphan_path = scripts / f"recipe_{'d' * 64}.py"
    orphan_path.write_text("stale", encoding="utf-8")
    _make_stale(orphan_path)

    def unexpected_lock(database_path: str | Path, *, required: bool):
        raise AssertionError("dry-run audit must not acquire the mutation lock")

    monkeypatch.setattr(maintenance_module, "script_store_lock", unexpected_lock)

    report = reconcile_script_store(
        database,
        orphan_grace_seconds=60,
        dry_run=True,
    )

    assert [issue.path for issue in report.prune_candidates] == [orphan_path]
    assert report.pruned == ()
    assert orphan_path.exists()


def test_destructive_prune_fails_closed_without_platform_lock_support(
    tmp_path: Path,
    monkeypatch,
) -> None:
    events: list[tuple[str, str]] = []
    database = _RecordingEmptyDatabase(tmp_path / "recipes.db", events)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    orphan_path = scripts / f"recipe_{'e' * 64}.py"
    orphan_path.write_text("stale", encoding="utf-8")
    _make_stale(orphan_path)
    monkeypatch.setattr(script_store_lock_module, "_fcntl", None)

    with pytest.raises(ScriptStoreLockError, match="requires POSIX flock support"):
        reconcile_script_store(
            database,
            orphan_grace_seconds=60,
            dry_run=False,
        )

    assert orphan_path.exists()


class _AdvancingClockDatabase:
    def __init__(
        self,
        path: Path,
        clock: list[int],
        audit_finished_ns: int,
    ) -> None:
        self.path = path
        self.clock = clock
        self.audit_finished_ns = audit_finished_ns

    def initialize(self) -> None:
        return None

    def list_recipes_after(
        self,
        *,
        after_id: str | None = None,
        limit: int = 100,
        provenance: str | None = None,
    ) -> tuple[IngestedRecipe, ...]:
        self.clock[0] = self.audit_finished_ns
        return ()

    def get(self, recipe_id: str) -> IngestedRecipe | None:
        return None


def test_orphan_grace_is_anchored_to_directory_scan_start(
    tmp_path: Path,
    monkeypatch,
) -> None:
    scan_started_ns = 1_000_000_000_000
    audit_finished_ns = scan_started_ns + 120 * 1_000_000_000
    clock = [scan_started_ns]
    monkeypatch.setattr(maintenance_module.time, "time_ns", lambda: clock[0])
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    orphan_path = scripts / f"recipe_{'d' * 64}.py"
    orphan_path.write_text("fresh at scan start", encoding="utf-8")
    os.utime(
        orphan_path,
        ns=(scan_started_ns, scan_started_ns),
        follow_symlinks=False,
    )
    database = _AdvancingClockDatabase(
        tmp_path / "recipes.db",
        clock,
        audit_finished_ns,
    )

    report = reconcile_script_store(
        database,
        orphan_grace_seconds=60,
        dry_run=False,
    )

    assert clock[0] == audit_finished_ns
    assert [issue.path for issue in report.orphans] == [orphan_path]
    assert report.prune_candidates == ()
    assert report.pruned == ()
    assert orphan_path.exists()


class _LateClaimDatabase:
    def __init__(self, path: Path, claimed_recipe: IngestedRecipe) -> None:
        self.path = path
        self.claimed_recipe = claimed_recipe
        self.get_calls = 0

    def initialize(self) -> None:
        return None

    def list_recipes_after(
        self,
        *,
        after_id: str | None = None,
        limit: int = 100,
        provenance: str | None = None,
    ) -> tuple[IngestedRecipe, ...]:
        return ()

    def get(self, recipe_id: str) -> IngestedRecipe | None:
        if recipe_id != self.claimed_recipe.id:
            return None
        self.get_calls += 1
        return None if self.get_calls < 3 else self.claimed_recipe


def test_database_is_rechecked_immediately_before_unlink(tmp_path: Path) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    claimed = _recipe("claimed concurrently", "result = 1\n")
    claimed_path = scripts / f"recipe_{claimed.id}.py"
    claimed_path.write_text(claimed.source_code, encoding="utf-8")
    _make_stale(claimed_path)
    database = _LateClaimDatabase(tmp_path / "recipes.db", claimed)

    report = reconcile_script_store(
        database,
        orphan_grace_seconds=60,
        dry_run=False,
    )

    assert database.get_calls == 3
    assert claimed_path.exists()
    assert report.pruned == ()
    assert len(report.prune_skipped) == 1
    assert "immediately before prune" in report.prune_skipped[0].reason
    assert report.healthy is False
    assert report.remaining_issue_counts["orphans"] == 1


class _FinalLookupReplacingDatabase:
    def __init__(self, path: Path, orphan_path: Path, recipe_id: str) -> None:
        self.path = path
        self.orphan_path = orphan_path
        self.recipe_id = recipe_id
        self.get_calls = 0

    def initialize(self) -> None:
        return None

    def list_recipes_after(
        self,
        *,
        after_id: str | None = None,
        limit: int = 100,
        provenance: str | None = None,
    ) -> tuple[IngestedRecipe, ...]:
        return ()

    def get(self, recipe_id: str) -> IngestedRecipe | None:
        assert recipe_id == self.recipe_id
        self.get_calls += 1
        if self.get_calls == 3:
            replacement = self.orphan_path.with_suffix(".replacement")
            replacement.write_text("replaced during final lookup", encoding="utf-8")
            _make_stale(replacement)
            os.replace(replacement, self.orphan_path)
        return None


def test_path_replaced_during_final_database_lookup_is_never_unlinked(
    tmp_path: Path,
) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    recipe_id = "d" * 64
    orphan_path = scripts / f"recipe_{recipe_id}.py"
    orphan_path.write_text("original stale orphan", encoding="utf-8")
    _make_stale(orphan_path)
    database = _FinalLookupReplacingDatabase(
        tmp_path / "recipes.db",
        orphan_path,
        recipe_id,
    )

    report = reconcile_script_store(
        database,
        orphan_grace_seconds=60,
        dry_run=False,
    )

    assert database.get_calls == 3
    assert orphan_path.read_text(encoding="utf-8") == "replaced during final lookup"
    assert report.pruned == ()
    assert len(report.prune_skipped) == 1
    assert "changed after audit" in report.prune_skipped[0].reason


class _ReplacingDatabase:
    def __init__(self, path: Path, orphan_path: Path, recipe_id: str) -> None:
        self.path = path
        self.orphan_path = orphan_path
        self.recipe_id = recipe_id
        self.get_calls = 0

    def initialize(self) -> None:
        return None

    def list_recipes_after(
        self,
        *,
        after_id: str | None = None,
        limit: int = 100,
        provenance: str | None = None,
    ) -> tuple[IngestedRecipe, ...]:
        return ()

    def get(self, recipe_id: str) -> IngestedRecipe | None:
        assert recipe_id == self.recipe_id
        self.get_calls += 1
        replacement = self.orphan_path.with_suffix(".replacement")
        replacement.write_text("concurrently created", encoding="utf-8")
        _make_stale(replacement)
        os.replace(replacement, self.orphan_path)
        return None


def test_concurrently_replaced_orphan_is_never_unlinked(tmp_path: Path) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    recipe_id = "e" * 64
    orphan_path = scripts / f"recipe_{recipe_id}.py"
    orphan_path.write_text("original stale orphan", encoding="utf-8")
    _make_stale(orphan_path)
    database = _ReplacingDatabase(tmp_path / "recipes.db", orphan_path, recipe_id)

    report = reconcile_script_store(
        database,
        orphan_grace_seconds=60,
        dry_run=False,
    )

    assert database.get_calls == 1
    assert orphan_path.read_text(encoding="utf-8") == "concurrently created"
    assert report.pruned == ()
    assert len(report.prune_skipped) == 1
    assert "changed after audit" in report.prune_skipped[0].reason


def test_recent_and_symlink_orphans_are_not_prune_candidates(tmp_path: Path) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    recent_path = scripts / f"recipe_{'1' * 64}.py"
    symlink_path = scripts / f"recipe_{'2' * 64}.py"
    recent_path.write_text("recent", encoding="utf-8")
    symlink_path.symlink_to(recent_path.name)
    database = _LateClaimDatabase(
        tmp_path / "recipes.db",
        _recipe("unused", "result = 3\n"),
    )

    report = reconcile_script_store(
        database,
        orphan_grace_seconds=60,
        dry_run=False,
    )

    assert report.prune_candidates == ()
    assert recent_path.exists()
    assert symlink_path.is_symlink()
    assert database.get_calls == 0
    assert report.healthy is False
    assert report.remaining_issue_counts["orphans"] == 2


class _InsertBeforeCursorDatabase:
    """Insert a row behind the cursor during paging, as concurrent ingestion can."""

    def __init__(
        self,
        path: Path,
        initial_recipes: tuple[IngestedRecipe, ...],
        late_recipe: IngestedRecipe,
    ) -> None:
        self.path = path
        self.recipes = list(initial_recipes)
        self.late_recipe = late_recipe
        self.page_calls = 0

    def initialize(self) -> None:
        return None

    def _insert_on_second_page(self) -> None:
        self.page_calls += 1
        if self.page_calls == 2:
            self.recipes.append(self.late_recipe)

    def list_recipes_after(
        self,
        *,
        after_id: str | None = None,
        limit: int = 100,
        provenance: str | None = None,
    ) -> tuple[IngestedRecipe, ...]:
        self._insert_on_second_page()
        eligible = sorted(
            (recipe for recipe in self.recipes if after_id is None or recipe.id > after_id),
            key=lambda recipe: recipe.id,
        )
        return tuple(eligible[:limit])

    def list_recipes(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        provenance: str | None = None,
    ) -> tuple[IngestedRecipe, ...]:
        """Model the old OFFSET traversal so this test regresses that behavior."""

        self._insert_on_second_page()
        ordered = sorted(self.recipes, key=lambda recipe: recipe.id)
        return tuple(ordered[offset : offset + limit])

    def get(self, recipe_id: str) -> IngestedRecipe | None:
        return next((recipe for recipe in self.recipes if recipe.id == recipe_id), None)


def test_concurrent_insert_behind_cursor_is_not_reported_as_orphan(tmp_path: Path) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    recipes = tuple(
        _recipe(f"concurrent recipe {index}", f"result = {index}\n")
        for index in range(4)
    )
    late_recipe = min(recipes, key=lambda recipe: recipe.id)
    initial_recipes = tuple(recipe for recipe in recipes if recipe.id != late_recipe.id)
    database = _InsertBeforeCursorDatabase(
        tmp_path / "recipes.db",
        initial_recipes,
        late_recipe,
    )
    for recipe in recipes:
        (scripts / f"recipe_{recipe.id}.py").write_text(
            recipe.source_code,
            encoding="utf-8",
        )

    report = reconcile_script_store(
        database,
        database_page_size=1,
        orphan_grace_seconds=0,
    )

    assert database.page_calls >= 2
    assert report.database_rows == len(recipes)
    assert report.valid_scripts == len(recipes)
    assert report.missing == ()
    assert report.corrupt == ()
    assert report.orphans == ()


class _RowAndScriptAfterScanDatabase:
    def __init__(
        self,
        path: Path,
        scripts: Path,
        recipe: IngestedRecipe,
    ) -> None:
        self.path = path
        self.scripts = scripts
        self.recipe = recipe
        self.returned = False

    def initialize(self) -> None:
        return None

    def list_recipes_after(
        self,
        *,
        after_id: str | None = None,
        limit: int = 100,
        provenance: str | None = None,
    ) -> tuple[IngestedRecipe, ...]:
        if self.returned:
            return ()
        self.returned = True
        (self.scripts / f"recipe_{self.recipe.id}.py").write_text(
            self.recipe.source_code,
            encoding="utf-8",
        )
        return (self.recipe,)

    def get(self, recipe_id: str) -> IngestedRecipe | None:
        return self.recipe if recipe_id == self.recipe.id else None


def test_row_and_script_created_after_scan_are_validated_not_reported_missing(
    tmp_path: Path,
) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    recipe = _recipe("late snapshot", "late_value = 7\n")
    database = _RowAndScriptAfterScanDatabase(
        tmp_path / "recipes.db",
        scripts,
        recipe,
    )

    report = reconcile_script_store(database)

    assert report.database_rows == 1
    assert report.valid_scripts == 1
    assert report.missing == ()
    assert report.corrupt == ()
    assert report.orphans == ()


def test_report_detail_limit_preserves_exact_multi_category_counts(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "recipes.db"
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    missing = tuple(
        _recipe(f"missing {index}", f"missing = {index}\n") for index in range(2)
    )
    corrupt = tuple(
        _recipe(f"corrupt {index}", f"corrupt = {index}\n") for index in range(2)
    )
    for recipe in corrupt:
        (scripts / f"recipe_{recipe.id}.py").write_text(
            recipe.source_code + "# changed\n",
            encoding="utf-8",
        )
    canonical_orphan_paths = tuple(
        scripts / f"recipe_{character * 64}.py" for character in ("a", "b", "c")
    )
    for path in canonical_orphan_paths:
        path.write_text("orphan\n", encoding="utf-8")
    unexpected_path = scripts / "zz-unexpected.txt"
    unexpected_path.write_text("unexpected\n", encoding="utf-8")
    temporary_paths = tuple(
        scripts / f".recipe_{character * 64}.py.worker.tmp"
        for character in ("d", "e")
    )
    for path in temporary_paths:
        path.write_text("temporary\n", encoding="utf-8")

    with RecipeDatabase(database_path) as database:
        database.insert_many((*missing, *corrupt))
        limited = reconcile_script_store(
            database,
            orphan_grace_seconds=0,
            report_detail_limit=1,
        )
        summary_only = reconcile_script_store(
            database,
            orphan_grace_seconds=0,
            report_detail_limit=0,
        )
        full = reconcile_script_store(
            database,
            orphan_grace_seconds=0,
            report_detail_limit=None,
        )

    expected_counts = {
        "missing": 2,
        "corrupt": 2,
        "orphans": 4,
        "temporary": 2,
        "prune_candidates": 3,
        "pruned": 0,
        "prune_skipped": 0,
    }
    assert dict(limited.counts) == expected_counts
    assert limited.report_detail_limit == 1
    assert limited.details_truncated is True
    assert limited.healthy is False
    assert [issue.recipe_id for issue in limited.missing] == [
        min(recipe.id for recipe in missing)
    ]
    assert [issue.recipe_id for issue in limited.corrupt] == [
        min(recipe.id for recipe in corrupt)
    ]
    assert [issue.path for issue in limited.orphans] == [canonical_orphan_paths[0]]
    assert [issue.path for issue in limited.temporary] == [temporary_paths[0]]
    assert [issue.path for issue in limited.prune_candidates] == [
        canonical_orphan_paths[0]
    ]
    assert dict(limited.omitted) == {
        "missing": 1,
        "corrupt": 1,
        "orphans": 3,
        "temporary": 1,
        "prune_candidates": 2,
        "pruned": 0,
        "prune_skipped": 0,
    }
    serialized = limited.as_dict()
    assert serialized["counts"] == expected_counts
    assert serialized["omitted"] == dict(limited.omitted)
    assert serialized["details_truncated"] is True
    assert serialized["report_detail_limit"] == 1

    assert summary_only.counts == limited.counts
    assert summary_only.report_detail_limit == 0
    assert summary_only.details_truncated is True
    assert summary_only.healthy is False
    assert all(
        not getattr(summary_only, name)
        for name in (
            "missing",
            "corrupt",
            "orphans",
            "temporary",
            "prune_candidates",
            "pruned",
            "prune_skipped",
        )
    )

    assert full.counts == limited.counts
    assert full.report_detail_limit is None
    assert full.details_truncated is False
    assert all(value == 0 for value in full.omitted.values())
    assert len(full.missing) == 2
    assert len(full.corrupt) == 2
    assert len(full.orphans) == 4
    assert len(full.temporary) == 2
    assert len(full.prune_candidates) == 3


def test_destructive_prune_processes_every_candidate_beyond_report_limit(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "recipes.db"
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    stale_paths = tuple(
        scripts / f"recipe_{character * 64}.py"
        for character in ("a", "b", "c", "d")
    )
    for path in stale_paths:
        path.write_text("stale\n", encoding="utf-8")
        _make_stale(path)

    with RecipeDatabase(database_path) as database:
        report = reconcile_script_store(
            database,
            orphan_grace_seconds=60,
            dry_run=False,
            report_detail_limit=1,
        )

    assert report.counts["orphans"] == 4
    assert report.counts["prune_candidates"] == 4
    assert report.counts["pruned"] == 4
    assert report.orphans[0].path == stale_paths[0]
    assert report.prune_candidates[0].path == stale_paths[0]
    assert report.pruned == (stale_paths[0],)
    assert report.omitted["pruned"] == 3
    assert report.healthy is True
    assert report.remaining_issue_counts["orphans"] == 0
    assert not any(path.exists() for path in stale_paths)


def test_destructive_summary_only_prune_streams_candidates_without_work_list(
    tmp_path: Path,
    monkeypatch,
) -> None:
    database_path = tmp_path / "recipes.db"
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    recipe_ids = tuple(character * 64 for character in ("a", "b", "c", "d"))
    for recipe_id in recipe_ids:
        path = scripts / f"recipe_{recipe_id}.py"
        path.write_text("stale\n", encoding="utf-8")
        _make_stale(path)

    events: list[tuple[str, str]] = []
    real_is_stale = maintenance_module._is_stale
    real_prune_one = maintenance_module._prune_one

    def recording_is_stale(entry, *, now_ns: int, grace_ns: int) -> bool:
        events.append(("candidate", entry.name))
        return real_is_stale(entry, now_ns=now_ns, grace_ns=grace_ns)

    def recording_prune_one(
        database,
        directory_descriptor: int,
        entry,
        *,
        recipe_id: str,
        now_ns: int,
        grace_ns: int,
    ) -> str | None:
        events.append(("prune", entry.name))
        return real_prune_one(
            database,
            directory_descriptor,
            entry,
            recipe_id=recipe_id,
            now_ns=now_ns,
            grace_ns=grace_ns,
        )

    monkeypatch.setattr(maintenance_module, "_is_stale", recording_is_stale)
    monkeypatch.setattr(maintenance_module, "_prune_one", recording_prune_one)

    with RecipeDatabase(database_path) as database:
        report = reconcile_script_store(
            database,
            orphan_grace_seconds=60,
            dry_run=False,
            report_detail_limit=0,
        )

    expected_events = []
    for recipe_id in recipe_ids:
        name = f"recipe_{recipe_id}.py"
        expected_events.extend((("candidate", name), ("prune", name)))
    assert events == expected_events
    assert report.counts["prune_candidates"] == len(recipe_ids)
    assert report.counts["pruned"] == len(recipe_ids)
    assert report.prune_candidates == ()
    assert report.pruned == ()
    assert report.omitted["prune_candidates"] == len(recipe_ids)
    assert report.omitted["pruned"] == len(recipe_ids)
    assert report.healthy is True
    assert report.remaining_issue_counts["orphans"] == 0
    assert not tuple(scripts.iterdir())


@pytest.mark.parametrize("invalid_limit", [-1, True, 1.5, "1"])
def test_report_detail_limit_rejects_invalid_values(
    tmp_path: Path,
    invalid_limit: object,
) -> None:
    with pytest.raises(
        ValueError,
        match="report_detail_limit must be a non-negative integer or None",
    ):
        reconcile_script_store(
            tmp_path / "recipes.db",
            report_detail_limit=invalid_limit,  # type: ignore[arg-type]
        )


def test_default_report_detail_limit_is_bounded() -> None:
    assert DEFAULT_REPORT_DETAIL_LIMIT == 1_000

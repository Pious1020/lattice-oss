from __future__ import annotations

import json
from pathlib import Path

import pytest

from recipe_library import cli


class _Result:
    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload

    def as_dict(self) -> dict[str, object]:
        return dict(self.payload)


def test_db_benchmark_forwards_operator_limits_and_emits_json(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_benchmark(**kwargs: object) -> _Result:
        calls.append(kwargs)
        return _Result(
            {
                "rows": kwargs["rows"],
                "chunk_size": kwargs["chunk_size"],
                "database_retained": True,
                "final_row_count": kwargs["rows"],
            }
        )

    monkeypatch.setattr(cli, "run_benchmark", fake_benchmark)
    database_path = tmp_path / "benchmark.db"

    status = cli.main(
        [
            "db-benchmark",
            "--rows",
            "17",
            "--chunk-size",
            "4",
            "--database",
            str(database_path),
        ]
    )

    assert status == 0
    assert calls == [
        {"rows": 17, "chunk_size": 4, "database_path": database_path}
    ]
    assert json.loads(capsys.readouterr().out) == {
        "chunk_size": 4,
        "database_retained": True,
        "final_row_count": 17,
        "rows": 17,
        "status": "ok",
    }


@pytest.mark.parametrize(
    ("prune_argument", "expected_dry_run"),
    [([], True), (["--prune"], False)],
)
def test_scripts_audit_is_dry_run_unless_prune_is_explicit(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    prune_argument: list[str],
    expected_dry_run: bool,
) -> None:
    calls: list[tuple[Path, dict[str, object]]] = []

    def fake_reconcile(database: Path, **kwargs: object) -> _Result:
        calls.append((database, kwargs))
        return _Result(
            {
                "database_path": str(database),
                "dry_run": kwargs["dry_run"],
                "healthy": False,
                "pruned": [] if kwargs["dry_run"] else ["stale.py"],
            }
        )

    monkeypatch.setattr(cli, "reconcile_script_store", fake_reconcile)
    database_path = tmp_path / "recipes.db"
    scripts_directory = tmp_path / "scripts"
    arguments = [
        "scripts-audit",
        "--database",
        str(database_path),
        "--scripts-directory",
        str(scripts_directory),
        "--orphan-grace-seconds",
        "12.5",
        "--database-page-size",
        "19",
        *prune_argument,
    ]

    assert cli.main(arguments) == 0

    assert calls == [
        (
            database_path,
            {
                "scripts_directory": scripts_directory,
                "orphan_grace_seconds": 12.5,
                "dry_run": expected_dry_run,
                "database_page_size": 19,
            },
        )
    ]
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["dry_run"] is expected_dry_run


def test_operator_command_errors_are_machine_readable(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail_benchmark(**_: object) -> _Result:
        raise ValueError("rows must be a positive integer")

    monkeypatch.setattr(cli, "run_benchmark", fail_benchmark)

    assert cli.main(["db-benchmark", "--rows", "0"]) == 2
    assert json.loads(capsys.readouterr().out) == {
        "command": "db-benchmark",
        "error": "ValueError",
        "message": "rows must be a positive integer",
        "status": "error",
    }

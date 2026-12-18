from __future__ import annotations

import ast
import hashlib
import json
import shutil
from pathlib import Path

from cad_runner.source_policy import validate_source

from recipe_library.corpus.normalizer import (
    ALLOWED_LICENSES,
    CORPUS_ROOT,
    SOURCE_ORDER,
    build_corpus,
    ingest_corpus,
    load_recipe_records,
)
from recipe_library.db.repository import SQLiteRecipeRepository


def _json(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))


def _normalized_metadata(root: Path = CORPUS_ROOT) -> tuple[Path, ...]:
    return tuple(sorted((root / "normalized").glob("*/*.json")))


def test_committed_build_exceeds_target_and_reports_honest_yield() -> None:
    report = _json(CORPUS_ROOT / "BUILD_REPORT.json")

    assert report["attempted_recipes"] == 180
    assert report["normalized_recipes"] == 178
    assert report["normalized_recipes"] >= 150
    assert report["quarantined_recipes"] == 2
    assert report["yield_rate"] == 0.988889
    assert report["raw_files"] == 50
    assert report["raw_files_with_normalized_output"] == 48
    assert report["raw_files_quarantined"] == 2
    assert tuple(report["source_counts"]) == tuple(sorted(SOURCE_ORDER))


def test_provenance_is_complete_pinned_and_license_verified() -> None:
    for source in SOURCE_ORDER:
        source_root = CORPUS_ROOT / "raw" / source
        provenance = _json(source_root / "PROVENANCE.json")

        assert set(provenance) == {
            "upstream_url",
            "commit",
            "license_spdx",
            "retrieval_date",
            "license_file",
            "license_sha256",
            "files",
        }
        assert provenance["upstream_url"].startswith("https://github.com/")
        assert len(provenance["commit"]) == 40
        int(provenance["commit"], 16)
        assert provenance["license_spdx"] in ALLOWED_LICENSES
        assert provenance["retrieval_date"] == "2026-07-14"

        license_path = source_root / provenance["license_file"]
        license_bytes = license_path.read_bytes()
        assert hashlib.sha256(license_bytes).hexdigest() == provenance["license_sha256"]
        license_text = license_bytes.decode("utf-8")
        if provenance["license_spdx"] == "Apache-2.0":
            assert "Apache License" in license_text
        else:
            assert "MIT License" in license_text

        actual = {
            path.relative_to(source_root).as_posix()
            for path in source_root.rglob("*.py")
        }
        assert set(provenance["files"]) == actual
        for relative, digest in provenance["files"].items():
            payload = (source_root / relative).read_bytes()
            assert hashlib.sha256(payload).hexdigest() == digest

    # These sources were conditional on inspecting their own LICENSE files.
    assert _json(CORPUS_ROOT / "raw/cq_gears/PROVENANCE.json")["license_spdx"] == (
        "Apache-2.0"
    )
    assert _json(CORPUS_ROOT / "raw/build123d/PROVENANCE.json")[
        "license_spdx"
    ] == "Apache-2.0"


def test_every_normalized_recipe_has_exact_grammar_schema_tags_and_policy() -> None:
    metadata_paths = _normalized_metadata()
    assert len(metadata_paths) == 178

    for metadata_path in metadata_paths:
        metadata = _json(metadata_path)
        source_path = metadata_path.with_suffix(".py")
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source)

        validate_source(source, policy="untrusted_recipe")
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
        assert len(functions) == 1
        build = functions[0]
        assert build.name == "build"
        assert [argument.arg for argument in build.args.args] == ["params"]
        assert not build.args.defaults
        assert not build.args.kwonlyargs
        assert not build.args.posonlyargs
        assert build.args.vararg is None
        assert build.args.kwarg is None
        assert not any(
            isinstance(node, (ast.Assign, ast.AnnAssign)) for node in tree.body
        )

        observed_defaults: dict[str, object] = {}
        for node in ast.walk(build):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Name):
                assert node.func.id != "show_object"
            if isinstance(node.func, ast.Attribute):
                assert not node.func.attr.casefold().startswith("export")
                if (
                    isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "params"
                    and node.func.attr == "get"
                ):
                    observed_defaults[ast.literal_eval(node.args[0])] = ast.literal_eval(
                        node.args[1]
                    )

        schemas = metadata["parameters"]
        assert schemas
        expected_defaults = {item["key"]: item["default"] for item in schemas}
        assert observed_defaults == expected_defaults
        for item in schemas:
            assert item["required"] is False
            assert item["minimum"] <= item["default"] <= item["maximum"]
            if item["kind"] == "integer":
                assert all(
                    type(item[key]) is int
                    for key in ("minimum", "default", "maximum")
                )
        assert metadata["capability_tags"]
        assert metadata["static_admission"] == {
            "source_policy": "untrusted_recipe",
            "status": "policy_validated",
        }
        assert metadata["canonical_admission_status"] == "quarantined"
        assert hashlib.sha256(source.encode()).hexdigest() == metadata[
            "normalized_sha256"
        ]


def test_every_vendored_script_is_normalized_or_has_a_reason() -> None:
    vendored: set[tuple[str, str]] = set()
    for source in SOURCE_ORDER:
        provenance = _json(CORPUS_ROOT / "raw" / source / "PROVENANCE.json")
        vendored.update((source, relative) for relative in provenance["files"])

    normalized = {
        (metadata["source_name"], metadata["raw_path"])
        for metadata in map(_json, _normalized_metadata())
    }
    quarantined: set[tuple[str, str]] = set()
    reason_paths = tuple(sorted((CORPUS_ROOT / "quarantine").glob("*/*.reason.json")))
    assert len(reason_paths) == 2
    for reason_path in reason_paths:
        reason = _json(reason_path)
        assert reason["reason_code"]
        assert reason["reason"]
        quarantined.add((reason["source_name"], reason["raw_path"]))

    assert vendored == normalized | quarantined
    assert normalized.isdisjoint(quarantined)


def test_build_is_reproducible_from_vendored_input(tmp_path: Path) -> None:
    root = tmp_path / "corpus"
    shutil.copytree(CORPUS_ROOT / "raw", root / "raw")

    report = build_corpus(root)

    assert report.normalized_recipes == 178
    assert report.quarantined_recipes == 2
    committed = {
        path.relative_to(CORPUS_ROOT / "normalized").as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in (CORPUS_ROOT / "normalized").rglob("*")
        if path.is_file()
    }
    rebuilt = {
        path.relative_to(root / "normalized").as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in (root / "normalized").rglob("*")
        if path.is_file()
    }
    assert rebuilt == committed


def test_canonical_ingest_records_license_and_provenance_without_admitting(
    tmp_path: Path,
) -> None:
    database = tmp_path / "recipes.db"

    assert ingest_corpus(database) == {"inserted": 178, "existing": 0}
    assert ingest_corpus(database) == {"inserted": 0, "existing": 178}

    records = load_recipe_records()
    assert len(records) == 178
    assert {record.license.license_id for record in records} == ALLOWED_LICENSES
    assert all(record.license.approval_status == "approved" for record in records)
    assert all(record.license.redistribution == "allowed" for record in records)
    assert all(record.provenance.source_ref.startswith("https://github.com/") for record in records)
    assert all(record.admission_status == "quarantined" for record in records)

    with SQLiteRecipeRepository(database) as repository:
        stored = repository.list()
    assert stored == tuple(sorted(records, key=lambda record: record.recipe_id))


def test_license_blocked_datasets_are_absent() -> None:
    paths = "\n".join(
        path.relative_to(CORPUS_ROOT).as_posix()
        for path in CORPUS_ROOT.rglob("*")
        if path.is_file()
    ).casefold()
    assert "text-to-cadquery" not in paths
    assert "fusion 360 gallery" not in paths
    assert "fusion360gallery" not in paths

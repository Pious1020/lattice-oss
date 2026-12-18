from __future__ import annotations

import ast
import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from cad_runner.runner import CadResult
from cad_runner.source_policy import validate_source as validate_cad_source
from recipe_library import cli, ingest as ingest_module
from recipe_library.ast_extract import extract_parameter_schema
from recipe_library.database import (
    AttestationContractConflict,
    IngestionAttestation,
    IngestedRecipe,
    InsertResult,
    RecipeDatabase,
    _canonicalize_tags,
)
from recipe_library.ingest import (
    CURRENT_VALIDATOR_ATTESTATION,
    CURRENT_VALIDATOR_CONTRACT_VERSION,
    MAX_AST_DEPTH,
    MAX_AST_NODES,
    MAX_JSONL_ROW_BYTES,
    MAX_REJECTION_REASON_BYTES,
    MAX_REPORTED_REJECTIONS_HARD,
    MAX_SOURCE_BYTES,
    DatasetRow,
    DatasetRowError,
    IngestionReport,
    IngestionStats,
    RejectedRow,
    ScriptPersistenceError,
    chunked,
    ingest_dataset,
    iter_dataset_events,
    iter_dataset_rows,
    normalize_source_code,
    parse_dataset_row,
)
from recipe_library.validation import CadQueryValidator


def _build_script(marker: str = "ok") -> str:
    return f"def build(params):\n    return {marker!r}\n"


def _write_jsonl(path: Path, rows: list[object]) -> None:
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )


def _ingested_recipe(
    description: str = "Immutable script",
    source_code: str | None = None,
) -> IngestedRecipe:
    source_code = source_code or _build_script()
    recipe_id = hashlib.sha256((description + source_code).encode("utf-8")).hexdigest()
    return IngestedRecipe(
        id=recipe_id,
        intent_description=description,
        tags="immutable,script",
        parameter_schema={},
        source_code=source_code,
    )


def test_current_attestation_names_screening_policy_and_proof_contract_versions() -> None:
    assert "CadQueryValidator/v" in CURRENT_VALIDATOR_ATTESTATION
    assert "untrusted_recipe-screen/v" in CURRENT_VALIDATOR_ATTESTATION
    assert "cad-verification/2-required" in CURRENT_VALIDATOR_ATTESTATION


def test_parse_row_strips_fence_wraps_result_and_hashes_normalized_content() -> None:
    row = parse_dataset_row(
        {
            "prompt": "  Make a mounting plate  ",
            "completion": "```python\nimport cadquery as cq\nresult = cq.Workplane('XY')\n```",
        },
        7,
    )

    assert row.line_number == 7
    assert row.intent_description == "Make a mounting plate"
    assert "        return result\n" in row.source_code
    assert row.source_code.endswith("    return _dataset_entry(params)\n")
    tree = ast.parse(row.source_code)
    assert [type(statement).__name__ for statement in tree.body] == [
        "Import",
        "FunctionDef",
    ]
    assert row.analysis_source_code is not None
    assert "result = cq.Workplane" in row.analysis_source_code
    assert "```" not in row.source_code
    expected = hashlib.sha256(
        (row.intent_description + row.source_code).encode("utf-8")
    ).hexdigest()
    assert row.id == expected
    assert row.tags == ("mounting", "plate")


def test_parse_row_preserves_existing_build_and_accepts_conversation_shape() -> None:
    source = _build_script()
    row = parse_dataset_row(
        {
            "messages": [
                {"role": "system", "content": "Write CadQuery."},
                {"role": "user", "content": "Make a box"},
                {"role": "assistant", "content": source},
            ],
            "tags": ["Box", "simple"],
        },
        1,
    )

    assert row.intent_description == "Make a box"
    assert row.analysis_source_code == source.strip()
    assert row.source_code != source
    namespace: dict[str, object] = {}
    exec(row.source_code, namespace)
    assert namespace["build"]({}) == "ok"
    assert row.tags == ("box", "simple")


def test_conversation_rejects_trailing_unmatched_user_after_completed_pair() -> None:
    with pytest.raises(DatasetRowError, match="unmatched user"):
        parse_dataset_row(
            {
                "messages": [
                    {"role": "user", "content": "Make part A"},
                    {"role": "assistant", "content": _build_script("a")},
                    {"role": "user", "content": "Make part B"},
                ]
            },
            1,
        )


def test_conversation_selects_latest_completed_user_assistant_pair() -> None:
    latest_source = _build_script("b")

    row = parse_dataset_row(
        {
            "messages": [
                {"role": "system", "content": "Write CadQuery."},
                {"role": "user", "content": "Make part A"},
                {"role": "assistant", "content": _build_script("a")},
                {"role": "system", "content": "   "},
                {"role": "user", "content": "Make part B"},
                {"role": "assistant", "content": latest_source},
            ]
        },
        2,
    )

    assert row.intent_description == "Make part B"
    assert row.analysis_source_code == latest_source.strip()
    assert "return 'b'" in row.source_code


def test_conversation_rejects_nonblank_assistant_without_pending_user() -> None:
    with pytest.raises(DatasetRowError, match="assistant content has no pending user"):
        parse_dataset_row(
            {
                "messages": [
                    {"role": "assistant", "content": _build_script()},
                    {"role": "user", "content": "Too late"},
                ]
            },
            3,
        )


def test_conversation_user_user_assistant_pairs_nearest_user() -> None:
    source = _build_script("nearest")

    row = parse_dataset_row(
        {
            "messages": [
                {"role": "user", "content": "Superseded user"},
                {"role": "user", "content": "Nearest user"},
                {"role": "assistant", "content": source},
            ]
        },
        4,
    )

    assert row.intent_description == "Nearest user"
    assert row.analysis_source_code == source.strip()


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        ({"prompt": "Make a box"}, "missing source code field"),
        (
            {"prompt": "one", "description": "two", "code": _build_script()},
            "ambiguous description fields",
        ),
        ({"prompt": "Make a box", "code": "value = 1"}, "source must define build"),
        (
            {"prompt": "Make a box", "code": "```javascript\nresult = 1\n```"},
            "unsupported Markdown",
        ),
    ],
)
def test_parse_row_fails_closed_for_missing_ambiguous_or_unrunnable_rows(
    row: object, reason: str
) -> None:
    with pytest.raises(DatasetRowError, match=reason):
        parse_dataset_row(row, 3)


def test_normalization_leaves_syntax_errors_for_ast_rejection() -> None:
    source = "def build(:\n    pass"
    assert normalize_source_code(source, 1) == source


@pytest.mark.parametrize(
    "source",
    [
        "return 1\nresult = 2",
        "width = 2\ndef helper():\n    nonlocal width\n    return width\nresult = width",
    ],
)
def test_normalization_does_not_rescue_invalid_module_scope(source: str) -> None:
    with pytest.raises(DatasetRowError, match="source does not compile"):
        normalize_source_code(source, 1)


def test_normalization_ast_rejects_source_over_byte_limit() -> None:
    source = "def build(params):\n    return 1\n#" + ("x" * MAX_SOURCE_BYTES)

    with pytest.raises(DatasetRowError, match=rf"exceeds {MAX_SOURCE_BYTES} encoded bytes"):
        normalize_source_code(source, 1)


def test_normalization_rejects_post_unparse_byte_expansion() -> None:
    newline_count = (MAX_SOURCE_BYTES // 2) + 100
    source = (
        'def build(params):\n    value = """'
        + ("\n" * newline_count)
        + '"""\n    return value\n'
    )

    assert len(source.encode("utf-8")) < MAX_SOURCE_BYTES
    assert len(ast.unparse(ast.parse(source)).encode("utf-8")) > MAX_SOURCE_BYTES
    with pytest.raises(
        DatasetRowError,
        match=rf"normalized source code exceeds {MAX_SOURCE_BYTES} encoded bytes",
    ):
        normalize_source_code(source, 1)


def test_normalization_ast_rejects_excessive_node_count() -> None:
    # Each assignment contributes at least Assign, Name, Store, and Constant nodes.
    assignment_count = (MAX_AST_NODES // 4) + 100
    source = (
        "def build(params):\n"
        + ("    value = 1\n" * assignment_count)
        + "    return value\n"
    )
    assert len(source.encode("utf-8")) < MAX_SOURCE_BYTES

    with pytest.raises(DatasetRowError, match=rf"node count \({MAX_AST_NODES}\)"):
        normalize_source_code(source, 2)


def test_normalization_ast_rejects_excessive_depth() -> None:
    source = "def build(params):\n    return " + ("-" * (MAX_AST_DEPTH + 10)) + "1\n"

    with pytest.raises(DatasetRowError, match=rf"maximum depth \({MAX_AST_DEPTH}\)"):
        normalize_source_code(source, 3)


@pytest.mark.parametrize(
    ("operation", "failure_type"),
    [
        ("parse", MemoryError),
        ("parse", RecursionError),
        ("parse", OverflowError),
        ("parse", ValueError),
        ("unparse", MemoryError),
        ("unparse", RecursionError),
        ("unparse", OverflowError),
        ("unparse", ValueError),
    ],
)
def test_normalization_ast_resource_failures_become_row_errors(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    failure_type: type[BaseException],
) -> None:
    def fail(*args: object, **kwargs: object) -> object:
        del args, kwargs
        raise failure_type("forced AST resource failure")

    monkeypatch.setattr(ingest_module.ast, operation, fail)

    with pytest.raises(DatasetRowError, match="source AST .* exceeded resource limits"):
        normalize_source_code(_build_script(), 4)


def test_normalization_ast_does_not_swallow_unrelated_runtime_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: object, **kwargs: object) -> object:
        del args, kwargs
        raise RuntimeError("unexpected implementation failure")

    monkeypatch.setattr(ingest_module.ast, "parse", fail)

    with pytest.raises(RuntimeError, match="unexpected implementation failure"):
        normalize_source_code(_build_script(), 5)


def test_normalization_adapts_legacy_build_signatures_to_build_params() -> None:
    no_arguments = normalize_source_code("def build():\n    return 'shape'", 1)
    assert "def build(params):" in no_arguments
    assert "_dataset_build" not in no_arguments
    validate_cad_source(no_arguments, policy="trusted_codegen")

    defaulted = normalize_source_code(
        "def build(width=10, *, height=20):\n    return (width, height)",
        1,
    )
    assert "def build(params):" in defaulted
    assert ".get('width', 10)" in defaulted
    assert ".get('height', 20)" in defaulted
    validate_cad_source(defaulted, policy="trusted_codegen")
    namespace: dict[str, object] = {}
    exec(defaulted, namespace)
    assert namespace["build"]({}) == (10, 20)
    assert namespace["build"]({"width": 4}) == (4, 20)

    with pytest.raises(DatasetRowError, match="required parameters"):
        normalize_source_code("def build(width):\n    return width", 1)


def test_normalization_nests_helpers_with_moved_state_and_rejects_ambiguous_results() -> None:
    normalized = normalize_source_code(
        """
import cadquery as cq

def make_box(width):
    return cq.Workplane("XY").box(width, 2, 3)

width = 4
result = make_box(width)
""",
        1,
    )

    tree = ast.parse(normalized)
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    assert [function.name for function in functions] == ["build"]
    entry = functions[0].body[0]
    assert isinstance(entry, ast.FunctionDef)
    assert entry.name == "_dataset_entry"
    nested = [node.name for node in entry.body if isinstance(node, ast.FunctionDef)]
    assert nested == ["make_box"]
    validate_cad_source(normalized, policy="trusted_codegen")

    with pytest.raises(DatasetRowError, match="multiple result variables"):
        normalize_source_code("result = 1\nshape = 2", 2)


def test_normalized_raw_helpers_and_classes_close_over_runtime_module_state() -> None:
    normalized = normalize_source_code(
        """
scale = 2
offset = 1

def transform(value):
    return value * scale + offset

class PartMath:
    def apply(self, value):
        return transform(value)

result = PartMath().apply(3)
""",
        1,
    )

    namespace: dict[str, object] = {}
    exec(normalized, namespace)

    assert namespace["build"]({}) == 7
    assert namespace["build"]({"scale": 4, "offset": 2}) == 14
    assert [name for name in namespace if not name.startswith("__")] == ["build"]
    validate_cad_source(normalized, policy="trusted_codegen")


def test_normalization_uses_collision_free_dataset_entry_bindings() -> None:
    normalized = normalize_source_code(
        "_dataset_entry = 2\n_dataset_params = 3\nresult = _dataset_entry + _dataset_params",
        1,
    )
    tree = ast.parse(normalized)
    outer = next(node for node in tree.body if isinstance(node, ast.FunctionDef))
    entry = outer.body[0]

    assert isinstance(entry, ast.FunctionDef)
    assert entry.name == "_dataset_entry_1"
    assert entry.args.args[0].arg == "_dataset_params_1"
    namespace: dict[str, object] = {}
    exec(normalized, namespace)
    assert namespace["build"]({"_dataset_entry": 5}) == 8


def test_generated_bindings_avoid_exception_and_match_capture_names() -> None:
    tree = ast.parse(
        """
try:
    pass
except Exception as _dataset_params:
    pass

match value:
    case {"value": captured, **remaining}:
        pass
    case [*items]:
        pass
"""
    )

    identifiers = ingest_module._bound_identifiers(tree)

    assert {
        "_dataset_params",
        "captured",
        "remaining",
        "items",
    } <= identifiers


def test_normalization_preserves_literal_parameter_across_comprehension_scope() -> None:
    normalized = normalize_source_code(
        """
width = 2
widths = [width for width in range(3)]
result = width
""",
        1,
    )
    namespace: dict[str, object] = {}
    exec(normalized, namespace)

    assert namespace["build"]({"width": 9}) == 9


def test_module_overrides_exclude_definition_time_rebinding() -> None:
    tree = ast.parse(
        """
width = 2

def helper(value=(width := 3)):
    return value

result = width
"""
    )

    assert ingest_module._module_overrides(
        tree,
        build_parameter_names=frozenset(),
        runtime_parameter_name="runtime_params",
    ) == {}


def test_module_overrides_respect_build_precedence_and_canonical_mapping() -> None:
    legacy = normalize_source_code(
        """
width = 2
height = 3

def values():
    return width, height

def build(width=10, depth=4):
    return values(), width, depth
""",
        1,
    )
    canonical = normalize_source_code(
        """
width = 2

def helper():
    return width

def build(params):
    return helper(), params.get("depth", 4)
""",
        2,
    )
    legacy_namespace: dict[str, object] = {}
    canonical_namespace: dict[str, object] = {}
    exec(legacy, legacy_namespace)
    exec(canonical, canonical_namespace)

    assert legacy_namespace["build"](
        {"width": 20, "height": 30, "depth": 40}
    ) == ((2, 30), 20, 40)
    assert canonical_namespace["build"]({"width": 5, "depth": 7}) == (5, 7)


def test_module_override_uses_only_the_final_effective_literal_binding() -> None:
    final_nonliteral = normalize_source_code(
        """
def calculate_width():
    return 3

width = 2
width = calculate_width()
result = width
""",
        1,
    )
    final_literal = normalize_source_code(
        """
def calculate_width():
    return 3

width = calculate_width()
width = 4
result = width
""",
        2,
    )
    nonliteral_namespace: dict[str, object] = {}
    literal_namespace: dict[str, object] = {}
    exec(final_nonliteral, nonliteral_namespace)
    exec(final_literal, literal_namespace)

    assert ".get('width'" not in final_nonliteral
    assert nonliteral_namespace["build"]({"width": 99}) == 3
    assert ".get('width'" in final_literal
    assert literal_namespace["build"]({"width": 99}) == 99


def test_normalization_rejects_irreducible_global_scope_mutation() -> None:
    with pytest.raises(DatasetRowError, match="global scope mutation.*width"):
        normalize_source_code(
            """
width = 2

def build(params):
    global width
    width = params.get("width", width)
    return width
""",
            1,
        )


def test_reject_unverified_normalized_sources_after_real_runner_screening() -> None:
    raw = normalize_source_code(
        """
import cadquery as cq
width = 2
result = cq.Workplane("XY").box(width, 3, 4)
""",
        1,
    )
    legacy = normalize_source_code(
        """
import cadquery as cq

def make_box(width):
    return cq.Workplane("XY").box(width, 3, 5)

def build(width=2):
    return make_box(width)
""",
        2,
    )
    validator = CadQueryValidator()

    raw_result = validator.validate(raw, candidate_id="normalized-raw")
    legacy_result = validator.validate(legacy, candidate_id="normalized-legacy")

    assert raw_result.accepted is False
    assert legacy_result.accepted is False
    assert raw_result.status in {
        "semantic_verification_required",
        "policy_error",
        "timeout",
        "calibration_error",
        "containment_error",
    }
    assert legacy_result.status in {
        "semantic_verification_required",
        "policy_error",
        "timeout",
        "calibration_error",
        "containment_error",
    }


def test_jsonl_events_continue_after_bad_json_while_strict_view_raises(tmp_path: Path) -> None:
    dataset = tmp_path / "rows.jsonl"
    dataset.write_text(
        "{not-json}\n\n"
        + json.dumps({"description": "Make a plate", "code": _build_script()})
        + "\n",
        encoding="utf-8",
    )

    events = list(iter_dataset_events(dataset))
    assert len(events) == 2
    assert isinstance(events[0], RejectedRow)
    assert events[0].line_number == 1
    assert events[0].stage == "parse"
    assert isinstance(events[1], DatasetRow)
    assert events[1].line_number == 3

    with pytest.raises(DatasetRowError, match="line 1"):
        list(iter_dataset_rows(dataset))


@pytest.mark.parametrize("container_kind", ["list", "object"])
def test_json_value_limit_is_checked_before_wide_paths_are_materialized(
    monkeypatch: pytest.MonkeyPatch,
    container_kind: str,
) -> None:
    class ExplodingWideList(list[object]):
        def __iter__(self):  # type: ignore[no-untyped-def]
            yield 0
            yield 0
            yield 0
            raise AssertionError("validator eagerly consumed the entire wide list")

    class ExplodingWideObject(dict[str, object]):
        def items(self):  # type: ignore[override]
            yield "first", 0
            yield "second", 0
            yield "third", 0
            raise AssertionError("validator eagerly consumed the entire wide object")

    monkeypatch.setattr(ingest_module, "MAX_JSON_VALUES", 3)
    value: object
    if container_kind == "list":
        value = ExplodingWideList()
    else:
        value = ExplodingWideObject()

    with pytest.raises(
        DatasetRowError,
        match="row exceeds 3 nested JSON values",
    ):
        ingest_module._validate_json_text(value, 9)


def test_jsonl_events_continue_after_json_loads_memory_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dataset = tmp_path / "decoder-memory-error.jsonl"
    _write_jsonl(
        dataset,
        [
            {"description": "Rejected row", "code": _build_script("first")},
            {"description": "Good row", "code": _build_script("second")},
        ],
    )
    original_loads = ingest_module.json.loads
    calls = 0

    def flaky_loads(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise MemoryError("forced decoder allocation failure")
        return original_loads(*args, **kwargs)

    monkeypatch.setattr(ingest_module.json, "loads", flaky_loads)

    events = list(iter_dataset_events(dataset))

    assert len(events) == 2
    assert isinstance(events[0], RejectedRow)
    assert events[0].line_number == 1
    assert events[0].reason == "invalid JSON: decoding exceeded resource limits"
    assert isinstance(events[1], DatasetRow)
    assert events[1].line_number == 2
    assert events[1].intent_description == "Good row"


def test_jsonl_events_reject_nul_and_surrogate_text_without_stopping(tmp_path: Path) -> None:
    dataset = tmp_path / "invalid-text.jsonl"
    valid = json.dumps({"description": "Good row", "code": _build_script()}).encode()
    dataset.write_bytes(
        b'{"description":"Bad tag","code":"def build(params):\\n    return 1","tags":["bad\\u0000tag"]}\n'
        b'{"description":"Bad unknown","code":"def build(params):\\n    return 1","unused":"bad\\ud800value"}\n'
        + valid
        + b"\n"
    )

    events = list(iter_dataset_events(dataset))

    assert [type(event) for event in events] == [RejectedRow, RejectedRow, DatasetRow]
    assert "NUL" in events[0].reason
    assert "UTF-8" in events[1].reason


def test_overlong_physical_line_is_drained_and_next_row_is_parsed(tmp_path: Path) -> None:
    dataset = tmp_path / "overlong.jsonl"
    valid = json.dumps({"description": "Good row", "code": _build_script()}).encode()
    dataset.write_bytes(b"x" * (MAX_JSONL_ROW_BYTES + 17) + b"\n" + valid + b"\n")

    events = list(iter_dataset_events(dataset))

    assert len(events) == 2
    assert isinstance(events[0], RejectedRow)
    assert events[0].line_number == 1
    assert "exceeds" in events[0].reason
    assert isinstance(events[1], DatasetRow)
    assert events[1].line_number == 2


def test_chunked_is_streaming_and_keeps_final_partial_chunk() -> None:
    rows = (
        DatasetRow(index, f"row {index}", _build_script(str(index)))
        for index in range(1, 6)
    )
    chunks = list(chunked(rows, 2))
    assert [len(chunk) for chunk in chunks] == [2, 2, 1]
    assert [row.line_number for chunk in chunks for row in chunk] == [1, 2, 3, 4, 5]


@dataclass(frozen=True)
class _Validation:
    accepted: bool
    status: str
    error_type: str | None = None
    error: str | None = None


class _Validator:
    def __init__(self, *, reject_all: bool = False) -> None:
        self.calls = 0
        self.reject_all = reject_all

    def validate(
        self,
        source_code: str,
        parameters: object = None,
        candidate_id: str | None = None,
    ) -> _Validation:
        self.calls += 1
        del parameters, candidate_id
        if self.reject_all or "reject_me" in source_code:
            return _Validation(False, "invalid_shape", "ShapeError", "not a shape")
        return _Validation(True, "accepted")


class _Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.initialized = False
        self.recipes: list[object] = []
        self.batch_sizes: list[int] = []
        self.attestations: dict[str, str] = {}
        self.attestation_versions: dict[str, int] = {}

    def initialize(self) -> None:
        self.initialized = True

    def get_many(self, recipe_ids: object) -> tuple[object | None, ...]:
        by_id = {recipe.id: recipe for recipe in self.recipes}
        return tuple(by_id.get(recipe_id) for recipe_id in recipe_ids)

    def get_attestation_records(
        self, recipe_ids: object
    ) -> tuple[IngestionAttestation | None, ...]:
        return tuple(
            None
            if recipe_id not in self.attestations
            else IngestionAttestation(
                self.attestations[recipe_id],
                self.attestation_versions[recipe_id],
            )
            for recipe_id in recipe_ids
        )

    def insert_many(
        self,
        recipes: object,
        *,
        attestation_id: str | None = None,
        attestation_contract_version: int | None = None,
        _production_attestation_capability: object | None = None,
    ) -> InsertResult:
        del _production_attestation_capability
        batch = list(recipes)
        self.batch_sizes.append(len(batch))
        positions = {recipe.id: index for index, recipe in enumerate(self.recipes)}
        inserted = 0
        existing = 0
        for recipe in batch:
            if recipe.id in positions:
                existing += 1
                index = positions[recipe.id]
                stored = self.recipes[index]
                self.recipes[index] = replace(
                    stored,
                    tags=_canonicalize_tags(stored.tags, recipe.tags),
                )
            else:
                positions[recipe.id] = len(self.recipes)
                self.recipes.append(recipe)
                inserted += 1
            if attestation_id is not None:
                contract_version = (
                    1
                    if attestation_contract_version is None
                    else attestation_contract_version
                )
                existing_version = self.attestation_versions.get(recipe.id, -1)
                existing_identity = self.attestations.get(recipe.id)
                if contract_version > existing_version or (
                    contract_version == existing_version
                    and existing_identity == attestation_id
                ):
                    self.attestations[recipe.id] = attestation_id
                    self.attestation_versions[recipe.id] = contract_version
        return InsertResult(
            attempted=len(batch),
            inserted=inserted,
            existing=existing,
        )


def test_production_ingestion_rejects_validator_substitution_before_database_init(
    tmp_path: Path,
) -> None:
    dataset = tmp_path / "guarded.jsonl"
    _write_jsonl(dataset, [{"description": "Guarded", "code": _build_script()}])

    def injected_runner(*args: object, **kwargs: object) -> CadResult:
        raise AssertionError("substituted runner must not execute")

    validators = (
        _Validator(),
        CadQueryValidator(runner=injected_runner),
    )
    for index, validator in enumerate(validators):
        database = _Database(tmp_path / f"guarded-{index}.db")

        with pytest.raises(ValueError, match="run_part_script.*_allow_test_validator"):
            ingest_dataset(
                dataset,
                database=database,
                validator=validator,
                parameter_extractor=lambda source: {},
            )

        assert database.initialized is False


def test_private_test_validator_opt_in_allows_unit_adapter(tmp_path: Path) -> None:
    dataset = tmp_path / "test-opt-in.jsonl"
    _write_jsonl(dataset, [{"description": "Opted in", "code": _build_script()}])
    database = _Database(tmp_path / "recipes.db")
    validator = _Validator()

    report = ingest_dataset(
        dataset,
        database=database,
        validator=validator,
        parameter_extractor=lambda source: {},
        _allow_test_validator=True,
        _test_attestation_identity="test-suite-validator/v1",
    )

    assert database.initialized is True
    assert validator.calls == 1
    assert report.stats.inserted == 1
    assert tuple(database.attestations.values()) == ("test-suite-validator/v1",)


def test_production_validator_attestation_cannot_be_overridden(tmp_path: Path) -> None:
    dataset = tmp_path / "empty.jsonl"
    dataset.write_bytes(b"")
    database = _Database(tmp_path / "recipes.db")

    with pytest.raises(ValueError, match="attestation contract cannot be overridden"):
        ingest_dataset(
            dataset,
            database=database,
            validator=CadQueryValidator(),
            _test_attestation_identity="forged-policy/v999",
        )

    assert database.initialized is False


def test_exact_production_validator_receives_private_attestation_capability(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dataset = tmp_path / "production.jsonl"
    _write_jsonl(dataset, [{"description": "Production", "code": _build_script()}])
    database = RecipeDatabase(tmp_path / "recipes.db")
    monkeypatch.setattr(
        CadQueryValidator,
        "validate",
        lambda self, source_code, parameters=None, candidate_id=None: _Validation(
            True,
            "accepted",
        ),
    )

    report = ingest_dataset(
        dataset,
        database=database,
        validator=CadQueryValidator(),
        parameter_extractor=lambda source: {},
    )

    assert report.stats.inserted == 1
    recipe = database.list_recipes(limit=1)[0]
    assert database.get_attestation_records([recipe.id]) == (
        IngestionAttestation(
            CURRENT_VALIDATOR_ATTESTATION,
            CURRENT_VALIDATOR_CONTRACT_VERSION,
        ),
    )


@pytest.mark.parametrize(
    "forged_identity",
    [CURRENT_VALIDATOR_ATTESTATION, "CadQueryValidator/future-policy/v999"],
)
def test_private_fake_validator_cannot_claim_reserved_production_identity(
    tmp_path: Path,
    forged_identity: str,
) -> None:
    dataset = tmp_path / "empty.jsonl"
    dataset.write_bytes(b"")
    database = _Database(tmp_path / "recipes.db")

    with pytest.raises(ValueError, match="exact production validator"):
        ingest_dataset(
            dataset,
            database=database,
            validator=_Validator(),
            _allow_test_validator=True,
            _test_attestation_identity=forged_identity,
            _test_attestation_contract_version=CURRENT_VALIDATOR_CONTRACT_VERSION,
        )

    assert database.initialized is False


@pytest.mark.parametrize(
    ("stored_attestation", "stored_contract_version"),
    [
        (None, None),
        ("test-suite-validator/old", 1),
        ("test-suite-validator/current", 1),
    ],
)
def test_missing_or_stale_attestation_revalidates_without_reextracting(
    tmp_path: Path,
    stored_attestation: str | None,
    stored_contract_version: int | None,
) -> None:
    dataset = tmp_path / "resume.jsonl"
    _write_jsonl(dataset, [{"description": "Resume", "code": _build_script()}])
    database = _Database(tmp_path / "recipes.db")
    current = "test-suite-validator/current"
    ingest_dataset(
        dataset,
        database=database,
        validator=_Validator(),
        parameter_extractor=lambda source: {},
        _allow_test_validator=True,
        _test_attestation_identity=current,
        _test_attestation_contract_version=2,
    )
    recipe_id = database.recipes[0].id
    if stored_attestation is None:
        database.attestations.pop(recipe_id)
        database.attestation_versions.pop(recipe_id)
    else:
        database.attestations[recipe_id] = stored_attestation
        assert stored_contract_version is not None
        database.attestation_versions[recipe_id] = stored_contract_version
    validator = _Validator()

    resumed = ingest_dataset(
        dataset,
        database=database,
        validator=validator,
        parameter_extractor=lambda source: (_ for _ in ()).throw(
            AssertionError("stored rows must not be re-extracted")
        ),
        _allow_test_validator=True,
        _test_attestation_identity=current,
        _test_attestation_contract_version=2,
    )

    assert validator.calls == 1
    assert resumed.stats.validated == 1
    assert resumed.stats.inserted == 0
    assert resumed.stats.existing == 1
    assert resumed.stats.rejected == 0
    assert database.get_attestation_records([recipe_id]) == (
        IngestionAttestation(current, 2),
    )


def test_production_revalidates_migrated_v0_attestation_and_promotes_current_pair(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dataset = tmp_path / "migrated-v0.jsonl"
    _write_jsonl(dataset, [{"description": "Migrated v0", "code": _build_script()}])
    database_path = tmp_path / "recipes.db"
    database = RecipeDatabase(database_path)
    validation_calls: list[str] = []

    def accept(
        self: CadQueryValidator,
        source_code: str,
        parameters: object = None,
        candidate_id: str | None = None,
    ) -> _Validation:
        del self, parameters, candidate_id
        validation_calls.append(source_code)
        return _Validation(True, "accepted")

    monkeypatch.setattr(CadQueryValidator, "validate", accept)
    initial = ingest_dataset(
        dataset,
        database=database,
        validator=CadQueryValidator(),
        parameter_extractor=lambda source: {},
    )
    assert initial.stats.inserted == 1
    recipe_id = database.list_recipes(limit=1)[0].id

    with sqlite3.connect(database_path) as connection:
        updated = connection.execute(
            """
            UPDATE recipe_ingestion_attestations
            SET contract_version = 0
            WHERE recipe_id = ?
            """,
            (recipe_id,),
        )
        assert updated.rowcount == 1
    assert database.get_attestation_records([recipe_id]) == (
        IngestionAttestation(CURRENT_VALIDATOR_ATTESTATION, 0),
    )
    validation_calls.clear()

    resumed = ingest_dataset(
        dataset,
        database=database,
        validator=CadQueryValidator(),
        parameter_extractor=lambda source: (_ for _ in ()).throw(
            AssertionError("stored rows must not be re-extracted")
        ),
    )

    assert len(validation_calls) == 1
    assert resumed.stats.validated == 1
    assert resumed.stats.inserted == 0
    assert resumed.stats.existing == 1
    assert database.get_attestation_records([recipe_id]) == (
        IngestionAttestation(
            CURRENT_VALIDATOR_ATTESTATION,
            CURRENT_VALIDATOR_CONTRACT_VERSION,
        ),
    )


def test_production_promotes_over_generic_higher_version_attestation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dataset = tmp_path / "generic-v999.jsonl"
    _write_jsonl(dataset, [{"description": "Generic v999", "code": _build_script()}])
    database = RecipeDatabase(tmp_path / "recipes.db")
    generic_validator = _Validator()
    generic_identity = "test-suite-validator/future"
    ingest_dataset(
        dataset,
        database=database,
        validator=generic_validator,
        parameter_extractor=lambda source: {},
        _allow_test_validator=True,
        _test_attestation_identity=generic_identity,
        _test_attestation_contract_version=999,
    )
    recipe_id = database.list_recipes(limit=1)[0].id
    assert database.get_attestation_records([recipe_id]) == (
        IngestionAttestation(generic_identity, 999),
    )
    production_calls: list[str] = []

    def accept(
        self: CadQueryValidator,
        source_code: str,
        parameters: object = None,
        candidate_id: str | None = None,
    ) -> _Validation:
        del self, parameters, candidate_id
        production_calls.append(source_code)
        return _Validation(True, "accepted")

    monkeypatch.setattr(CadQueryValidator, "validate", accept)
    resumed = ingest_dataset(
        dataset,
        database=database,
        validator=CadQueryValidator(),
        parameter_extractor=lambda source: (_ for _ in ()).throw(
            AssertionError("stored rows must not be re-extracted")
        ),
    )

    assert len(production_calls) == 1
    assert resumed.stats.validated == 1
    assert resumed.stats.inserted == 0
    assert resumed.stats.existing == 1
    assert database.get_attestation_records([recipe_id]) == (
        IngestionAttestation(
            CURRENT_VALIDATOR_ATTESTATION,
            CURRENT_VALIDATOR_CONTRACT_VERSION,
        ),
    )


def test_fake_ingestion_cannot_replace_existing_production_attestation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dataset = tmp_path / "production-first.jsonl"
    _write_jsonl(dataset, [{"description": "Production first", "code": _build_script()}])
    database = RecipeDatabase(tmp_path / "recipes.db")
    monkeypatch.setattr(
        CadQueryValidator,
        "validate",
        lambda self, source_code, parameters=None, candidate_id=None: _Validation(
            True,
            "accepted",
        ),
    )
    ingest_dataset(
        dataset,
        database=database,
        validator=CadQueryValidator(),
        parameter_extractor=lambda source: {},
    )
    recipe_id = database.list_recipes(limit=1)[0].id
    production_record = IngestionAttestation(
        CURRENT_VALIDATOR_ATTESTATION,
        CURRENT_VALIDATOR_CONTRACT_VERSION,
    )
    assert database.get_attestation_records([recipe_id]) == (production_record,)

    fake_validator = _Validator()
    with pytest.raises(
        AttestationContractConflict,
        match="generic attestations cannot replace a production attestation",
    ):
        ingest_dataset(
            dataset,
            database=database,
            validator=fake_validator,
            parameter_extractor=lambda source: (_ for _ in ()).throw(
                AssertionError("stored rows must not be re-extracted")
            ),
            _allow_test_validator=True,
            _test_attestation_identity="test-suite-validator/future",
            _test_attestation_contract_version=999,
        )

    assert fake_validator.calls == 1
    assert database.get_attestation_records([recipe_id]) == (production_record,)


def test_older_fake_runtime_fails_closed_on_newer_same_scope_attestation(
    tmp_path: Path,
) -> None:
    dataset = tmp_path / "generic-newer.jsonl"
    _write_jsonl(dataset, [{"description": "Generic newer", "code": _build_script()}])
    database = RecipeDatabase(tmp_path / "recipes.db")
    identity = "test-suite-validator/versioned"
    ingest_dataset(
        dataset,
        database=database,
        validator=_Validator(),
        parameter_extractor=lambda source: {},
        _allow_test_validator=True,
        _test_attestation_identity=identity,
        _test_attestation_contract_version=2,
    )
    recipe_id = database.list_recipes(limit=1)[0].id
    older_validator = _Validator()

    with pytest.raises(AttestationContractConflict, match="newer than requested"):
        ingest_dataset(
            dataset,
            database=database,
            validator=older_validator,
            parameter_extractor=lambda source: (_ for _ in ()).throw(
                AssertionError("stored rows must not be re-extracted")
            ),
            _allow_test_validator=True,
            _test_attestation_identity=identity,
            _test_attestation_contract_version=1,
        )

    assert older_validator.calls == 1
    assert database.get_attestation_records([recipe_id]) == (
        IngestionAttestation(identity, 2),
    )


def test_older_production_runtime_fails_closed_on_newer_production_attestation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dataset = tmp_path / "production-newer.jsonl"
    _write_jsonl(
        dataset,
        [{"description": "Production newer", "code": _build_script()}],
    )
    database_path = tmp_path / "recipes.db"
    database = RecipeDatabase(database_path)
    validation_calls: list[str] = []

    def accept(
        self: CadQueryValidator,
        source_code: str,
        parameters: object = None,
        candidate_id: str | None = None,
    ) -> _Validation:
        del self, parameters, candidate_id
        validation_calls.append(source_code)
        return _Validation(True, "accepted")

    monkeypatch.setattr(CadQueryValidator, "validate", accept)
    ingest_dataset(
        dataset,
        database=database,
        validator=CadQueryValidator(),
        parameter_extractor=lambda source: {},
    )
    recipe_id = database.list_recipes(limit=1)[0].id
    with sqlite3.connect(database_path) as connection:
        updated = connection.execute(
            """
            UPDATE recipe_ingestion_attestations
            SET contract_version = 2
            WHERE recipe_id = ?
            """,
            (recipe_id,),
        )
        assert updated.rowcount == 1
    validation_calls.clear()

    with pytest.raises(AttestationContractConflict, match="newer than requested"):
        ingest_dataset(
            dataset,
            database=database,
            validator=CadQueryValidator(),
            parameter_extractor=lambda source: (_ for _ in ()).throw(
                AssertionError("stored rows must not be re-extracted")
            ),
        )

    assert len(validation_calls) == 1
    assert database.get_attestation_records([recipe_id]) == (
        IngestionAttestation(CURRENT_VALIDATOR_ATTESTATION, 2),
    )


@pytest.mark.parametrize("prior_attestation", [None, "test-suite-validator/old"])
def test_failed_missing_or_stale_revalidation_never_marks_current(
    tmp_path: Path,
    prior_attestation: str | None,
) -> None:
    dataset = tmp_path / "resume-rejected.jsonl"
    _write_jsonl(dataset, [{"description": "Resume", "code": _build_script()}])
    database = _Database(tmp_path / "recipes.db")
    stale = "test-suite-validator/old"
    current = "test-suite-validator/current"
    ingest_dataset(
        dataset,
        database=database,
        validator=_Validator(),
        parameter_extractor=lambda source: {},
        _allow_test_validator=True,
        _test_attestation_identity=stale,
        _test_attestation_contract_version=1,
    )
    recipe_id = database.recipes[0].id
    if prior_attestation is None:
        database.attestations.pop(recipe_id)
        database.attestation_versions.pop(recipe_id)
    else:
        database.attestations[recipe_id] = prior_attestation
        database.attestation_versions[recipe_id] = 1
    validator = _Validator(reject_all=True)

    resumed = ingest_dataset(
        dataset,
        database=database,
        validator=validator,
        parameter_extractor=lambda source: (_ for _ in ()).throw(
            AssertionError("stored rows must not be re-extracted")
        ),
        _allow_test_validator=True,
        _test_attestation_identity=current,
        _test_attestation_contract_version=2,
    )

    assert validator.calls == 1
    assert resumed.stats.rejected_validation == 1
    assert resumed.stats.attempted == 0
    assert resumed.stats.inserted == resumed.stats.existing == 0
    assert resumed.rejections[0].stage == "validation"
    assert database.attestations.get(recipe_id) == prior_attestation
    assert database.attestations.get(recipe_id) != current


def test_default_ingestion_uses_production_validator_without_test_opt_in(
    tmp_path: Path,
) -> None:
    dataset = tmp_path / "empty.jsonl"
    dataset.write_bytes(b"")
    database = RecipeDatabase(tmp_path / "recipes.db")

    report = ingest_dataset(dataset, database=database)

    assert report.stats.rows_seen == 0
    assert database.count() == 0


def test_production_capability_is_not_passed_to_injected_database(
    tmp_path: Path,
) -> None:
    dataset = tmp_path / "empty.jsonl"
    dataset.write_bytes(b"")
    database = _Database(tmp_path / "recipes.db")

    with pytest.raises(ValueError, match="exact RecipeDatabase"):
        ingest_dataset(dataset, database=database)

    assert database.initialized is False


def test_ingestion_continues_after_normalization_ast_limit_rejection(tmp_path: Path) -> None:
    dataset = tmp_path / "ast-limits.jsonl"
    excessive_depth = (
        "def build(params):\n    return " + ("-" * (MAX_AST_DEPTH + 10)) + "1\n"
    )
    _write_jsonl(
        dataset,
        [
            {"description": "Too deeply nested", "code": excessive_depth},
            {"description": "Good following row", "code": _build_script("ok")},
        ],
    )
    database = _Database(tmp_path / "recipes.db")

    report = ingest_dataset(
        dataset,
        database=database,
        validator=_Validator(),
        _allow_test_validator=True,
        parameter_extractor=lambda source: {},
    )

    assert report.stats.rows_seen == 2
    assert report.stats.rejected_parse == 1
    assert report.stats.parsed == 1
    assert report.stats.inserted == 1
    assert len(database.recipes) == 1
    assert database.recipes[0].intent_description == "Good following row"
    assert report.rejections[0].line_number == 1
    assert report.rejections[0].stage == "parse"
    assert "maximum depth" in report.rejections[0].reason


def test_ingestion_filters_each_stage_and_persists_only_validated_rows(tmp_path: Path) -> None:
    dataset = tmp_path / "rows.jsonl"
    _write_jsonl(
        dataset,
        [
            {"prompt": "Good box", "code": _build_script("ok")},
            {"prompt": "Bad syntax", "code": "def build(:\n    pass"},
            {"prompt": "Bad shape", "code": _build_script("reject_me")},
            {"prompt": "Missing source"},
        ],
    )
    database = _Database(tmp_path / "recipes.db")

    def extract(source: str) -> dict[str, object]:
        compile(source, "<candidate>", "exec")
        return {
            "params": {"kind": "unknown", "required": True},
            "width": {"kind": "number", "default": 1.0},
        }

    report = ingest_dataset(
        dataset,
        database=database,
        validator=_Validator(),
        _allow_test_validator=True,
        parameter_extractor=extract,
        chunk_size=2,
    )

    assert database.initialized
    assert len(database.recipes) == 1
    stored = database.recipes[0]
    assert stored.intent_description == "Good box"
    assert stored.parameter_schema == {"width": {"kind": "number", "default": 1.0}}
    assert stored.pass_count == 0
    assert stored.fail_count == 0
    assert report.stats.rows_seen == 4
    assert report.stats.parsed == 3
    assert report.stats.validated == 1
    assert report.stats.rejected_parse == 1
    assert report.stats.rejected_analysis == 1
    assert report.stats.rejected_validation == 1
    assert report.stats.attempted == 1
    assert report.stats.inserted == 1
    assert report.stats.batches == 1
    scripts = list((tmp_path / "scripts").glob("recipe_*.py"))
    assert len(scripts) == 1
    assert scripts[0].read_text(encoding="utf-8") == stored.source_code
    assert [rejection.stage for rejection in report.rejections] == [
        "analysis",
        "parse",
        "validation",
    ]


def test_ingestion_chunks_by_byte_budget_as_well_as_row_count(tmp_path: Path) -> None:
    dataset = tmp_path / "large-rows.jsonl"
    padding = "x" * 8_000
    _write_jsonl(
        dataset,
        [
            {
                "description": f"Large row {index}",
                "code": (
                    "def build(params):\n"
                    f"    note = {padding!r}\n"
                    "    return note\n"
                ),
            }
            for index in range(3)
        ],
    )
    database = _Database(tmp_path / "recipes.db")

    report = ingest_dataset(
        dataset,
        database=database,
        validator=_Validator(),
        _allow_test_validator=True,
        parameter_extractor=lambda source: {},
        chunk_size=500,
        max_chunk_bytes=20_000,
    )

    assert report.stats.inserted == 3
    assert database.batch_sizes == [1, 1, 1]


def test_rejection_details_are_count_and_utf8_byte_bounded(tmp_path: Path) -> None:
    dataset = tmp_path / "rejected.jsonl"
    _write_jsonl(
        dataset,
        [
            {"description": f"Rejected {index}", "code": _build_script()}
            for index in range(3)
        ],
    )

    def fail_extraction(source: str) -> dict[str, object]:
        del source
        raise ValueError("bad\ud800" + "x" * 10_000)

    report = ingest_dataset(
        dataset,
        database=_Database(tmp_path / "recipes.db"),
        validator=_Validator(),
        _allow_test_validator=True,
        parameter_extractor=fail_extraction,
        max_reported_rejections=1,
    )

    assert report.stats.rejected_analysis == 3
    assert len(report.rejections) == 1
    reason_bytes = report.rejections[0].reason.encode("utf-8")
    assert len(reason_bytes) <= MAX_REJECTION_REASON_BYTES
    assert report.as_dict()["omitted_rejections"] == 2

    with pytest.raises(ValueError, match="max_reported_rejections"):
        ingest_dataset(
            dataset,
            database=_Database(tmp_path / "other.db"),
            validator=_Validator(),
            _allow_test_validator=True,
            parameter_extractor=lambda source: {},
            max_reported_rejections=MAX_REPORTED_REJECTIONS_HARD + 1,
        )


def test_ingestion_of_100_rows_is_queryable_and_resumable(tmp_path: Path) -> None:
    dataset = tmp_path / "hundred.jsonl"
    _write_jsonl(
        dataset,
        [
            {
                "description": f"Parameterized plate {index}",
                "code": (
                    f"def build(width={index + 1}):\n"
                    "    return width\n"
                ),
            }
            for index in range(100)
        ],
    )
    database = RecipeDatabase(tmp_path / "index" / "recipes.db")
    validator = _Validator()
    extraction_calls = 0

    def extract(source: str) -> dict[str, object]:
        nonlocal extraction_calls
        extraction_calls += 1
        return {"params": {}, "width": {"kind": "integer"}}

    report = ingest_dataset(
        dataset,
        database=database,
        validator=validator,
        _allow_test_validator=True,
        parameter_extractor=extract,
        chunk_size=17,
    )

    assert report.stats.rows_seen == 100
    assert report.stats.validated == 100
    assert report.stats.inserted == 100
    assert report.stats.batches == 6
    assert validator.calls == extraction_calls == 100
    assert database.count() == 100
    recipes = database.list_recipes(limit=100)
    assert len(recipes) == 100
    assert database.get(recipes[0].id) == recipes[0]
    scripts_dir = tmp_path / "index" / "scripts"
    assert len(list(scripts_dir.glob("recipe_*.py"))) == 100
    for recipe in recipes:
        script_path = scripts_dir / f"recipe_{recipe.id}.py"
        assert script_path.read_text(encoding="utf-8") == recipe.source_code

    missing_script = scripts_dir / f"recipe_{recipes[0].id}.py"
    missing_script.unlink()
    resumed_validator = _Validator()
    resumed_extractions = 0

    def should_not_extract(source: str) -> dict[str, object]:
        nonlocal resumed_extractions
        resumed_extractions += 1
        return {}

    resumed = ingest_dataset(
        dataset,
        database=database,
        validator=resumed_validator,
        _allow_test_validator=True,
        parameter_extractor=should_not_extract,
        chunk_size=100,
    )
    assert resumed.stats.inserted == 0
    assert resumed.stats.existing == 100
    assert resumed.stats.attempted == 100
    assert resumed_validator.calls == resumed_extractions == 0
    assert missing_script.read_text(encoding="utf-8") == recipes[0].source_code
    assert database.count() == 100


def test_duplicate_rows_are_extracted_and_validated_once_per_chunk(tmp_path: Path) -> None:
    dataset = tmp_path / "duplicates.jsonl"
    row = {"description": "Duplicate plate", "code": _build_script()}
    _write_jsonl(dataset, [row, row])
    database = RecipeDatabase(tmp_path / "recipes.db")
    validator = _Validator()
    extractions = 0

    def extract(source: str) -> dict[str, object]:
        nonlocal extractions
        extractions += 1
        return {}

    report = ingest_dataset(
        dataset,
        database=database,
        validator=validator,
        _allow_test_validator=True,
        parameter_extractor=extract,
        chunk_size=10,
    )

    assert validator.calls == extractions == 1
    assert report.stats.validated == 2
    assert report.stats.attempted == 2
    assert report.stats.inserted == 1
    assert report.stats.existing == 1
    assert database.count() == 1


@pytest.mark.parametrize("chunk_size", [1, 10])
def test_duplicate_rows_union_tags_independent_of_chunk_boundaries(
    tmp_path: Path,
    chunk_size: int,
) -> None:
    dataset = tmp_path / f"tag-union-{chunk_size}.jsonl"
    common = {"description": "Tagged duplicate", "code": _build_script()}
    _write_jsonl(
        dataset,
        [
            {**common, "tags": ["Zulu", "shared"]},
            {**common, "tags": ["alpha", "SHARED"]},
        ],
    )
    database = RecipeDatabase(tmp_path / f"index-{chunk_size}" / "recipes.db")
    validator = _Validator()
    extractions = 0

    def extract(source: str) -> dict[str, object]:
        nonlocal extractions
        del source
        extractions += 1
        return {}

    report = ingest_dataset(
        dataset,
        database=database,
        validator=validator,
        _allow_test_validator=True,
        parameter_extractor=extract,
        chunk_size=chunk_size,
    )

    assert validator.calls == extractions == 1
    assert report.stats.attempted == 2
    assert report.stats.inserted == 1
    assert report.stats.existing == 1
    assert database.list_recipes(limit=10)[0].tags == "alpha,shared,zulu"


def test_current_attested_resume_merges_tags_without_revalidation_or_reextraction(
    tmp_path: Path,
) -> None:
    dataset = tmp_path / "tag-resume.jsonl"
    common = {"description": "Resume tags", "code": _build_script()}
    _write_jsonl(dataset, [{**common, "tags": ["base"]}])
    database = RecipeDatabase(tmp_path / "index" / "recipes.db")
    ingest_dataset(
        dataset,
        database=database,
        validator=_Validator(),
        _allow_test_validator=True,
        parameter_extractor=lambda source: {},
    )

    _write_jsonl(dataset, [{**common, "tags": ["New", "BASE"]}])
    validator = _Validator()
    extractions = 0

    def fail_if_extracted(source: str) -> dict[str, object]:
        nonlocal extractions
        del source
        extractions += 1
        raise AssertionError("current recipe must not be re-extracted for tags")

    report = ingest_dataset(
        dataset,
        database=database,
        validator=validator,
        _allow_test_validator=True,
        parameter_extractor=fail_if_extracted,
    )

    assert validator.calls == extractions == 0
    assert report.stats.validated == 0
    assert report.stats.attempted == report.stats.existing == 1
    assert report.stats.inserted == 0
    assert database.list_recipes(limit=10)[0].tags == "base,new"


def test_current_attested_resume_with_equivalent_tags_keeps_zero_write_fast_path(
    tmp_path: Path,
) -> None:
    dataset = tmp_path / "equivalent-tags.jsonl"
    common = {"description": "Equivalent tags", "code": _build_script()}
    _write_jsonl(dataset, [{**common, "tags": ["Alpha", "beta"]}])
    database = _Database(tmp_path / "recipes.db")
    ingest_dataset(
        dataset,
        database=database,
        validator=_Validator(),
        _allow_test_validator=True,
        parameter_extractor=lambda source: {},
    )
    database.batch_sizes.clear()
    _write_jsonl(dataset, [{**common, "tags": ["BETA", "alpha"]}])
    validator = _Validator()

    report = ingest_dataset(
        dataset,
        database=database,
        validator=validator,
        _allow_test_validator=True,
        parameter_extractor=lambda source: (_ for _ in ()).throw(
            AssertionError("equivalent tags must not trigger extraction")
        ),
    )

    assert validator.calls == 0
    assert database.batch_sizes == []
    assert report.stats.attempted == report.stats.existing == 1
    assert report.stats.batches == 0
    assert database.recipes[0].tags == "alpha,beta"


def test_persist_script_creates_once_reuses_inode_and_leaves_no_temporary(
    tmp_path: Path,
) -> None:
    scripts_dir = tmp_path / "scripts"
    recipe = _ingested_recipe()

    target, created = ingest_module._persist_script(scripts_dir, recipe)
    first_metadata = target.stat()
    repeated_target, repeated_created = ingest_module._persist_script(
        scripts_dir,
        recipe,
    )

    assert created is True
    assert repeated_created is False
    assert repeated_target == target
    assert target.read_text(encoding="utf-8") == recipe.source_code
    assert (target.stat().st_dev, target.stat().st_ino) == (
        first_metadata.st_dev,
        first_metadata.st_ino,
    )
    assert target.stat().st_nlink == 1
    assert not tuple(scripts_dir.glob(".*.tmp"))


def test_persist_script_rejects_same_content_hardlink_alias(tmp_path: Path) -> None:
    scripts_dir = tmp_path / "scripts"
    recipe = _ingested_recipe()
    target, _ = ingest_module._persist_script(scripts_dir, recipe)
    (tmp_path / "alias.py").hardlink_to(target)

    with pytest.raises(ScriptPersistenceError, match="exactly one hard link"):
        ingest_module._persist_script(scripts_dir, recipe)

    assert target.stat().st_nlink == 2
    assert not tuple(scripts_dir.glob(".*.tmp"))


def test_persist_script_rejects_same_byte_inode_swap_during_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_dir = tmp_path / "scripts"
    recipe = _ingested_recipe()
    target, _ = ingest_module._persist_script(scripts_dir, recipe)
    original_inode = target.stat().st_ino
    replacement = tmp_path / "replacement.py"
    replacement.write_text(recipe.source_code, encoding="utf-8")
    real_read = ingest_module.os.read
    swapped = False

    def swap_after_read(descriptor: int, count: int) -> bytes:
        nonlocal swapped
        chunk = real_read(descriptor, count)
        if chunk and not swapped:
            swapped = True
            replacement.replace(target)
        return chunk

    monkeypatch.setattr(ingest_module.os, "read", swap_after_read)

    with pytest.raises(ScriptPersistenceError, match="changed"):
        ingest_module._persist_script(scripts_dir, recipe)

    assert swapped is True
    assert target.read_text(encoding="utf-8") == recipe.source_code
    assert target.stat().st_ino != original_inode


def test_persist_script_rejects_scripts_directory_swap_during_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scripts_dir = tmp_path / "scripts"
    displaced_dir = tmp_path / "displaced-scripts"
    recipe = _ingested_recipe()
    real_link = ingest_module.os.link
    swapped = False

    def link_then_swap(source: str, target: str, **kwargs: object) -> None:
        nonlocal swapped
        real_link(source, target, **kwargs)
        if not swapped:
            swapped = True
            scripts_dir.rename(displaced_dir)
            scripts_dir.mkdir()

    monkeypatch.setattr(ingest_module.os, "link", link_then_swap)

    with pytest.raises(ScriptPersistenceError, match="directory was replaced"):
        ingest_module._persist_script(scripts_dir, recipe)

    target_name = f"recipe_{recipe.id}.py"
    assert swapped is True
    assert not tuple(scripts_dir.iterdir())
    assert (
        displaced_dir / target_name
    ).read_text(encoding="utf-8") == recipe.source_code
    assert not tuple(displaced_dir.glob(".*.tmp"))


def test_persist_script_rejects_symlink_and_nonregular_targets(tmp_path: Path) -> None:
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()
    recipe = _ingested_recipe()
    target = scripts_dir / f"recipe_{recipe.id}.py"
    outside = tmp_path / "outside.py"
    outside.write_text(recipe.source_code, encoding="utf-8")
    target.symlink_to(outside)

    with pytest.raises(ScriptPersistenceError):
        ingest_module._persist_script(scripts_dir, recipe)

    target.unlink()
    target.mkdir()
    with pytest.raises(ScriptPersistenceError, match="regular file"):
        ingest_module._persist_script(scripts_dir, recipe)

    target.rmdir()
    if hasattr(os, "mkfifo"):
        os.mkfifo(target)
        with pytest.raises(ScriptPersistenceError, match="regular file"):
            ingest_module._persist_script(scripts_dir, recipe)


def test_current_attested_fast_resume_repairs_script_under_store_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dataset = tmp_path / "locked-resume.jsonl"
    _write_jsonl(
        dataset,
        [{"description": "Locked resume", "code": _build_script()}],
    )
    database = _Database(tmp_path / "recipes.db")
    ingest_dataset(
        dataset,
        database=database,
        validator=_Validator(),
        _allow_test_validator=True,
        parameter_extractor=lambda source: {},
    )
    database.batch_sizes.clear()
    events: list[str] = []

    @contextmanager
    def tracked_lock(database_path: str | Path, *, required: bool):
        assert Path(database_path) == database.path
        assert required is False
        events.append("lock:enter")
        try:
            yield
        finally:
            events.append("lock:exit")

    real_persist_script = ingest_module._persist_script

    def tracked_persist_script(scripts_dir: Path, recipe: object):
        events.append("script:persist")
        return real_persist_script(scripts_dir, recipe)

    monkeypatch.setattr(ingest_module, "script_store_lock", tracked_lock)
    monkeypatch.setattr(ingest_module, "_persist_script", tracked_persist_script)

    report = ingest_dataset(
        dataset,
        database=database,
        validator=_Validator(),
        _allow_test_validator=True,
        parameter_extractor=lambda source: {},
    )

    assert report.stats.batches == 0
    assert database.batch_sizes == []
    assert events == ["lock:enter", "script:persist", "lock:exit"]


def test_persist_batch_holds_script_store_lock_through_database_insert(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dataset = tmp_path / "rows.jsonl"
    _write_jsonl(dataset, [{"prompt": "A plate", "code": _build_script()}])
    events: list[str] = []

    @contextmanager
    def tracked_lock(database_path: str | Path, *, required: bool):
        assert Path(database_path) == tmp_path / "recipes.db"
        assert required is False
        events.append("lock:enter")
        try:
            yield
        finally:
            events.append("lock:exit")

    real_persist_script = ingest_module._persist_script

    def tracked_persist_script(scripts_dir: Path, recipe: object):
        events.append("script:persist")
        return real_persist_script(scripts_dir, recipe)

    class TrackingDatabase(_Database):
        def insert_many(
            self,
            recipes: object,
            *,
            attestation_id: str | None = None,
            attestation_contract_version: int | None = None,
            _production_attestation_capability: object | None = None,
        ) -> InsertResult:
            events.append("database:insert")
            return super().insert_many(
                recipes,
                attestation_id=attestation_id,
                attestation_contract_version=attestation_contract_version,
                _production_attestation_capability=_production_attestation_capability,
            )

    monkeypatch.setattr(ingest_module, "script_store_lock", tracked_lock)
    monkeypatch.setattr(ingest_module, "_persist_script", tracked_persist_script)

    report = ingest_dataset(
        dataset,
        database=TrackingDatabase(tmp_path / "recipes.db"),
        validator=_Validator(),
        _allow_test_validator=True,
        parameter_extractor=lambda source: {},
    )

    assert report.stats.inserted == 1
    assert events == [
        "lock:enter",
        "script:persist",
        "database:insert",
        "lock:exit",
    ]


def test_persist_batch_releases_script_store_lock_after_transaction_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dataset = tmp_path / "rows.jsonl"
    _write_jsonl(dataset, [{"prompt": "A plate", "code": _build_script()}])
    events: list[str] = []

    @contextmanager
    def tracked_lock(database_path: str | Path, *, required: bool):
        assert Path(database_path) == tmp_path / "recipes.db"
        assert required is False
        events.append("lock:enter")
        try:
            yield
        finally:
            events.append("lock:exit")

    real_persist_script = ingest_module._persist_script

    def tracked_persist_script(scripts_dir: Path, recipe: object):
        events.append("script:persist")
        return real_persist_script(scripts_dir, recipe)

    class FailingDatabase(_Database):
        def insert_many(
            self,
            recipes: object,
            *,
            attestation_id: str | None = None,
            attestation_contract_version: int | None = None,
            _production_attestation_capability: object | None = None,
        ) -> InsertResult:
            del (
                recipes,
                attestation_id,
                attestation_contract_version,
                _production_attestation_capability,
            )
            events.append("database:insert")
            raise RuntimeError("transaction failed")

    monkeypatch.setattr(ingest_module, "script_store_lock", tracked_lock)
    monkeypatch.setattr(ingest_module, "_persist_script", tracked_persist_script)

    with pytest.raises(RuntimeError, match="transaction failed"):
        ingest_dataset(
            dataset,
            database=FailingDatabase(tmp_path / "recipes.db"),
            validator=_Validator(),
            _allow_test_validator=True,
            parameter_extractor=lambda source: {},
        )

    assert events == [
        "lock:enter",
        "script:persist",
        "database:insert",
        "lock:exit",
    ]


def test_hash_addressed_script_orphan_survives_database_failure(tmp_path: Path) -> None:
    dataset = tmp_path / "rows.jsonl"
    _write_jsonl(dataset, [{"prompt": "A plate", "code": _build_script()}])

    class FailingDatabase(_Database):
        def insert_many(
            self,
            recipes: object,
            *,
            attestation_id: str | None = None,
            attestation_contract_version: int | None = None,
            _production_attestation_capability: object | None = None,
        ) -> InsertResult:
            del (
                recipes,
                attestation_id,
                attestation_contract_version,
                _production_attestation_capability,
            )
            raise RuntimeError("transaction failed")

    database = FailingDatabase(tmp_path / "recipes.db")
    with pytest.raises(RuntimeError, match="transaction failed"):
        ingest_dataset(
            dataset,
            database=database,
            validator=_Validator(),
            _allow_test_validator=True,
            parameter_extractor=lambda source: {},
        )
    scripts = list((tmp_path / "scripts").glob("recipe_*.py"))
    assert len(scripts) == 1
    assert scripts[0].read_text(encoding="utf-8").startswith("def build(params):")


def test_parameter_extraction_uses_cleaned_original_source(tmp_path: Path) -> None:
    dataset = tmp_path / "parameterized.jsonl"
    original = "def build(width: float = 7.5):\n    return width\n"
    _write_jsonl(dataset, [{"description": "Parameterized plate", "code": original}])
    database = _Database(tmp_path / "recipes.db")
    analyzed: list[str] = []

    def extract(source: str) -> dict[str, object]:
        analyzed.append(source)
        return extract_parameter_schema(source)

    report = ingest_dataset(
        dataset,
        database=database,
        validator=_Validator(),
        _allow_test_validator=True,
        parameter_extractor=extract,
    )

    assert report.stats.inserted == 1
    assert analyzed == [original.strip()]
    assert database.recipes[0].parameter_schema == {
        "width": {
            "annotation": "float",
            "default": 7.5,
            "required": False,
            "type": "number",
        }
    }


def _report(path: Path, *, rejected: int = 0) -> IngestionReport:
    stats = IngestionStats(
        rows_seen=1,
        parsed=1,
        validated=1 - rejected,
        rejected_parse=rejected,
        rejected_analysis=0,
        rejected_validation=0,
        attempted=1 - rejected,
        inserted=1 - rejected,
        existing=0,
        batches=1 - rejected,
    )
    return IngestionReport(path, path.with_suffix(".db"), stats)


def test_cli_ingest_emits_machine_readable_report(monkeypatch, capsys, tmp_path: Path) -> None:
    dataset = tmp_path / "rows.jsonl"
    expected = _report(dataset)
    calls: list[tuple[Path, Path, int]] = []

    def fake_ingest(path: Path, **kwargs: object) -> IngestionReport:
        calls.append((path, kwargs["database_path"], kwargs["chunk_size"]))
        return expected

    monkeypatch.setattr(cli, "ingest_dataset", fake_ingest)
    database = tmp_path / "custom.db"
    status = cli.main(
        ["ingest", str(dataset), "--database", str(database), "--chunk-size", "17"]
    )

    assert status == 0
    assert calls == [(dataset, database, 17)]
    payload = json.loads(capsys.readouterr().out)
    assert payload["stats"]["inserted"] == 1
    assert payload["stats"]["rejected"] == 0


def test_cli_can_fail_on_rejection_and_reports_expected_errors(
    monkeypatch, capsys, tmp_path: Path
) -> None:
    dataset = tmp_path / "rows.jsonl"
    monkeypatch.setattr(cli, "ingest_dataset", lambda *args, **kwargs: _report(dataset, rejected=1))
    assert cli.main(["ingest", str(dataset), "--fail-on-rejection"]) == 1
    assert json.loads(capsys.readouterr().out)["stats"]["rejected"] == 1

    def fail(*args: object, **kwargs: object) -> IngestionReport:
        raise ValueError("chunk_size must be positive")

    monkeypatch.setattr(cli, "ingest_dataset", fail)
    assert cli.main(["ingest", str(dataset)]) == 2
    assert "chunk_size must be positive" in capsys.readouterr().err

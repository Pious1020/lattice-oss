"""Deterministic compatibility and brief-based recipe retrieval."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter, OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from threading import RLock
from types import MappingProxyType
from typing import Any, Mapping

from pydantic import Field, field_validator

from .admission import RecipeFeatureConfig
from .db.connection import SQLiteConnectionPool
from .db.errors import RecipeDatabaseError
from .db.paths import DEFAULT_DATABASE_PATH
from .schema import CanonicalToken, FrozenModel, RecipeRecord, _sorted_unique
from .store import RecipeStore


# Track 6 owns this database.  Keeping the path as a module constant also makes
# isolated retrieval tests able to redirect it without changing the public API.
DB_PATH = DEFAULT_DATABASE_PATH
MAX_BRIEF_CHARS = 8_192
MAX_QUERY_TERMS = 256
MAX_TAG_CHARS = 8_192
MAX_TAG_ITEMS = 256
MAX_TAG_ROWS_SCANNED = 4_096
MAX_RECORD_PAYLOAD_BYTES = 2_097_152
MAX_DATABASE_RECIPES = 10_000
CATALOG_CACHE_SIZE = 4
SCORE_SCALE = 1_000_000

_FileFingerprint = tuple[int, int, int, int, bytes, bytes]
_CatalogFingerprint = tuple[Path, _FileFingerprint, _FileFingerprint | None]

# ``schema.py`` calls the public object RecipeRecord.  Track 7's interface calls
# it Recipe, so expose a local alias without introducing a competing schema.
Recipe = RecipeRecord
__all__ = (
    "Recipe",
    "RecipeQuery",
    "RecipeRetriever",
    "RetrievalCandidate",
    "RetrievalResult",
    "retrieve_candidates",
)

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[_-][a-z0-9]+)*")
_PARAMETER_RE = re.compile(r"^[a-z][a-z0-9]*(?:[_-][a-z0-9]+)*$")
_QUANTITY_HOLE_RE = re.compile(r"^(?:[0-9]|1[0-2])_hole$")
_NEGATED_QUANTITY_HOLE_RE = re.compile(r"^not_((?:[0-9]|1[0-2])_hole)$")
_COUNT_MULTIPLIER_RE = re.compile(r"^((?:[0-9]|1[0-2]))x$")
_COUNT_MULTIPLIER_NOTATION_RE = re.compile(
    r"\b((?:[0-9]|1[0-2]))\s*[x×]\s*"
    r"(?=(?:m[1-9][0-9]?(?=\b|[x×])|#|\bno\.|clearance\b|counterbored\b|"
    r"countersunk\b|holes?\b|bores?\b|mounting\b|threaded\b|through\b))",
    re.IGNORECASE,
)
_METRIC_THREAD_RE = re.compile(
    r"^m[1-9][0-9]?(?:x[0-9]+(?:p[0-9]+)?)?$"
)
_METRIC_PITCH_NOTATION_RE = re.compile(
    r"\bm([1-9][0-9]?)\s*[x×]\s*([0-9]+)[.,]([0-9]+)\b",
    re.IGNORECASE,
)
_FASTENER_NOTATION_RE = re.compile(
    r"(?:#|\bno\.)\s*([0-9]{1,2})(?:\s*-\s*([1-9][0-9]{0,2}))?\b",
    re.IGNORECASE,
)
_FASTENER_SIZE_RE = re.compile(r"^number[0-9]{1,2}(?:t[1-9][0-9]{0,2})?$")
_CAMEL_BOUNDARY_RE = re.compile(
    r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])"
)
_SYMBOL_TRANSLATION = str.maketrans(
    {
        "Ø": " diameter ",
        "ø": " diameter ",
        "Φ": " diameter ",
        "φ": " diameter ",
        "ϕ": " diameter ",
        "⌀": " diameter ",
        "×": "x",
    }
)
_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "for",
        "from",
        "in",
        "of",
        "on",
        "the",
        "to",
        "with",
    }
)
_NUMBER_WORDS = (
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
)
_EXPANSIONS: Mapping[str, tuple[str, ...]] = {
    "bore": ("hole",),
    "box": ("case", "enclosure"),
    "bracket": ("mount", "mounting"),
    "case": ("box", "enclosure"),
    "circular": ("round",),
    "enclosure": ("box", "case"),
    "hole": ("bore",),
    "mount": ("bracket", "mounting"),
    "mounting": ("bracket", "mount"),
    "round": ("circular",),
    **{str(index): (word,) for index, word in enumerate(_NUMBER_WORDS)},
    **{word: (str(index),) for index, word in enumerate(_NUMBER_WORDS)},
}
_QUANTITIES: Mapping[str, str] = {
    **{str(index): str(index) for index in range(len(_NUMBER_WORDS))},
    **{word: str(index) for index, word in enumerate(_NUMBER_WORDS)},
}
_HOLE_MODIFIERS = frozenset(
    {
        "clearance",
        "counterbored",
        "countersunk",
        "mount",
        "mounting",
        "threaded",
        "through",
    }
)
_QUANTITY_NEGATIONS = frozenset({"no", "not", "without"})
_GENERIC_FALLBACK_TERMS = frozenset(
    {
        "additive",
        "cad",
        "cnc",
        "default",
        "design",
        "fabricating",
        "fabrication",
        "geometric",
        "geometry",
        "machine",
        "machining",
        "manufacture",
        "manufacturing",
        "mm",
        "model",
        "part",
        "print",
        "printing",
        "prototype",
        "prototyping",
        "recipe",
        "subtractive",
        "template",
        "3d",
    }
)
_PROCESS_FAMILY_BY_TERM: Mapping[str, str] = {
    "additive": "additive",
    "fdm": "additive",
    "fff": "additive",
    "printing": "additive",
    "sla": "additive",
    "sls": "additive",
    "cnc": "subtractive",
    "lathe": "subtractive",
    "machined": "subtractive",
    "machining": "subtractive",
    "milled": "subtractive",
    "milling": "subtractive",
    "subtractive": "subtractive",
}
_PROCESS_NEGATIONS = frozenset({"no", "non", "not", "without"})
_PROCESS_CONJUNCTIONS = frozenset(
    {"also", "and", "followed", "plus", "then", "with"}
)
_PROCESS_NEGATION_FILLERS = frozenset(
    {
        "a",
        "about",
        "an",
        "any",
        "for",
        "need",
        "of",
        "on",
        "the",
        "use",
        "using",
    }
)
_PROCESS_NEGATION_JOINERS = frozenset({"and", "or"})
_RECORD_COLUMNS = (
    "recipe_json",
    "record_json",
    "payload_json",
    "recipe",
    "record",
    "payload",
    "data",
)
_NORMALIZED_TABLES = frozenset(
    {
        "recipe_records",
        "recipe_stats",
        "recipe_compatibility_tags",
    }
)
_COMPACT_METADATA_COLUMNS = frozenset(
    {
        "intent_description",
        "tags",
        "pass_count",
        "verified_pass_count",
        "fail_count",
        "verified_fail_count",
        "is_default",
        "telemetry_source_sha256",
    }
)


class RecipeQuery(FrozenModel):
    part_family: CanonicalToken
    required_interfaces: tuple[CanonicalToken, ...] = Field(default=(), max_length=32)
    required_features: tuple[CanonicalToken, ...] = Field(default=(), max_length=32)
    required_processes: tuple[CanonicalToken, ...] = Field(default=(), max_length=32)
    parameters: dict[str, Any] = Field(default_factory=dict, max_length=32)

    @field_validator("required_interfaces", "required_features", "required_processes")
    @classmethod
    def canonical_sets(cls, value: tuple[str, ...], info) -> tuple[str, ...]:
        return _sorted_unique(value, info.field_name)


@dataclass(frozen=True)
class RetrievalCandidate:
    recipe_id: str
    compatibility_score: int
    measured_pass_count: int


@dataclass(frozen=True)
class RetrievalResult:
    feature_disabled: bool
    candidates: tuple[RetrievalCandidate, ...]


@dataclass(frozen=True)
class _StoredRecipe:
    record: RecipeRecord
    document: Mapping[str, float]
    pass_count: int
    fail_count: int
    is_default: bool


def _stem(token: str) -> str:
    """Apply only conservative English suffix rules needed by CAD briefs."""

    if len(token) > 4 and token.endswith("ies"):
        return f"{token[:-3]}y"
    if len(token) > 4 and token.endswith(
        ("ches", "shes", "sses", "xes", "zes")
    ):
        return token[:-2]
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _is_noise_token(token: str) -> bool:
    return token in _STOP_WORDS or (
        len(token) == 1 and token.isalpha() and token != "x"
    )


def _normalize_for_tokens(value: str) -> str:
    """Normalize bounded user text before it becomes a cache key."""

    bounded = value[:MAX_BRIEF_CHARS]
    separated = _CAMEL_BOUNDARY_RE.sub(" ", bounded)
    canonical_multipliers = _COUNT_MULTIPLIER_NOTATION_RE.sub(
        r"\1x ", separated
    )
    canonical_fasteners = _FASTENER_NOTATION_RE.sub(
        lambda match: (
            f" number{match.group(1)}"
            + (f"t{match.group(2)}" if match.group(2) else "")
            + " "
        ),
        canonical_multipliers,
    )
    canonical_threads = _METRIC_PITCH_NOTATION_RE.sub(
        r"m\1x\2p\3", canonical_fasteners
    )
    translated = canonical_threads.translate(_SYMBOL_TRANSLATION)
    decomposed = unicodedata.normalize("NFKD", translated)
    without_marks = "".join(
        character for character in decomposed if not unicodedata.combining(character)
    )
    return without_marks.casefold()[:MAX_BRIEF_CHARS]


@lru_cache(maxsize=512)
def _cached_token_weight_items(
    normalized: str, expand: bool
) -> tuple[tuple[str, float], ...]:
    """Return immutable token weights so callers never share cached mutation."""

    result: Counter[str] = Counter()
    atomic_tokens: list[str] = []
    preferred_terms: set[str] = set()
    accepted_terms = 0

    for compound in _TOKEN_RE.findall(normalized):
        parts = re.split(r"[_-]", compound)
        meaningful_parts = tuple(
            part for part in parts if not _is_noise_token(part)
        )
        if len(parts) > 1:
            compound_token = ((compound, False),) if meaningful_parts else ()
            tokens = (*compound_token, *((part, True) for part in parts))
        else:
            tokens = ((compound, True),)
        for token, is_atomic in tokens:
            if _is_noise_token(token):
                continue
            if accepted_terms >= MAX_QUERY_TERMS:
                break
            accepted_terms += 1
            if is_atomic:
                atomic_tokens.append(token)
            result[token] += 1.0
            stemmed = _stem(token)
            if stemmed != token:
                result[stemmed] += 0.75
                preferred_terms.add(stemmed)
            if expand:
                for synonym in _EXPANSIONS.get(stemmed, ()):
                    result[synonym] += 0.35
        if accepted_terms >= MAX_QUERY_TERMS:
            break
    for index, quantity in enumerate(atomic_tokens):
        canonical_quantity = _QUANTITIES.get(quantity)
        if canonical_quantity is None:
            multiplier = _COUNT_MULTIPLIER_RE.fullmatch(quantity)
            if multiplier is None:
                continue
            canonical_quantity = multiplier.group(1)
        is_negated = (
            index > 0 and atomic_tokens[index - 1] in _QUANTITY_NEGATIONS
        )
        modifier_count = 0
        for feature in atomic_tokens[index + 1 : index + 4]:
            stemmed_feature = _stem(feature)
            if stemmed_feature in {"bore", "hole"}:
                compound = f"{canonical_quantity}_hole"
                if is_negated:
                    compound = f"not_{compound}"
                result[compound] = min(result[compound] + 1.5, 3.0)
                preferred_terms.add(compound)
                break
            if (
                feature in _HOLE_MODIFIERS
                or stemmed_feature in _HOLE_MODIFIERS
                or _METRIC_THREAD_RE.fullmatch(feature)
                or _FASTENER_SIZE_RE.fullmatch(feature)
            ) and modifier_count < 2:
                modifier_count += 1
                continue
            break
    if len(result) > MAX_QUERY_TERMS:
        strongest = sorted(
            result.items(),
            key=lambda item: (
                -int(item[0] in preferred_terms),
                -item[1],
                item[0],
            ),
        )[:MAX_QUERY_TERMS]
        return tuple(sorted(strongest))
    return tuple(sorted(result.items()))


def _token_weights(value: Any, *, expand: bool = False) -> Counter[str]:
    if not isinstance(value, str) or not value:
        return Counter()
    normalized = _normalize_for_tokens(value)
    return Counter(dict(_cached_token_weight_items(normalized, expand)))


def _add_weighted(target: Counter[str], value: Any, weight: float) -> None:
    for token, count in _token_weights(value).items():
        target[token] += count * weight


def _json_value(value: Any) -> Any:
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError, RecursionError):
        return None


def _record_from_row(row: Mapping[str, Any]) -> RecipeRecord | None:
    candidates: list[Any] = []
    for column in _RECORD_COLUMNS:
        if column in row:
            value = row[column]
            if isinstance(value, bytes) and len(value) > MAX_RECORD_PAYLOAD_BYTES:
                return None
            if (
                isinstance(value, str)
                and (
                    len(value) > MAX_RECORD_PAYLOAD_BYTES
                    or len(value.encode("utf-8")) > MAX_RECORD_PAYLOAD_BYTES
                )
            ):
                return None
            candidates.append(value)

    # Also support Track 6 schemas that store each top-level recipe field in a
    # column.  Nested objects are decoded individually below.
    if "recipe_id" in row:
        field_values: dict[str, Any] = {}
        structured_fields = {
            "compatibility",
            "execution_policy",
            "expected_outputs",
            "license",
            "parameters",
            "provenance",
            "rejection_reasons",
            "source",
            "validation_history",
        }
        for field in RecipeRecord.model_fields:
            if field not in row:
                continue
            value = row[field]
            if field in structured_fields:
                decoded = _json_value(value)
                value = value if decoded is None else decoded
            field_values[field] = value
        candidates.append(field_values)

    validated: list[RecipeRecord] = []
    for candidate in candidates:
        decoded = _json_value(candidate)
        candidate = candidate if decoded is None else decoded
        if isinstance(candidate, Mapping) and isinstance(candidate.get("recipe"), Mapping):
            candidate = candidate["recipe"]
        if not isinstance(candidate, Mapping):
            continue
        try:
            # Strict models intentionally reject Python lists for tuple fields,
            # while their JSON contract correctly accepts JSON arrays.
            validated.append(RecipeRecord.model_validate_json(json.dumps(candidate)))
        except (TypeError, ValueError, OverflowError, RecursionError):
            continue
    if not validated or any(record != validated[0] for record in validated[1:]):
        return None
    return validated[0]


def _bounded_tags(values: Any) -> tuple[str, ...]:
    if not isinstance(values, (list, tuple)):
        return ()
    tags: list[str] = []
    seen: set[tuple[tuple[str, float], ...]] = set()
    remaining_chars = MAX_TAG_CHARS
    for item in values:
        if len(tags) >= MAX_TAG_ITEMS or remaining_chars <= 0:
            break
        if not isinstance(item, str):
            continue
        item = item.strip()
        if not item:
            continue
        identity = tuple(sorted(_token_weights(item).items()))
        if not identity:
            continue
        if identity in seen:
            continue
        if len(item) > remaining_chars:
            continue
        if identity:
            tags.append(item)
            seen.add(identity)
            remaining_chars -= len(item)
    return tuple(tags)


def _tags_from_row(row: Mapping[str, Any]) -> tuple[str, ...]:
    raw = row.get("tags")
    bounded_raw = raw[:MAX_TAG_CHARS] if isinstance(raw, (str, bytes)) else raw
    decoded = _json_value(bounded_raw)
    if isinstance(decoded, list):
        return _bounded_tags(decoded)
    if isinstance(raw, str):
        # An oversized/truncated JSON array is malformed metadata, not a CSV
        # tag containing JSON punctuation.
        if raw.lstrip().startswith("["):
            return ()
        return _bounded_tags(re.split(r"[,;]", bounded_raw))
    return ()


def _nonnegative_count(row: Mapping[str, Any], *names: str) -> int | None:
    values: list[int] = []
    for name in names:
        if name not in row or row[name] is None:
            continue
        value = row.get(name)
        if isinstance(value, bool):
            raise ValueError(f"{name} must be a nonnegative integer")
        if isinstance(value, int) and value >= 0:
            values.append(value)
            continue
        elif (
            isinstance(value, str)
            and len(value) <= 18
            and value.isascii()
            and value.isdigit()
        ):
            try:
                values.append(int(value))
                continue
            except ValueError:
                pass
        raise ValueError(f"{name} must be a nonnegative integer")
    if not values:
        return None
    if len(set(values)) != 1:
        raise ValueError("conflicting telemetry count aliases")
    return values[0]


def _stored_recipe(row: Mapping[str, Any]) -> _StoredRecipe | None:
    record = _record_from_row(row)
    if record is None or record.admission_status != "admitted":
        return None

    document: Counter[str] = Counter()
    _add_weighted(document, row.get("intent_description"), 8.0)
    tags = _tags_from_row(row)
    for tag in tags:
        _add_weighted(document, tag, 6.0)
    _add_weighted(document, record.display_name, 5.0)
    _add_weighted(document, record.compatibility.part_family, 7.0)
    for value in record.compatibility.features:
        _add_weighted(document, value, 5.0)
    for value in record.compatibility.interface_kinds:
        _add_weighted(document, value, 4.0)
    for parameter in record.parameters:
        _add_weighted(document, parameter.key, 3.0)
    for value in record.compatibility.processes:
        _add_weighted(document, value, 2.0)

    telemetry_matches_source = (
        "telemetry_source_sha256" not in row
        or row.get("telemetry_source_sha256") == record.source.sha256
    )
    try:
        pass_count = (
            _nonnegative_count(row, "pass_count", "verified_pass_count")
            if telemetry_matches_source
            else None
        )
        fail_count = (
            _nonnegative_count(row, "fail_count", "verified_fail_count")
            if telemetry_matches_source
            else None
        )
    except ValueError:
        return None
    if pass_count is None:
        pass_count = sum(
            validation.recipe_id == record.recipe_id
            and validation.recipe_source_sha256 == record.source.sha256
            for validation in record.validation_history
        )
    if fail_count is None:
        # The v1 schema intentionally represents measured PASS records only.
        fail_count = 0

    explicit_default = row.get("is_default") in (1, True, "1", "true", "TRUE")
    is_default = explicit_default or any(
        tag.casefold() in {"default", "template"} for tag in tags
    )
    return _StoredRecipe(
        record=record,
        document=MappingProxyType(dict(document)),
        pass_count=pass_count,
        fail_count=fail_count,
        is_default=is_default,
    )


def _table_names(connection: Any) -> frozenset[str]:
    return frozenset(
        row["name"]
        for row in connection.execute(
            "SELECT name FROM sqlite_schema WHERE type = 'table'"
        ).fetchall()
        if isinstance(row["name"], str)
    )


def _normalized_rows(connection: Any) -> list[dict[str, Any]] | None:
    raw_rows = connection.execute(
        """
        SELECT
            records.recipe_id AS stored_recipe_id,
            records.record_json,
            records.source_sha256 AS telemetry_source_sha256,
            records.display_name AS intent_description,
            stats.pass_count,
            stats.attempt_count,
            (
                SELECT count(*)
                FROM recipe_records AS duplicate_records
                WHERE duplicate_records.recipe_id = records.recipe_id
            ) AS record_row_count,
            (
                SELECT count(*)
                FROM recipe_stats AS duplicate_stats
                WHERE duplicate_stats.recipe_id = records.recipe_id
            ) AS stats_row_count
        FROM recipe_records AS records
        JOIN recipe_stats AS stats USING (recipe_id)
        WHERE records.admission_status = 'admitted'
          AND length(CAST(records.record_json AS BLOB)) <= ?
          AND length(CAST(records.display_name AS BLOB)) <= ?
        ORDER BY records.recipe_id
        LIMIT ?
        """,
        (
            MAX_RECORD_PAYLOAD_BYTES,
            MAX_BRIEF_CHARS,
            MAX_DATABASE_RECIPES + 1,
        ),
    ).fetchall()
    if len(raw_rows) > MAX_DATABASE_RECIPES:
        return None

    result: list[dict[str, Any]] = []
    for raw_row in raw_rows:
        row = dict(raw_row)
        if row.get("record_row_count") != 1 or row.get("stats_row_count") != 1:
            continue
        stored_recipe_id = row.get("stored_recipe_id")
        if not isinstance(stored_recipe_id, str):
            continue
        pass_count = row.get("pass_count")
        attempt_count = row.get("attempt_count")
        if (
            isinstance(pass_count, bool)
            or not isinstance(pass_count, int)
            or isinstance(attempt_count, bool)
            or not isinstance(attempt_count, int)
            or pass_count < 0
            or attempt_count < pass_count
        ):
            continue
        tag_rows = connection.execute(
            """
            SELECT DISTINCT tag
            FROM recipe_compatibility_tags
            WHERE recipe_id = ?
              AND typeof(tag) = 'text'
              AND length(CAST(tag AS BLOB)) <= ?
            ORDER BY tag
            LIMIT ?
            """,
            (stored_recipe_id, MAX_TAG_CHARS, MAX_TAG_ROWS_SCANNED + 1),
        ).fetchall()
        row["tags"] = [tag_row["tag"] for tag_row in tag_rows]
        row["fail_count"] = attempt_count - pass_count
        row["_normalized_authoritative"] = True
        result.append(row)
    return result


def _compact_rows(connection: Any) -> list[dict[str, Any]] | None:
    columns = frozenset(
        row["name"]
        for row in connection.execute("PRAGMA table_info(recipes)").fetchall()
        if isinstance(row["name"], str)
    )
    allowed_columns = (
        set(_RECORD_COLUMNS)
        | set(_COMPACT_METADATA_COLUMNS)
        | set(RecipeRecord.model_fields)
    )
    selected = sorted(columns & allowed_columns)
    payload_columns = set(_RECORD_COLUMNS) & set(selected)
    if len(payload_columns) > 1:
        return None
    if not selected or not (
        set(_RECORD_COLUMNS) & set(selected) or "recipe_id" in selected
    ):
        return None
    projection = ", ".join(f'"{column}"' for column in selected)
    length_limits: dict[str, int] = {
        column: MAX_RECORD_PAYLOAD_BYTES
        for column in (
            set(_RECORD_COLUMNS)
            | {
                "compatibility",
                "execution_policy",
                "expected_outputs",
                "license",
                "parameters",
                "provenance",
                "rejection_reasons",
                "source",
                "validation_history",
            }
        )
        if column in selected
    }
    if "display_name" in selected:
        length_limits["display_name"] = MAX_BRIEF_CHARS
    if "intent_description" in selected:
        length_limits["intent_description"] = MAX_BRIEF_CHARS
    if "tags" in selected:
        length_limits["tags"] = MAX_TAG_CHARS
    predicates = [
        f'("{column}" IS NULL OR length(CAST("{column}" AS BLOB)) <= ?)'
        for column in sorted(length_limits)
    ]
    where_clause = f" WHERE {' AND '.join(predicates)}" if predicates else ""
    parameters = [length_limits[column] for column in sorted(length_limits)]
    parameters.append(MAX_DATABASE_RECIPES + 1)
    rows = connection.execute(
        f"SELECT {projection} FROM recipes{where_clause} LIMIT ?",  # noqa: S608
        tuple(parameters),
    ).fetchall()
    if len(rows) > MAX_DATABASE_RECIPES:
        return None
    result: list[dict[str, Any]] = []
    for row in rows:
        mapped = dict(row)
        if "recipe_id" in mapped:
            mapped["stored_recipe_id"] = mapped["recipe_id"]
        result.append(mapped)
    return result


class _CatalogUnavailable(Exception):
    """Transient catalog access failure that must never be cached."""


def _stat_fingerprint(path: Path) -> _FileFingerprint:
    before = path.stat()
    with path.open("rb") as stream:
        prefix = stream.read(100)
        stream.seek(max(0, before.st_size - 64))
        suffix = stream.read(64)
    after = path.stat()
    before_metadata = (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    )
    after_metadata = (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    )
    if before_metadata != after_metadata:
        raise OSError("catalog changed while it was fingerprinted")
    # SQLite increments its database-header change counter for rollback-journal
    # commits. WAL commits append frames, while WAL resets change the header
    # salts and overwrite the tail. These bounded anchors therefore cover valid
    # SQLite writes even if size and mtime are restored by an external actor.
    # SQLite can touch the database mtime while a read-only pool establishes WAL
    # mode. Content identity is the stable cache contract; the header/tail
    # anchors still change for rollback-journal commits and WAL is fingerprinted
    # separately. Keep the tuple shape stable, but exclude mtime from identity so
    # one logical cache miss opens exactly one pool.
    return (*before_metadata[:3], 0, prefix, suffix)


def _catalog_fingerprint(path: Path) -> _CatalogFingerprint | None:
    try:
        if path.is_symlink():
            return None
        resolved = path.resolve(strict=True)
        database = _stat_fingerprint(resolved)
        wal_path = resolved.with_name(f"{resolved.name}-wal")
        try:
            wal = _stat_fingerprint(wal_path)
        except FileNotFoundError:
            wal = None
    except (OSError, RuntimeError):
        return None
    return (resolved, database, wal)


def _load_stored_recipes_uncached(path: Path) -> tuple[_StoredRecipe, ...]:
    try:
        if path.is_symlink():
            return ()
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return ()
    pool: SQLiteConnectionPool | None = None
    stored_by_id: dict[str, _StoredRecipe] = {}
    ambiguous_ids: set[str] = set()
    try:
        pool = SQLiteConnectionPool(resolved, max_connections=1)
        with pool.transaction(mode="read") as connection:
            tables = _table_names(connection)
            normalized_present = tables & _NORMALIZED_TABLES
            if normalized_present:
                if normalized_present != _NORMALIZED_TABLES:
                    return ()
                rows = _normalized_rows(connection)
            elif "recipes" in tables:
                rows = _compact_rows(connection)
            else:
                return ()
            if rows is None:
                return ()

        for sqlite_row in rows:
            try:
                row = dict(sqlite_row)
                candidate = _stored_recipe(row)
            except RecursionError:
                continue
            if candidate is None:
                continue

            recipe_id = candidate.record.recipe_id
            stored_recipe_id = row.get("stored_recipe_id")
            if stored_recipe_id is not None and stored_recipe_id != recipe_id:
                continue
            telemetry_source = row.get("telemetry_source_sha256")
            if (
                row.get("_normalized_authoritative") is True
                and telemetry_source != candidate.record.source.sha256
            ) or (
                row.get("_normalized_authoritative") is not True
                and telemetry_source is not None
                and telemetry_source != candidate.record.source.sha256
            ):
                continue
            if recipe_id in ambiguous_ids:
                continue
            current = stored_by_id.get(recipe_id)
            if current is not None and candidate != current:
                stored_by_id.pop(recipe_id, None)
                ambiguous_ids.add(recipe_id)
                continue
            if current is None:
                stored_by_id[recipe_id] = candidate
    except (OSError, RecipeDatabaseError) as exc:
        raise _CatalogUnavailable from exc
    finally:
        if pool is not None:
            pool.close()

    return tuple(stored_by_id[recipe_id] for recipe_id in sorted(stored_by_id))


class _StoredRecipeCache:
    """Bounded catalog cache that adopts the fingerprint produced by its read."""

    def __init__(self) -> None:
        self._entries: OrderedDict[_CatalogFingerprint, tuple[_StoredRecipe, ...]] = (
            OrderedDict()
        )
        self._lock = RLock()

    def __call__(
        self,
        resolved: Path,
        database_fingerprint: _FileFingerprint,
        wal_fingerprint: _FileFingerprint | None,
    ) -> tuple[_StoredRecipe, ...]:
        key = (resolved, database_fingerprint, wal_fingerprint)
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None:
                self._entries.move_to_end(key)
                return cached

            stored = _load_stored_recipes_uncached(resolved)
            # Opening SQLite can establish WAL mode and legitimately change the
            # on-disk fingerprint. Cache under the post-read identity so the
            # caller's stability retry reuses this exact snapshot.
            stable_key = _catalog_fingerprint(resolved) or key
            self._entries[stable_key] = stored
            self._entries.move_to_end(stable_key)
            while len(self._entries) > CATALOG_CACHE_SIZE:
                self._entries.popitem(last=False)
            return stored

    def cache_clear(self) -> None:
        with self._lock:
            self._entries.clear()


_cached_stored_recipes = _StoredRecipeCache()


def _copy_stored_recipes(stored: tuple[_StoredRecipe, ...]) -> list[_StoredRecipe]:
    return [
        _StoredRecipe(
            record=item.record.model_copy(deep=True),
            document=item.document,
            pass_count=item.pass_count,
            fail_count=item.fail_count,
            is_default=item.is_default,
        )
        for item in stored
    ]


def _load_stored_recipes(path: Path) -> list[_StoredRecipe]:
    unavailable_failures = 0
    fingerprint_changes = 0
    while unavailable_failures < 2 and fingerprint_changes < 2:
        before = _catalog_fingerprint(path)
        if before is None:
            try:
                return _copy_stored_recipes(_load_stored_recipes_uncached(path))
            except _CatalogUnavailable:
                unavailable_failures += 1
                continue
        try:
            stored = _cached_stored_recipes(*before)
        except _CatalogUnavailable:
            unavailable_failures += 1
            continue
        if _catalog_fingerprint(path) == before:
            return _copy_stored_recipes(stored)
        fingerprint_changes += 1
    if unavailable_failures >= 2:
        return []
    try:
        return _copy_stored_recipes(_load_stored_recipes_uncached(path))
    except _CatalogUnavailable:
        return []


def _required_parameter_keys(required_parameters: list[str]) -> frozenset[str]:
    if not isinstance(required_parameters, list):
        raise TypeError("required_parameters must be a list of parameter names")
    if len(required_parameters) > 32:
        raise ValueError("required_parameters cannot contain more than 32 names")
    keys: set[str] = set()
    for value in required_parameters:
        if not isinstance(value, str):
            raise TypeError("required parameter names must be strings")
        if len(value) > 64 or not _PARAMETER_RE.fullmatch(value):
            raise ValueError(f"invalid required parameter name: {value!r}")
        if value in keys:
            raise ValueError(f"duplicate required parameter name: {value!r}")
        keys.add(value)
    return frozenset(keys)


def _positive_hole_counts(terms: Iterable[str]) -> frozenset[str]:
    return frozenset(token for token in terms if _QUANTITY_HOLE_RE.fullmatch(token))


def _negated_hole_counts(terms: Iterable[str]) -> frozenset[str]:
    return frozenset(
        match.group(1)
        for token in terms
        if (match := _NEGATED_QUANTITY_HOLE_RE.fullmatch(token)) is not None
    )


def _semantic_scores(
    query: Counter[str], candidates: list[_StoredRecipe]
) -> list[float]:
    if not query or not candidates:
        return [0.0] * len(candidates)
    document_frequency: Counter[str] = Counter()
    for candidate in candidates:
        document_frequency.update(candidate.document.keys())
    count = len(candidates)
    idf = {
        token: math.log((count + 1) / (frequency + 1)) + 1.0
        for token, frequency in document_frequency.items()
    }

    query_norm = math.sqrt(
        sum(
            (weight * idf.get(token, math.log(count + 1) + 1.0)) ** 2
            for token, weight in query.items()
        )
    )
    if query_norm == 0.0:
        return [0.0] * len(candidates)

    explicit_query_counts = _positive_hole_counts(query)
    negated_query_counts = _negated_hole_counts(query)
    scores: list[float] = []
    for candidate in candidates:
        document_norm = math.sqrt(
            sum((weight * idf[token]) ** 2 for token, weight in candidate.document.items())
        )
        if document_norm == 0.0:
            scores.append(0.0)
            continue
        dot_product = sum(
            query_weight
            * candidate.document.get(token, 0.0)
            * idf.get(token, math.log(count + 1) + 1.0) ** 2
            for token, query_weight in query.items()
        )
        score = max(0.0, min(1.0, dot_product / (query_norm * document_norm)))
        explicit_candidate_counts = _positive_hole_counts(candidate.document)
        negated_candidate_counts = _negated_hole_counts(candidate.document)
        if (
            (
                explicit_query_counts
                and explicit_candidate_counts
                and explicit_query_counts.isdisjoint(explicit_candidate_counts)
            )
            or not negated_query_counts.isdisjoint(explicit_candidate_counts)
            or not explicit_query_counts.isdisjoint(negated_candidate_counts)
        ):
            score = 0.0
        scores.append(score)
    return scores


def _has_discriminative_overlap(
    query: Counter[str], candidates: list[_StoredRecipe]
) -> bool:
    def is_generic(term: str) -> bool:
        parts = re.split(r"[_-]", term)
        meaningful_parts = tuple(
            part for part in parts if not _is_noise_token(part)
        )
        normalized_parts = (
            part[:-3]
            if len(part) > 5
            and part.endswith("ing")
            and part[:-3] in _GENERIC_FALLBACK_TERMS
            else _stem(part)
            for part in meaningful_parts
        )
        return bool(meaningful_parts) and all(
            part in _GENERIC_FALLBACK_TERMS for part in normalized_parts
        )

    meaningful_query = {term for term in query if not is_generic(term)}
    return bool(
        meaningful_query
        and any(meaningful_query & set(candidate.document) for candidate in candidates)
    )


def _process_families(terms: Iterable[str]) -> frozenset[str]:
    families: set[str] = set()
    for term in terms:
        for part in re.split(r"[_-]", term.casefold()):
            family = _PROCESS_FAMILY_BY_TERM.get(part)
            if family is not None:
                families.add(family)
    return frozenset(families)


def _query_process_constraints(
    brief: str,
) -> tuple[frozenset[str], frozenset[str], bool]:
    atomic_tokens: list[str] = []
    for compound in _TOKEN_RE.findall(_normalize_for_tokens(brief)):
        for part in re.split(r"[_-]", compound):
            atomic_tokens.append(part)
            if len(atomic_tokens) >= MAX_QUERY_TERMS:
                break
        if len(atomic_tokens) >= MAX_QUERY_TERMS:
            break
    positive: set[str] = set()
    negative: set[str] = set()
    positive_mentions: list[tuple[int, str]] = []
    negation_budget = 0
    negated_family: str | None = None
    extend_negation: str | None = None
    neutral_budget = 0
    neutral_family: str | None = None
    extend_neutral: str | None = None
    for index, token in enumerate(atomic_tokens):
        if (
            token == "not"
            and index + 1 < len(atomic_tokens)
            and atomic_tokens[index + 1] == "only"
        ):
            continue
        starts_neutral_phrase = (
            token == "no"
            and index + 1 < len(atomic_tokens)
            and atomic_tokens[index + 1] == "preference"
        ) or (
            token == "not"
            and index + 1 < len(atomic_tokens)
            and atomic_tokens[index + 1] == "sure"
        )
        if starts_neutral_phrase:
            neutral_budget = 1
            neutral_family = None
            extend_neutral = None
            negation_budget = 0
            negated_family = None
            extend_negation = None
            continue
        if index > 0 and (
            (token == "preference" and atomic_tokens[index - 1] == "no")
            or (token == "sure" and atomic_tokens[index - 1] == "not")
        ):
            continue
        if token in _PROCESS_NEGATIONS:
            negation_budget = 2
            negated_family = None
            extend_negation = None
            neutral_budget = 0
            neutral_family = None
            extend_neutral = None
            continue
        family = _PROCESS_FAMILY_BY_TERM.get(token)
        if family is None:
            if neutral_family is not None:
                if (
                    extend_neutral == "and"
                    and token in {"need", "use", "using"}
                    and index > 0
                    and atomic_tokens[index - 1] == "and"
                ):
                    neutral_budget = 0
                    neutral_family = None
                    extend_neutral = None
                elif token in _PROCESS_NEGATION_JOINERS:
                    extend_neutral = token
                elif token not in _PROCESS_NEGATION_FILLERS:
                    neutral_budget = 0
                    neutral_family = None
                    extend_neutral = None
            elif neutral_budget and token not in _PROCESS_NEGATION_FILLERS:
                neutral_budget -= 1
            if negated_family is not None:
                if (
                    extend_negation == "and"
                    and token in {"need", "use", "using"}
                    and index > 0
                    and atomic_tokens[index - 1] == "and"
                ):
                    negation_budget = 0
                    negated_family = None
                    extend_negation = None
                elif token in _PROCESS_NEGATION_JOINERS:
                    extend_negation = token
                elif token not in _PROCESS_NEGATION_FILLERS:
                    negation_budget = 0
                    negated_family = None
                    extend_negation = None
            elif negation_budget and token not in _PROCESS_NEGATION_FILLERS:
                negation_budget -= 1
            continue
        is_neutralized = (
            (neutral_family is None and neutral_budget > 0)
            or neutral_family == family
            or extend_neutral is not None
        )
        if is_neutralized:
            neutral_budget = 0
            neutral_family = family
            extend_neutral = None
            continue
        neutral_budget = 0
        neutral_family = None
        extend_neutral = None
        is_negated = (
            (negated_family is None and negation_budget > 0)
            or negated_family == family
            or extend_negation is not None
        )
        if is_negated:
            negative.add(family)
            negated_family = family
            extend_negation = None
            continue
        negation_budget = 0
        negated_family = None
        extend_negation = None
        positive.add(family)
        positive_mentions.append((index, family))

    positive.difference_update(negative)
    require_all = False
    for (left_index, left_family), (right_index, right_family) in zip(
        positive_mentions, positive_mentions[1:]
    ):
        if left_family == right_family:
            continue
        connector_tokens = set(atomic_tokens[left_index + 1 : right_index])
        if "or" not in connector_tokens and (
            connector_tokens & _PROCESS_CONJUNCTIONS
        ):
            require_all = True
            break
    return frozenset(positive), frozenset(negative), require_all


def retrieve_candidates(
    brief: str, required_parameters: list[str], limit: int = 5
) -> list[Recipe]:
    """Return the best admitted recipes for a text brief and CAD interface.

    Required parameter names are hard capability gates.  Semantic mismatch is
    allowed to fall back to an explicitly marked default (or the most reliable
    compatible recipe), but an incompatible recipe is never returned.
    """

    if not isinstance(brief, str):
        raise TypeError("brief must be a string")
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not 1 <= limit <= 100
    ):
        raise ValueError("retrieval limit must be an integer from 1 through 100")
    required = _required_parameter_keys(required_parameters)
    query_tokens = _token_weights(brief, expand=True)
    positive_query_counts = _positive_hole_counts(query_tokens)
    negated_query_counts = _negated_hole_counts(query_tokens)
    (
        positive_process_families,
        negative_process_families,
        require_all_process_families,
    ) = _query_process_constraints(brief)

    compatible: list[_StoredRecipe] = []
    for candidate in _load_stored_recipes(DB_PATH):
        exposed = {parameter.key for parameter in candidate.record.parameters}
        if not required <= exposed:
            continue
        positive_candidate_counts = _positive_hole_counts(candidate.document)
        negated_candidate_counts = _negated_hole_counts(candidate.document)
        if not negated_query_counts.isdisjoint(
            positive_candidate_counts
        ) or not positive_query_counts.isdisjoint(negated_candidate_counts):
            continue
        candidate_process_families = _process_families(
            candidate.record.compatibility.processes
        )
        if (
            negative_process_families
            and candidate_process_families
            and not negative_process_families.isdisjoint(
                candidate_process_families
            )
        ):
            continue
        if positive_process_families:
            if not candidate_process_families:
                continue
            if require_all_process_families:
                if not positive_process_families <= candidate_process_families:
                    continue
            elif positive_process_families.isdisjoint(
                candidate_process_families
            ):
                continue
        compatible.append(candidate)
    if not compatible:
        return []

    semantic_scores = _semantic_scores(query_tokens, compatible)
    fallback_mode = not _has_discriminative_overlap(query_tokens, compatible)
    ranked: list[tuple[tuple[Any, ...], RecipeRecord]] = []
    for candidate, semantic_score in zip(compatible, semantic_scores, strict=True):
        telemetry_denominator = candidate.pass_count + candidate.fail_count + 1
        reliability = Fraction(candidate.pass_count, telemetry_denominator)
        semantic_micro = int((semantic_score * SCORE_SCALE) + 0.5)
        final_score = Fraction(
            semantic_micro * candidate.pass_count, telemetry_denominator
        )
        if fallback_mode:
            key = (
                -int(candidate.is_default),
                -reliability,
                candidate.fail_count,
                -candidate.pass_count,
                -semantic_micro,
                candidate.record.recipe_id,
            )
        else:
            key = (
                -final_score,
                -semantic_micro,
                candidate.fail_count,
                -candidate.pass_count,
                candidate.record.recipe_id,
            )
        ranked.append((key, candidate.record))
    ranked.sort(key=lambda item: item[0])
    return [record.model_copy(deep=True) for _, record in ranked[:limit]]


class RecipeRetriever:
    def __init__(
        self,
        store: RecipeStore,
        *,
        feature: RecipeFeatureConfig | None = None,
    ) -> None:
        self._store = store
        self._feature = feature or RecipeFeatureConfig()

    def retrieve(self, query: RecipeQuery, *, limit: int = 10) -> RetrievalResult:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("retrieval limit must be an integer from 1 through 100")
        if not self._feature.enabled:
            # Disabled means no store read, so corrupt or quarantined data cannot leak.
            return RetrievalResult(feature_disabled=True, candidates=())

        required_interfaces = set(query.required_interfaces)
        required_features = set(query.required_features)
        required_processes = set(query.required_processes)
        ranked: list[RetrievalCandidate] = []
        for record in self._store.list():
            if record.admission_status != "admitted":
                continue
            signature = record.compatibility
            if signature.part_family != query.part_family:
                continue
            interfaces = set(signature.interface_kinds)
            features = set(signature.features)
            processes = set(signature.processes)
            if not (
                required_interfaces <= interfaces
                and required_features <= features
                and required_processes <= processes
            ):
                continue
            try:
                record.validate_parameters(query.parameters)
            except ValueError:
                continue
            exact_matches = sum(
                (
                    interfaces == required_interfaces,
                    features == required_features,
                    processes == required_processes,
                )
            )
            extras = (
                len(interfaces - required_interfaces)
                + len(features - required_features)
                + len(processes - required_processes)
            )
            score = 1_000 + (exact_matches * 100) - extras
            ranked.append(
                RetrievalCandidate(
                    recipe_id=record.recipe_id,
                    compatibility_score=score,
                    measured_pass_count=len(record.validation_history),
                )
            )
        ranked.sort(
            key=lambda candidate: (
                -candidate.compatibility_score,
                -candidate.measured_pass_count,
                candidate.recipe_id,
            )
        )
        return RetrievalResult(feature_disabled=False, candidates=tuple(ranked[:limit]))

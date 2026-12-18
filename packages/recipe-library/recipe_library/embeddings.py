"""Local lexical and vector search for the recipe library.

The module deliberately has no mandatory third-party dependencies.  It builds a
small BM25/TF-IDF index in SQLite and can optionally persist vectors produced by
an injected local embedding backend.  When no backend is available, every
public search API continues to use the lexical index.

The SQLite objects created here are private to this module; callers only need
to provide an open :class:`sqlite3.Connection`.
"""

from __future__ import annotations

import hashlib
import heapq
import itertools
import json
import logging
import math
import sqlite3
import struct
import threading
import unicodedata
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Any,
    Iterable,
    Iterator,
    Mapping,
    Protocol,
    Sequence,
    runtime_checkable,
)


LOGGER = logging.getLogger(__name__)

SCHEMA_VERSION = 1
TOKENIZER_VERSION = 1

_MAX_QUERY_TOKENS = 256
_MAX_QUERY_TERM_FREQUENCY = 1_024
_MAX_QUERY_CHARACTERS = 100_000
_MAX_VECTOR_DIMENSIONS = 1_000_000
_MODEL_FINGERPRINT_CHUNK_SIZE = 1024 * 1024
_SENTENCE_TRANSFORMER_ADAPTER_VERSION = 1
_SAVEPOINT_IDS = itertools.count()
_LOGGED_FAILURE_LIMIT = 256
_LOGGED_FAILURES: set[tuple[int, str, str, str]] = set()
_LOGGED_FAILURES_LOCK = threading.Lock()

__all__ = [
    "EmbeddingBackend",
    "LocalSentenceTransformerBackend",
    "SearchDocument",
    "SearchResult",
    "cosine_similarity",
    "generate_query_search_scores",
    "initialize_search_schema",
    "load_local_sentence_transformer",
    "normalize_text",
    "rebuild_search_index",
    "search_recipes",
    "tokenize",
]


def _log_failure_once(
    level: int,
    *,
    key: str,
    message: str,
    error: Exception,
) -> None:
    error_name = f"{type(error).__module__}.{type(error).__qualname__}"
    error_text = str(error)[:240]
    token = (level, key, error_name, error_text)
    with _LOGGED_FAILURES_LOCK:
        if token in _LOGGED_FAILURES:
            return
        if len(_LOGGED_FAILURES) >= _LOGGED_FAILURE_LIMIT:
            return
        _LOGGED_FAILURES.add(token)
    LOGGER.log(level, "%s (%s: %s)", message, error_name, error_text)
    if error.__traceback__ is not None:
        LOGGER.debug(
            "%s traceback",
            message,
            exc_info=(type(error), error, error.__traceback__),
        )


def normalize_text(text: str | None) -> str:
    """Return deterministic, accent-insensitive text for lexical indexing.

    Punctuation and underscores are treated as token boundaries.  The function
    intentionally does not remove stop words or stem tokens: technical recipe
    terms such as ``case``, ``lid``, ``plate``, ``m3``, and one-letter part
    names must remain searchable without language-specific surprises.
    """

    if text is None or text == "":
        return ""
    if not isinstance(text, str):
        raise TypeError("text must be a string or None")

    compatibility_normalized = unicodedata.normalize("NFKC", text).casefold()
    decomposed = unicodedata.normalize("NFKD", compatibility_normalized)

    tokens: list[str] = []
    current: list[str] = []
    current_is_latin = False
    for character in decomposed:
        category = unicodedata.category(character)
        category_group = category[0]
        if category_group in {"L", "N"}:
            current.append(character)
            current_is_latin = (
                category_group == "L"
                and unicodedata.name(character, "").startswith("LATIN ")
            )
        elif category_group == "M" and current:
            if not current_is_latin:
                current.append(character)
        elif current:
            tokens.append("".join(current))
            current = []
            current_is_latin = False
    if current:
        tokens.append("".join(current))
    return " ".join(tokens)


def tokenize(text: str | None) -> tuple[str, ...]:
    """Tokenize *text*, preserving order and repeated terms."""

    normalized = normalize_text(text)
    return tuple(normalized.split()) if normalized else ()


def _finite_float(value: Any, *, label: str) -> float:
    try:
        number = float(value)
    except OverflowError as error:
        raise ValueError(f"{label} values must be finite") from error
    except (TypeError, ValueError) as error:
        raise TypeError(f"{label} values must be real numbers") from error
    if not math.isfinite(number):
        raise ValueError(f"{label} values must be finite")
    return number


def _dense_vector(vector: Sequence[float]) -> tuple[float, ...]:
    if isinstance(vector, (str, bytes, bytearray, Mapping, set, frozenset)):
        raise TypeError("vectors must be numeric sequences")
    if isinstance(vector, tuple) and len(vector) > _MAX_VECTOR_DIMENSIONS:
        raise ValueError("vector exceeds the supported dimension limit")
    if isinstance(vector, tuple) and all(type(value) is float for value in vector):
        if not all(math.isfinite(value) for value in vector):
            raise ValueError("vector values must be finite")
        return vector
    values = tuple(_finite_float(value, label="vector") for value in vector)
    if len(values) > _MAX_VECTOR_DIMENSIONS:
        raise ValueError("vector exceeds the supported dimension limit")
    return values


def _vector_state(vector: Sequence[float]) -> tuple[float, float, float]:
    scale = max((abs(value) for value in vector), default=0.0)
    if scale == 0.0:
        return 0.0, 0.0, 0.0
    scaled_norm = math.sqrt(
        math.fsum((value / scale) ** 2 for value in vector)
    )
    norm = scale * scaled_norm
    return scale, scaled_norm, norm


def _vector_norm(vector: Sequence[float]) -> float:
    return _vector_state(vector)[2]


def _scaled_cosine(
    left_values: Sequence[float],
    right_values: Sequence[float],
    pairs: Iterable[tuple[float, float]],
    *,
    left_state: tuple[float, float, float] | None = None,
    right_state: tuple[float, float, float] | None = None,
) -> float:
    left_scale, left_norm, _ = left_state or _vector_state(left_values)
    right_scale, right_norm, _ = right_state or _vector_state(right_values)
    if left_scale == 0.0 or right_scale == 0.0:
        return 0.0
    dot_product = math.fsum(
        (left_value / left_scale) * (right_value / right_scale)
        for left_value, right_value in pairs
    )
    similarity = dot_product / (left_norm * right_norm)
    if not math.isfinite(similarity):
        raise ValueError("cosine similarity is not finite")
    return max(-1.0, min(1.0, similarity))


def cosine_similarity(
    left: Sequence[float] | Mapping[str, float],
    right: Sequence[float] | Mapping[str, float],
) -> float:
    """Return cosine similarity for two dense sequences or sparse mappings.

    Zero vectors return ``0.0``.  Dense vectors must have equal dimensions;
    sparse vectors may contain different keys.  Non-finite input is rejected so
    corrupt embeddings cannot leak NaN values into rankings.
    """

    if isinstance(left, Mapping) or isinstance(right, Mapping):
        if not isinstance(left, Mapping) or not isinstance(right, Mapping):
            raise TypeError("both vectors must use the same representation")
        left_values = {
            key: _finite_float(value, label="vector") for key, value in left.items()
        }
        right_values = {
            key: _finite_float(value, label="vector") for key, value in right.items()
        }
        common_keys = left_values.keys() & right_values.keys()
        left_sequence = tuple(left_values.values())
        right_sequence = tuple(right_values.values())
        return _scaled_cosine(
            left_sequence,
            right_sequence,
            ((left_values[key], right_values[key]) for key in common_keys),
        )
    else:
        left_values = _dense_vector(left)
        right_values = _dense_vector(right)
        if len(left_values) != len(right_values):
            raise ValueError("vectors must have the same dimensions")
        return _scaled_cosine(
            left_values,
            right_values,
            zip(left_values, right_values),
        )


def _quantize_vector(
    vector: Sequence[float],
) -> tuple[bytes, tuple[float, ...], float]:
    values = _dense_vector(vector)
    if not values:
        return b"", (), 0.0
    packed = struct.pack(f"<{len(values)}f", *values)
    quantized = _unpack_vector(packed, len(values))
    norm = _vector_norm(quantized)
    if not math.isfinite(norm):
        raise ValueError("vector norm must be finite")
    return packed, quantized, norm


def _pack_vector(vector: Sequence[float]) -> tuple[bytes, int, float]:
    packed, quantized, norm = _quantize_vector(vector)
    return packed, len(quantized), norm


def _unpack_vector(blob: bytes, dimensions: int) -> tuple[float, ...]:
    if dimensions < 0 or dimensions > _MAX_VECTOR_DIMENSIONS:
        raise ValueError("stored vector has invalid dimensions")
    if len(blob) != dimensions * 4:
        raise ValueError("stored vector byte length does not match its dimensions")
    if dimensions == 0:
        return ()
    return _dense_vector(struct.unpack(f"<{dimensions}f", blob))


@dataclass(frozen=True, slots=True)
class SearchDocument:
    """A recipe record to add to the local search index."""

    recipe_id: str | int
    description: str
    keywords: Sequence[str] = ()

    def __post_init__(self) -> None:
        if self.recipe_id is None or str(self.recipe_id) == "":
            raise ValueError("recipe_id must be non-empty")
        if not isinstance(self.description, str):
            raise TypeError("description must be a string")
        if isinstance(
            self.keywords,
            (str, bytes, bytearray, Mapping, set, frozenset),
        ):
            raise TypeError("keywords must be a sequence of strings")
        try:
            keywords = tuple(self.keywords)
        except TypeError as error:
            raise TypeError("keywords must be a sequence of strings") from error
        if not all(isinstance(keyword, str) for keyword in keywords):
            raise TypeError("keywords must be a sequence of strings")
        object.__setattr__(self, "recipe_id", str(self.recipe_id))
        object.__setattr__(self, "keywords", keywords)


@dataclass(frozen=True, slots=True)
class SearchResult:
    """One deterministic recipe search result."""

    recipe_id: str
    score: float
    tfidf_score: float
    bm25_score: float
    vector_score: float | None
    matched_terms: tuple[str, ...]


@runtime_checkable
class EmbeddingBackend(Protocol):
    """Interface for an injected, local-only sentence embedding backend."""

    @property
    def backend_id(self) -> str:
        """Return a stable model/configuration identifier."""

    def encode(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        """Encode texts into equal-length dense vectors."""


class LocalSentenceTransformerBackend:
    """Adapter for an already loaded local ``SentenceTransformer`` model.

    ``backend_id`` must uniquely identify the exact immutable model and encoder
    configuration so persisted document vectors cannot outlive their space.
    """

    def __init__(
        self,
        model: Any,
        *,
        backend_id: str,
        batch_size: int = 32,
    ) -> None:
        if not isinstance(backend_id, str):
            raise TypeError("backend_id must be a string")
        if not backend_id.strip():
            raise ValueError("backend_id must be a non-empty string")
        if not isinstance(batch_size, int) or isinstance(batch_size, bool):
            raise TypeError("batch_size must be an integer")
        if batch_size <= 0:
            raise ValueError("batch_size must be greater than zero")
        if not callable(getattr(model, "encode", None)):
            raise TypeError("model must expose an encode method")
        self._model = model
        self._backend_id = backend_id.strip()
        self._batch_size = batch_size

    @property
    def backend_id(self) -> str:
        return self._backend_id

    def encode(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
        if isinstance(
            texts,
            (str, bytes, bytearray, Mapping, set, frozenset),
        ):
            raise TypeError("texts must be a sequence of strings")
        materialized = tuple(texts)
        if not all(isinstance(text, str) for text in materialized):
            raise TypeError("texts must contain only strings")
        if not materialized:
            return ()
        encoded = self._model.encode(
            list(materialized),
            batch_size=self._batch_size,
            show_progress_bar=False,
            convert_to_numpy=True,
            normalize_embeddings=True,
        )
        ordered = _ordered_backend_vectors(
            encoded,
            expected_count=len(materialized),
        )
        return tuple(_dense_vector(vector) for vector in ordered)


def _local_model_fingerprint(model_name_or_path: str) -> str:
    root = Path(model_name_or_path).expanduser().resolve(strict=True)
    root_is_file = root.is_file()
    if root_is_file:
        files = (root,)
    elif root.is_dir():
        files = tuple(sorted(path for path in root.rglob("*") if path.is_file()))
    else:
        raise ValueError("local model path must be a file or directory")
    if not files:
        raise ValueError("local model path contains no files")

    digest = hashlib.sha256()
    for path in files:
        relative_name = (
            path.name if root_is_file else path.relative_to(root).as_posix()
        )
        name = relative_name.encode("utf-8")
        digest.update(len(name).to_bytes(8, "big"))
        digest.update(name)
        before = path.stat()
        digest.update(before.st_size.to_bytes(16, "big"))
        with path.open("rb") as stream:
            while chunk := stream.read(_MODEL_FINGERPRINT_CHUNK_SIZE):
                digest.update(chunk)
        after = path.stat()
        if (
            before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
        ):
            raise RuntimeError("local model changed while it was fingerprinted")
    return digest.hexdigest()


def load_local_sentence_transformer(
    model_name_or_path: str,
    *,
    cache_folder: str | None = None,
    batch_size: int = 32,
    backend_id: str | None = None,
    strict: bool = False,
) -> LocalSentenceTransformerBackend | None:
    """Load a cached/local sentence transformer without network access.

    ``local_files_only=True`` is always passed to the optional dependency.  If
    the package or model is unavailable, ``None`` is returned so callers can
    use lexical search.  ``strict=True`` instead exposes the original failure.
    Direct local paths receive a content-derived identity.  A cached model alias
    must be paired with an explicit immutable ``backend_id`` such as a pinned
    model revision.  Older dependency versions that do not support offline
    loading are treated as unavailable; this function never retries with a
    network-capable call.
    """

    if not isinstance(model_name_or_path, str):
        raise TypeError("model_name_or_path must be a string")
    if not model_name_or_path.strip():
        raise ValueError("model_name_or_path must be a non-empty string")
    if cache_folder is not None and not isinstance(cache_folder, str):
        raise TypeError("cache_folder must be a string or None")
    if backend_id is not None and not isinstance(backend_id, str):
        raise TypeError("backend_id must be a string or None")
    if isinstance(backend_id, str) and not backend_id.strip():
        raise ValueError("backend_id must be non-empty")
    if not isinstance(batch_size, int) or isinstance(batch_size, bool):
        raise TypeError("batch_size must be an integer")
    if batch_size <= 0:
        raise ValueError("batch_size must be greater than zero")
    if not isinstance(strict, bool):
        raise TypeError("strict must be a boolean")
    try:
        import sentence_transformers
        from sentence_transformers import SentenceTransformer

        try:
            content_fingerprint = _local_model_fingerprint(model_name_or_path)
        except FileNotFoundError:
            if backend_id is None:
                raise ValueError(
                    "cached model aliases require an explicit immutable backend_id"
                ) from None
            model_identity = f"pinned:{backend_id.strip()}"
        else:
            model_identity = f"sha256:{content_fingerprint}"
            if backend_id is not None:
                model_identity += f":pinned:{backend_id.strip()}"
        library_version = getattr(sentence_transformers, "__version__", "unknown")
        stable_backend_id = (
            "sentence-transformers:"
            f"adapter-{_SENTENCE_TRANSFORMER_ADAPTER_VERSION}:"
            f"library-{library_version}:{model_identity}"
        )

        options: dict[str, Any] = {"local_files_only": True}
        if cache_folder is not None:
            options["cache_folder"] = cache_folder
        model = SentenceTransformer(model_name_or_path, **options)
        return LocalSentenceTransformerBackend(
            model,
            backend_id=stable_backend_id,
            batch_size=batch_size,
        )
    except Exception as error:
        if strict:
            raise
        failure_key = hashlib.sha256(
            f"{model_name_or_path}\0{backend_id}".encode(
                "utf-8", errors="backslashreplace"
            )
        ).hexdigest()
        _log_failure_once(
            logging.INFO,
            key=f"sentence-transformer-loader:{failure_key}",
            message=(
                "Local sentence-transformer model is unavailable; "
                "using lexical search"
            ),
            error=error,
        )
        return None


def _coerce_keywords(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,) if value else ()
    if isinstance(value, Sequence) and not isinstance(value, (bytes, bytearray)):
        keywords = tuple(value)
        if not all(isinstance(keyword, str) for keyword in keywords):
            raise TypeError("keywords must contain only strings")
        return tuple(keyword for keyword in keywords if keyword)
    raise TypeError("keywords must be a string, a sequence of strings, or None")


def _coerce_document(document: Any) -> SearchDocument:
    if isinstance(document, SearchDocument):
        return document
    if isinstance(document, Mapping):
        recipe_id = document.get("recipe_id")
        if recipe_id is None:
            recipe_id = document.get("id")
        description = document.get("description", "")
        keywords = document.get("keywords")
        if keywords is None:
            keywords = document.get("tags", ())
    elif isinstance(document, Sequence) and not isinstance(
        document, (str, bytes, bytearray)
    ):
        if len(document) not in (2, 3):
            raise ValueError("document sequences must contain 2 or 3 values")
        recipe_id, description = document[0], document[1]
        keywords = document[2] if len(document) == 3 else ()
    else:
        raise TypeError("documents must be SearchDocument, mapping, or sequence")

    if recipe_id is None:
        raise ValueError("document is missing recipe_id")
    if description is None:
        description = ""
    if not isinstance(description, str):
        raise TypeError("document description must be a string")
    return SearchDocument(
        recipe_id=str(recipe_id),
        description=description,
        keywords=_coerce_keywords(keywords),
    )


def _embedding_text(document: SearchDocument) -> str:
    parts = [document.description]
    parts.extend(document.keywords)
    return "\n".join(part for part in parts if part)


def _keywords_json(keywords: Sequence[str]) -> str:
    return json.dumps(tuple(keywords), ensure_ascii=False, separators=(",", ":"))


def _keywords_from_json(value: str) -> tuple[str, ...]:
    decoded = json.loads(value)
    if not isinstance(decoded, list) or not all(
        isinstance(keyword, str) for keyword in decoded
    ):
        raise ValueError("stored recipe keywords are invalid")
    return tuple(decoded)


@contextmanager
def _savepoint(connection: sqlite3.Connection) -> Iterator[None]:
    """Run a mutation atomically without committing the caller's transaction."""

    savepoint = f"recipe_search_{next(_SAVEPOINT_IDS)}"
    connection.execute(f"SAVEPOINT {savepoint}")
    try:
        yield
    except BaseException:
        try:
            connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
        except BaseException:
            LOGGER.error("Failed to roll back savepoint %s", savepoint, exc_info=True)
        try:
            connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        except BaseException:
            LOGGER.error("Failed to release savepoint %s", savepoint, exc_info=True)
        raise
    else:
        connection.execute(f"RELEASE SAVEPOINT {savepoint}")


_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS recipe_search_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS recipe_search_documents (
        recipe_id TEXT PRIMARY KEY,
        description TEXT NOT NULL,
        keywords_json TEXT NOT NULL,
        normalized_text TEXT NOT NULL,
        document_length REAL NOT NULL CHECK (document_length >= 0),
        tfidf_norm REAL NOT NULL CHECK (tfidf_norm >= 0),
        source_hash TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS recipe_search_terms (
        recipe_id TEXT NOT NULL,
        term TEXT NOT NULL,
        description_frequency INTEGER NOT NULL CHECK (description_frequency >= 0),
        keyword_frequency INTEGER NOT NULL CHECK (keyword_frequency >= 0),
        weighted_frequency REAL NOT NULL CHECK (weighted_frequency > 0),
        PRIMARY KEY (recipe_id, term),
        FOREIGN KEY (recipe_id)
            REFERENCES recipe_search_documents(recipe_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS recipe_search_terms_by_term
    ON recipe_search_terms(term, recipe_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS recipe_search_term_stats (
        term TEXT PRIMARY KEY,
        document_frequency INTEGER NOT NULL CHECK (document_frequency > 0),
        tfidf_idf REAL NOT NULL CHECK (tfidf_idf >= 0),
        bm25_idf REAL NOT NULL CHECK (bm25_idf >= 0)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS recipe_search_vectors (
        recipe_id TEXT PRIMARY KEY,
        backend_id TEXT NOT NULL,
        dimensions INTEGER NOT NULL CHECK (dimensions >= 0),
        vector BLOB NOT NULL CHECK (length(vector) = dimensions * 4),
        vector_norm REAL NOT NULL CHECK (vector_norm >= 0),
        source_hash TEXT NOT NULL,
        FOREIGN KEY (recipe_id)
            REFERENCES recipe_search_documents(recipe_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS recipe_search_vectors_by_backend
    ON recipe_search_vectors(backend_id, recipe_id)
    """,
)

_REQUIRED_SEARCH_TABLES = {
    "recipe_search_documents",
    "recipe_search_meta",
    "recipe_search_term_stats",
    "recipe_search_terms",
    "recipe_search_vectors",
}


def _existing_search_tables(connection: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in connection.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
              AND name IN (
                  'recipe_search_documents',
                  'recipe_search_meta',
                  'recipe_search_term_stats',
                  'recipe_search_terms',
                  'recipe_search_vectors'
              )
            """
        )
    }


def _initialize_search_schema(connection: sqlite3.Connection) -> None:
    existing_tables = _existing_search_tables(connection)
    if existing_tables and existing_tables != _REQUIRED_SEARCH_TABLES:
        raise RuntimeError("recipe search schema is partial or incompatible")

    if existing_tables:
        versions = dict(
            connection.execute(
                """
                SELECT key, value
                FROM recipe_search_meta
                WHERE key IN ('schema_version', 'tokenizer_version')
                """
            )
        )
        if versions.get("schema_version") != str(SCHEMA_VERSION):
            raise RuntimeError("recipe search schema version is incompatible")
        if versions.get("tokenizer_version") != str(TOKENIZER_VERSION):
            raise RuntimeError("recipe search tokenizer version is incompatible")

    for statement in _SCHEMA_STATEMENTS:
        connection.execute(statement)
    defaults = (
        ("schema_version", str(SCHEMA_VERSION)),
        ("tokenizer_version", str(TOKENIZER_VERSION)),
        ("document_count", "0"),
        ("average_document_length", "0"),
        ("generation", "0"),
        ("keyword_weight", "3"),
    )
    if existing_tables:
        defaults = defaults[2:]
    connection.executemany(
        "INSERT OR IGNORE INTO recipe_search_meta(key, value) VALUES (?, ?)",
        defaults,
    )


def initialize_search_schema(connection: sqlite3.Connection) -> None:
    """Create the idempotent recipe-search schema on *connection*.

    Schema and tokenizer version mismatches fail loudly because silently using
    tokens produced by a different normalization pipeline would corrupt ranks.
    The surrounding connection transaction is never committed here.
    """

    with _savepoint(connection):
        _initialize_search_schema(connection)


def _source_hash(document: SearchDocument) -> str:
    payload = json.dumps(
        [str(document.recipe_id), document.description, list(document.keywords)],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True, slots=True)
class _PreparedDocument:
    document: SearchDocument
    normalized_text: str
    description_frequencies: Counter[str]
    keyword_frequencies: Counter[str]
    weighted_frequencies: Mapping[str, float]
    document_length: float
    source_hash: str


def _prepare_document(
    document: SearchDocument,
    *,
    keyword_weight: float,
    keyword_token_cache: dict[str, tuple[str, ...]],
) -> _PreparedDocument:
    description_tokens = tokenize(document.description)
    description_frequencies = Counter(description_tokens)
    keyword_tokens: list[str] = []
    keyword_frequencies: Counter[str] = Counter()
    for keyword in document.keywords:
        try:
            tokens = keyword_token_cache[keyword]
        except KeyError:
            tokens = tokenize(keyword)
            keyword_token_cache[keyword] = tokens
        keyword_tokens.extend(tokens)
        keyword_frequencies.update(tokens)

    weighted_frequencies = {
        term: float(description_frequencies[term])
        + keyword_weight * float(keyword_frequencies[term])
        for term in sorted(
            description_frequencies.keys() | keyword_frequencies.keys()
        )
    }
    if not all(math.isfinite(value) for value in weighted_frequencies.values()):
        raise ValueError("keyword weight produces non-finite term frequencies")
    try:
        document_length = math.fsum(weighted_frequencies.values())
    except OverflowError as error:
        raise ValueError("document length is not finite") from error
    if not math.isfinite(document_length):
        raise ValueError("document length is not finite")
    normalized_text = " ".join((*description_tokens, *keyword_tokens))
    return _PreparedDocument(
        document=document,
        normalized_text=normalized_text,
        description_frequencies=description_frequencies,
        keyword_frequencies=keyword_frequencies,
        weighted_frequencies=weighted_frequencies,
        document_length=document_length,
        source_hash=_source_hash(document),
    )


def _backend_identifier(backend: EmbeddingBackend) -> str:
    backend_id = backend.backend_id
    if not isinstance(backend_id, str):
        raise TypeError("embedding backend_id must be a string")
    if not backend_id.strip():
        raise ValueError("embedding backend_id must be a non-empty string")
    return backend_id.strip()


def _ordered_backend_vectors(
    value: Any,
    *,
    expected_count: int,
) -> tuple[Any, ...]:
    if isinstance(value, (str, bytes, bytearray, Mapping, set, frozenset)):
        raise TypeError("embedding backend output must be an ordered sequence")
    try:
        vectors = tuple(itertools.islice(iter(value), expected_count + 1))
    except TypeError as error:
        raise TypeError("embedding backend output must be iterable") from error
    if len(vectors) != expected_count:
        raise ValueError("embedding backend returned the wrong vector count")
    return vectors


def _encode_documents(
    backend: EmbeddingBackend,
    documents: Sequence[_PreparedDocument],
    *,
    strict: bool,
) -> tuple[str, tuple[tuple[bytes, int, float], ...]] | None:
    try:
        backend_id = _backend_identifier(backend)
        encoded = _ordered_backend_vectors(
            backend.encode(
                tuple(_embedding_text(prepared.document) for prepared in documents)
            ),
            expected_count=len(documents),
        )
        packed = tuple(_pack_vector(vector) for vector in encoded)
        dimensions = {item[1] for item in packed}
        if len(dimensions) > 1:
            raise ValueError("embedding backend returned inconsistent dimensions")
        if dimensions == {0} or any(item[2] == 0.0 for item in packed):
            raise ValueError("embedding backend returned an unusable zero vector")
        return backend_id, packed
    except Exception as error:
        if strict:
            raise
        _log_failure_once(
            logging.WARNING,
            key=f"document-embedding:{type(backend).__qualname__}:{id(backend)}",
            message=(
                "Local embedding backend failed; rebuilding lexical index "
                "without vectors"
            ),
            error=error,
        )
        return None


def rebuild_search_index(
    connection: sqlite3.Connection,
    documents: Iterable[SearchDocument | Mapping[str, Any] | Sequence[Any]],
    *,
    embedding_backend: EmbeddingBackend | None = None,
    keyword_weight: float = 3.0,
    strict_vectors: bool = False,
) -> int:
    """Atomically replace the complete recipe search index.

    Documents may be :class:`SearchDocument` objects, mappings with
    ``recipe_id``/``id`` and ``description`` fields, or ``(id, description,
    keywords)`` sequences.  Duplicate IDs are rejected before SQLite is
    mutated.  Optional embeddings are computed in one batch; any backend
    failure falls back to a complete lexical index unless ``strict_vectors``
    is true.
    """

    keyword_weight = _finite_float(keyword_weight, label="keyword_weight")
    if keyword_weight <= 0:
        raise ValueError("keyword_weight must be greater than zero")
    if not isinstance(strict_vectors, bool):
        raise TypeError("strict_vectors must be a boolean")

    coerced = tuple(_coerce_document(document) for document in documents)
    recipe_ids = [str(document.recipe_id) for document in coerced]
    if len(recipe_ids) != len(set(recipe_ids)):
        raise ValueError("documents contain duplicate recipe IDs")
    keyword_token_cache: dict[str, tuple[str, ...]] = {}
    prepared = tuple(
        sorted(
            (
                _prepare_document(
                    document,
                    keyword_weight=keyword_weight,
                    keyword_token_cache=keyword_token_cache,
                )
                for document in coerced
            ),
            key=lambda item: str(item.document.recipe_id),
        )
    )

    encoded = None
    if embedding_backend is not None and prepared:
        encoded = _encode_documents(
            embedding_backend,
            prepared,
            strict=strict_vectors,
        )

    document_count = len(prepared)
    try:
        average_document_length = (
            math.fsum(item.document_length for item in prepared) / document_count
            if document_count
            else 0.0
        )
    except OverflowError as error:
        raise ValueError("average document length is not finite") from error
    if not math.isfinite(average_document_length):
        raise ValueError("average document length is not finite")
    document_frequencies: Counter[str] = Counter()
    for item in prepared:
        document_frequencies.update(item.weighted_frequencies.keys())

    term_stats = {
        term: (
            frequency,
            math.log((document_count + 1.0) / (frequency + 1.0)) + 1.0,
            math.log(
                1.0
                + (document_count - frequency + 0.5) / (frequency + 0.5)
            ),
        )
        for term, frequency in document_frequencies.items()
    }
    tfidf_norms: dict[str, float] = {}
    for item in prepared:
        try:
            norm = math.sqrt(
                math.fsum(
                    (math.log1p(weighted_frequency) * term_stats[term][1]) ** 2
                    for term, weighted_frequency in item.weighted_frequencies.items()
                )
            )
        except OverflowError as error:
            raise ValueError("TF-IDF norm is not finite") from error
        if not math.isfinite(norm):
            raise ValueError("TF-IDF norm is not finite")
        tfidf_norms[str(item.document.recipe_id)] = norm

    with _savepoint(connection):
        _initialize_search_schema(connection)
        generation_row = connection.execute(
            "SELECT value FROM recipe_search_meta WHERE key = 'generation'"
        ).fetchone()
        generation = int(generation_row[0]) + 1 if generation_row else 1

        connection.execute("DELETE FROM recipe_search_vectors")
        connection.execute("DELETE FROM recipe_search_terms")
        connection.execute("DELETE FROM recipe_search_term_stats")
        connection.execute("DELETE FROM recipe_search_documents")

        connection.executemany(
            """
            INSERT INTO recipe_search_documents(
                recipe_id,
                description,
                keywords_json,
                normalized_text,
                document_length,
                tfidf_norm,
                source_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    str(item.document.recipe_id),
                    item.document.description,
                    _keywords_json(item.document.keywords),
                    item.normalized_text,
                    item.document_length,
                    tfidf_norms[str(item.document.recipe_id)],
                    item.source_hash,
                )
                for item in prepared
            ),
        )
        connection.executemany(
            """
            INSERT INTO recipe_search_terms(
                recipe_id,
                term,
                description_frequency,
                keyword_frequency,
                weighted_frequency
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                (
                    str(item.document.recipe_id),
                    term,
                    item.description_frequencies[term],
                    item.keyword_frequencies[term],
                    weighted_frequency,
                )
                for item in prepared
                for term, weighted_frequency in sorted(
                    item.weighted_frequencies.items()
                )
            ),
        )
        connection.executemany(
            """
            INSERT INTO recipe_search_term_stats(
                term, document_frequency, tfidf_idf, bm25_idf
            ) VALUES (?, ?, ?, ?)
            """,
            (
                (term, frequency, tfidf_idf, bm25_idf)
                for term, (frequency, tfidf_idf, bm25_idf) in sorted(
                    term_stats.items()
                )
            ),
        )
        if encoded is not None:
            backend_id, packed_vectors = encoded
            connection.executemany(
                """
                INSERT INTO recipe_search_vectors(
                    recipe_id,
                    backend_id,
                    dimensions,
                    vector,
                    vector_norm,
                    source_hash
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    (
                        str(item.document.recipe_id),
                        backend_id,
                        packed_vector[1],
                        packed_vector[0],
                        packed_vector[2],
                        item.source_hash,
                    )
                    for item, packed_vector in zip(prepared, packed_vectors)
                ),
            )

        connection.executemany(
            """
            INSERT INTO recipe_search_meta(key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (
                ("document_count", str(document_count)),
                ("average_document_length", repr(average_document_length)),
                ("generation", str(generation)),
                ("keyword_weight", repr(keyword_weight)),
            ),
        )

    return document_count


def _read_index_meta(connection: sqlite3.Connection) -> Mapping[str, str] | None:
    try:
        meta = dict(connection.execute("SELECT key, value FROM recipe_search_meta"))
    except sqlite3.OperationalError as error:
        if "no such table" in str(error).casefold():
            if _existing_search_tables(connection):
                raise RuntimeError("recipe search schema is partial or incompatible")
            return None
        raise
    if not meta:
        raise RuntimeError("recipe search metadata is missing")
    if meta.get("schema_version") != str(SCHEMA_VERSION):
        raise RuntimeError("recipe search schema version is incompatible")
    if meta.get("tokenizer_version") != str(TOKENIZER_VERSION):
        raise RuntimeError("recipe search tokenizer version is incompatible")
    required_keys = {
        "average_document_length",
        "document_count",
        "generation",
        "keyword_weight",
        "schema_version",
        "tokenizer_version",
    }
    if not required_keys.issubset(meta):
        raise RuntimeError("recipe search metadata is incomplete")
    return meta


def _meta_document_count(meta: Mapping[str, str]) -> int:
    try:
        document_count = int(meta["document_count"])
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise RuntimeError("stored recipe document count is invalid") from error
    if document_count < 0:
        raise RuntimeError("stored recipe document count is invalid")
    return document_count


def _index_is_empty(
    connection: sqlite3.Connection,
    meta: Mapping[str, str],
) -> bool:
    if _meta_document_count(meta) != 0:
        return False
    try:
        unexpected_document = connection.execute(
            "SELECT 1 FROM recipe_search_documents LIMIT 1"
        ).fetchone()
    except sqlite3.OperationalError as error:
        if "no such table" in str(error).casefold():
            raise RuntimeError("recipe search schema is partial or incompatible")
        raise
    if unexpected_document is not None:
        raise RuntimeError("recipe search metadata document count is stale")
    return True


def _sqlite_variable_limit(connection: sqlite3.Connection) -> int:
    getlimit = getattr(connection, "getlimit", None)
    limit_constant = getattr(sqlite3, "SQLITE_LIMIT_VARIABLE_NUMBER", None)
    if getlimit is not None and limit_constant is not None:
        try:
            return max(1, int(getlimit(limit_constant)))
        except (TypeError, ValueError, sqlite3.Error):
            pass
    return 999


def _chunks(values: Sequence[str], size: int) -> Iterator[tuple[str, ...]]:
    for offset in range(0, len(values), size):
        yield tuple(values[offset : offset + size])


def _candidate_ids(
    candidate_recipe_ids: Iterable[str | int] | str | int | None,
) -> tuple[str, ...] | None:
    if candidate_recipe_ids is None:
        return None
    if isinstance(candidate_recipe_ids, (bytes, bytearray)):
        raise TypeError("candidate recipe IDs must be strings or integers")
    if isinstance(candidate_recipe_ids, (str, int)):
        raw_ids: Iterable[str | int] = (candidate_recipe_ids,)
    else:
        try:
            raw_ids = iter(candidate_recipe_ids)
        except TypeError as error:
            raise TypeError("candidate recipe IDs must be iterable") from error
    normalized: set[str] = set()
    for recipe_id in raw_ids:
        if isinstance(recipe_id, bool) or not isinstance(recipe_id, (str, int)):
            raise TypeError("candidate recipe IDs must be strings or integers")
        if str(recipe_id) == "":
            raise ValueError("candidate recipe IDs must be non-empty")
        normalized.add(str(recipe_id))
    return tuple(sorted(normalized))


@dataclass(slots=True)
class _ScoreAccumulator:
    tfidf_numerator: float = 0.0
    bm25_raw: float = 0.0
    matched_terms: set[str] | None = None

    def add_term(self, term: str, *, tfidf: float, bm25: float) -> None:
        self.tfidf_numerator += tfidf
        self.bm25_raw += bm25
        if self.matched_terms is None:
            self.matched_terms = set()
        self.matched_terms.add(term)


def _query_vector(
    backend: EmbeddingBackend,
    query: str,
    *,
    strict: bool,
) -> tuple[str, tuple[float, ...]] | None:
    try:
        backend_id = _backend_identifier(backend)
        vectors = _ordered_backend_vectors(
            backend.encode((query,)),
            expected_count=1,
        )
        _, vector, _ = _quantize_vector(vectors[0])
        if not vector or _vector_norm(vector) == 0.0:
            raise ValueError("embedding backend returned an unusable query vector")
        return backend_id, vector
    except Exception as error:
        if strict:
            raise
        _log_failure_once(
            logging.WARNING,
            key=f"query-embedding:{type(backend).__qualname__}:{id(backend)}",
            message="Local embedding backend failed; using lexical query scores",
            error=error,
        )
        return None


def _load_vector_scores(
    connection: sqlite3.Connection,
    *,
    backend_id: str,
    query_vector: Sequence[float],
    candidate_ids: tuple[str, ...] | None,
    variable_limit: int,
    strict: bool,
) -> dict[str, float]:
    vector_scores: dict[str, float] = {}
    query_state = _vector_state(query_vector)
    invalid_count = 0
    invalid_examples: list[str] = []

    if candidate_ids is None or variable_limit <= 1:
        row_groups = (
            connection.execute(
                """
                SELECT
                    vectors.recipe_id,
                    vectors.dimensions,
                    vectors.vector,
                    vectors.vector_norm
                FROM recipe_search_vectors AS vectors
                JOIN recipe_search_documents AS documents
                  ON documents.recipe_id = vectors.recipe_id
                 AND documents.source_hash = vectors.source_hash
                WHERE vectors.backend_id = ?
                ORDER BY vectors.recipe_id
                """,
                (backend_id,),
            ),
        )
        candidate_filter = (
            set(candidate_ids or ()) if candidate_ids is not None else None
        )
    else:
        row_groups = (
            connection.execute(
                f"""
                SELECT
                    vectors.recipe_id,
                    vectors.dimensions,
                    vectors.vector,
                    vectors.vector_norm
                FROM recipe_search_vectors AS vectors
                JOIN recipe_search_documents AS documents
                  ON documents.recipe_id = vectors.recipe_id
                 AND documents.source_hash = vectors.source_hash
                WHERE vectors.backend_id = ?
                  AND vectors.recipe_id IN ({','.join('?' for _ in chunk)})
                ORDER BY vectors.recipe_id
                """,
                (backend_id, *chunk),
            )
            for chunk in _chunks(candidate_ids, variable_limit - 1)
        )
        candidate_filter = None

    for rows in row_groups:
        for recipe_id, dimensions, blob, stored_norm in rows:
            if candidate_filter is not None and recipe_id not in candidate_filter:
                continue
            try:
                if int(dimensions) != len(query_vector):
                    raise ValueError("stored vector dimensions do not match query")
                vector = _unpack_vector(bytes(blob), int(dimensions))
                vector_state = _vector_state(vector)
                calculated_norm = vector_state[2]
                if calculated_norm == 0.0:
                    raise ValueError("stored vector has zero norm")
                if not math.isfinite(float(stored_norm)) or not math.isclose(
                    calculated_norm,
                    float(stored_norm),
                    rel_tol=1e-6,
                    abs_tol=1e-9,
                ):
                    raise ValueError("stored vector norm does not match vector")
                vector_scores[recipe_id] = max(
                    0.0,
                    _scaled_cosine(
                        query_vector,
                        vector,
                        zip(query_vector, vector),
                        left_state=query_state,
                        right_state=vector_state,
                    ),
                )
            except (TypeError, ValueError, struct.error) as error:
                if strict:
                    raise
                invalid_count += 1
                if len(invalid_examples) < 3:
                    invalid_examples.append(
                        f"{str(recipe_id)[:80]}: {str(error)[:120]}"
                    )

    if invalid_count:
        summary = "; ".join(invalid_examples)
        failure_key = hashlib.sha256(
            f"{backend_id}\0{summary}".encode(
                "utf-8", errors="backslashreplace"
            )
        ).hexdigest()
        _log_failure_once(
            logging.WARNING,
            key=f"stored-embedding:{failure_key}",
            message=f"Ignored {invalid_count} invalid stored recipe embeddings",
            error=ValueError(summary),
        )
    return vector_scores


def _limited_query_frequencies(query: str | None) -> Counter[str]:
    if query is not None and not isinstance(query, str):
        raise TypeError("text must be a string or None")
    if query is not None and len(query) > _MAX_QUERY_CHARACTERS:
        raise ValueError("query exceeds the supported character limit")
    frequencies: Counter[str] = Counter()
    for term in tokenize(query):
        if term in frequencies:
            frequencies[term] = min(
                frequencies[term] + 1,
                _MAX_QUERY_TERM_FREQUENCY,
            )
        elif len(frequencies) < _MAX_QUERY_TOKENS:
            frequencies[term] = 1
    return frequencies


def _load_document_rows(
    connection: sqlite3.Connection,
    requested_ids: tuple[str, ...] | None,
    *,
    variable_limit: int,
) -> dict[str, tuple[float, float]]:
    def validated(row: Sequence[Any]) -> tuple[str, tuple[float, float]]:
        document_length = float(row[1])
        tfidf_norm = float(row[2])
        if (
            not math.isfinite(document_length)
            or document_length < 0
            or not math.isfinite(tfidf_norm)
            or tfidf_norm < 0
        ):
            raise RuntimeError("stored recipe document statistics are invalid")
        return str(row[0]), (document_length, tfidf_norm)

    if requested_ids is None:
        rows = connection.execute(
            """
            SELECT recipe_id, document_length, tfidf_norm
            FROM recipe_search_documents
            ORDER BY recipe_id
            """
        )
        return dict(validated(row) for row in rows)

    document_rows: dict[str, tuple[float, float]] = {}
    for chunk in _chunks(requested_ids, variable_limit):
        placeholders = ",".join("?" for _ in chunk)
        rows = connection.execute(
            f"""
            SELECT recipe_id, document_length, tfidf_norm
            FROM recipe_search_documents
            WHERE recipe_id IN ({placeholders})
            ORDER BY recipe_id
            """,
            chunk,
        )
        document_rows.update(validated(row) for row in rows)
    return document_rows


def _posting_rows(
    connection: sqlite3.Connection,
    terms: tuple[str, ...],
    candidate_ids: tuple[str, ...] | None,
    *,
    variable_limit: int,
) -> Iterator[tuple[str, str, float]]:
    if not terms:
        return

    if candidate_ids is None or variable_limit < 2:
        candidate_filter = (
            set(candidate_ids or ()) if candidate_ids is not None else None
        )
        for term_chunk in _chunks(terms, variable_limit):
            placeholders = ",".join("?" for _ in term_chunk)
            rows = connection.execute(
                f"""
                SELECT recipe_id, term, weighted_frequency
                FROM recipe_search_terms
                WHERE term IN ({placeholders})
                ORDER BY term, recipe_id
                """,
                term_chunk,
            )
            for recipe_id, term, frequency in rows:
                if candidate_filter is None or recipe_id in candidate_filter:
                    yield recipe_id, term, float(frequency)
        return

    term_chunk_size = max(1, variable_limit // 2)
    for term_chunk in _chunks(terms, term_chunk_size):
        candidate_chunk_size = max(1, variable_limit - len(term_chunk))
        term_placeholders = ",".join("?" for _ in term_chunk)
        for candidate_chunk in _chunks(candidate_ids, candidate_chunk_size):
            candidate_placeholders = ",".join("?" for _ in candidate_chunk)
            rows = connection.execute(
                f"""
                SELECT recipe_id, term, weighted_frequency
                FROM recipe_search_terms
                WHERE term IN ({term_placeholders})
                  AND recipe_id IN ({candidate_placeholders})
                ORDER BY term, recipe_id
                """,
                (*term_chunk, *candidate_chunk),
            )
            for recipe_id, term, frequency in rows:
                yield recipe_id, term, float(frequency)


def _score_query_snapshot(
    connection: sqlite3.Connection,
    *,
    requested_ids: tuple[str, ...] | None,
    query_frequencies: Counter[str],
    query_embedding: tuple[str, tuple[float, ...]] | None,
    lexical_weight: float,
    vector_weight: float,
    strict_vectors: bool,
    bm25_k1: float,
    bm25_b: float,
) -> tuple[tuple[str, ...] | None, dict[str, SearchResult]]:
    meta = _read_index_meta(connection)
    if meta is None or _index_is_empty(connection, meta):
        return requested_ids, {}
    document_count = _meta_document_count(meta)

    variable_limit = _sqlite_variable_limit(connection)
    document_rows = _load_document_rows(
        connection,
        requested_ids,
        variable_limit=variable_limit,
    )
    if requested_ids is None and len(document_rows) != document_count:
        raise RuntimeError("recipe search metadata document count is stale")
    if not document_rows:
        return requested_ids, {}
    document_ids = tuple(document_rows)

    if not query_frequencies:
        return requested_ids, {
            recipe_id: SearchResult(recipe_id, 0.0, 0.0, 0.0, None, ())
            for recipe_id in document_ids
        }

    unique_query_terms = tuple(sorted(query_frequencies))
    term_stats: dict[str, tuple[float, float]] = {}
    for chunk in _chunks(unique_query_terms, variable_limit):
        placeholders = ",".join("?" for _ in chunk)
        for term, tfidf_idf, bm25_idf in connection.execute(
            f"""
            SELECT term, tfidf_idf, bm25_idf
            FROM recipe_search_term_stats
            WHERE term IN ({placeholders})
            """,
            chunk,
        ):
            tfidf_value = float(tfidf_idf)
            bm25_value = float(bm25_idf)
            if (
                not math.isfinite(tfidf_value)
                or tfidf_value < 0
                or not math.isfinite(bm25_value)
                or bm25_value < 0
            ):
                raise RuntimeError("stored term statistics are invalid")
            term_stats[term] = (tfidf_value, bm25_value)

    query_frequency_weights = {
        term: math.log1p(query_frequencies[term]) for term in term_stats
    }
    query_tfidf_weights = {
        term: query_frequency_weights[term] * stats[0]
        for term, stats in term_stats.items()
    }
    query_tfidf_norm = math.sqrt(
        math.fsum(weight * weight for weight in query_tfidf_weights.values())
    )
    if not math.isfinite(query_tfidf_norm):
        raise RuntimeError("query TF-IDF norm is not finite")
    average_document_length = float(meta.get("average_document_length", "0"))
    if not math.isfinite(average_document_length) or average_document_length < 0:
        raise RuntimeError("stored average document length is invalid")
    accumulators: dict[str, _ScoreAccumulator] = {}

    known_terms = tuple(sorted(term_stats))
    filtered_ids = (
        document_ids
        if requested_ids is not None and len(document_rows) < document_count
        else None
    )
    for recipe_id, term, frequency in _posting_rows(
        connection,
        known_terms,
        filtered_ids,
        variable_limit=variable_limit,
    ):
        if not math.isfinite(frequency) or frequency <= 0:
            raise RuntimeError("stored term frequency is invalid")
        document_length = document_rows[recipe_id][0]
        tfidf_idf, bm25_idf = term_stats[term]
        document_tfidf_weight = math.log1p(frequency) * tfidf_idf
        tfidf_component = document_tfidf_weight * query_tfidf_weights[term]
        if average_document_length > 0:
            length_factor = 1.0 - bm25_b + bm25_b * (
                document_length / average_document_length
            )
        else:
            length_factor = 1.0
        if not math.isfinite(length_factor) or length_factor <= 0:
            raise RuntimeError("stored document length produces invalid BM25")
        scale = max(frequency, bm25_k1)
        denominator = frequency / scale + (bm25_k1 / scale) * length_factor
        if not math.isfinite(denominator) or denominator <= 0:
            raise RuntimeError("BM25 denominator is invalid")
        bm25_component = (
            bm25_idf
            * ((frequency / scale) * (bm25_k1 + 1.0) / denominator)
            * query_frequency_weights[term]
        )
        if not math.isfinite(tfidf_component) or not math.isfinite(
            bm25_component
        ):
            raise RuntimeError("stored lexical statistics produce non-finite scores")
        accumulator = accumulators.setdefault(recipe_id, _ScoreAccumulator())
        accumulator.add_term(
            term,
            tfidf=tfidf_component,
            bm25=bm25_component,
        )

    tfidf_scores: dict[str, float] = {}
    bm25_scores: dict[str, float] = {}
    matched_terms: dict[str, tuple[str, ...]] = {}
    lexical_scores: dict[str, float] = {}
    for recipe_id, accumulator in accumulators.items():
        document_tfidf_norm = document_rows[recipe_id][1]
        if query_tfidf_norm > 0 and document_tfidf_norm > 0:
            tfidf_score = accumulator.tfidf_numerator / (
                query_tfidf_norm * document_tfidf_norm
            )
        else:
            tfidf_score = 0.0
        bm25_score = accumulator.bm25_raw / (1.0 + accumulator.bm25_raw)
        if not math.isfinite(tfidf_score) or not math.isfinite(bm25_score):
            raise RuntimeError("lexical score is not finite")
        tfidf_score = max(0.0, min(1.0, tfidf_score))
        bm25_score = max(0.0, min(1.0, bm25_score))
        tfidf_scores[recipe_id] = tfidf_score
        bm25_scores[recipe_id] = bm25_score
        matched_terms[recipe_id] = tuple(sorted(accumulator.matched_terms or ()))
        lexical_scores[recipe_id] = 0.5 * tfidf_score + 0.5 * bm25_score

    vector_scores: dict[str, float] = {}
    if query_embedding is not None:
        backend_id, query_vector = query_embedding
        vector_scores = _load_vector_scores(
            connection,
            backend_id=backend_id,
            query_vector=query_vector,
            candidate_ids=filtered_ids,
            variable_limit=variable_limit,
            strict=strict_vectors,
        )
        if strict_vectors:
            missing_vectors = set(document_rows) - set(vector_scores)
            if missing_vectors:
                raise RuntimeError(
                    "strict vector search requires a valid indexed vector "
                    "for every candidate recipe"
                )

    results: dict[str, SearchResult] = {}
    weight_scale = max(lexical_weight, vector_weight)
    scaled_lexical_weight = lexical_weight / weight_scale
    scaled_vector_weight = vector_weight / weight_scale
    available_weight = scaled_lexical_weight + scaled_vector_weight
    lexical_coefficient = scaled_lexical_weight / available_weight
    vector_coefficient = scaled_vector_weight / available_weight
    for recipe_id in document_ids:
        lexical_score = lexical_scores.get(recipe_id, 0.0)
        vector_score = vector_scores.get(recipe_id)
        if vector_score is None:
            score = lexical_score if lexical_weight > 0 else 0.0
        else:
            score = (
                lexical_coefficient * lexical_score
                + vector_coefficient * vector_score
            )
        if not math.isfinite(score):
            raise RuntimeError("combined search score is not finite")
        score = max(0.0, min(1.0, score))
        results[recipe_id] = SearchResult(
            recipe_id=recipe_id,
            score=score,
            tfidf_score=tfidf_scores.get(recipe_id, 0.0),
            bm25_score=bm25_scores.get(recipe_id, 0.0),
            vector_score=vector_score,
            matched_terms=matched_terms.get(recipe_id, ()),
        )
    return requested_ids, results


def _score_query(
    connection: sqlite3.Connection,
    query: str | None,
    *,
    candidate_recipe_ids: Iterable[str | int] | str | int | None,
    embedding_backend: EmbeddingBackend | None,
    lexical_weight: float,
    vector_weight: float,
    strict_vectors: bool,
    bm25_k1: float,
    bm25_b: float,
) -> tuple[tuple[str, ...] | None, dict[str, SearchResult]]:
    query_frequencies = _limited_query_frequencies(query)
    requested_ids = _candidate_ids(candidate_recipe_ids)
    lexical_weight = _finite_float(lexical_weight, label="lexical_weight")
    vector_weight = _finite_float(vector_weight, label="vector_weight")
    bm25_k1 = _finite_float(bm25_k1, label="bm25_k1")
    bm25_b = _finite_float(bm25_b, label="bm25_b")
    if not isinstance(strict_vectors, bool):
        raise TypeError("strict_vectors must be a boolean")
    if lexical_weight < 0 or vector_weight < 0:
        raise ValueError("search weights cannot be negative")
    if lexical_weight == 0 and vector_weight == 0:
        raise ValueError("at least one search weight must be positive")
    if bm25_k1 <= 0 or not 0 <= bm25_b <= 1:
        raise ValueError("BM25 requires k1 > 0 and 0 <= b <= 1")
    if requested_ids == ():
        return requested_ids, {}

    with _savepoint(connection):
        preflight_meta = _read_index_meta(connection)
        if preflight_meta is None or _index_is_empty(connection, preflight_meta):
            return requested_ids, {}

    query_embedding = None
    vector_requested = bool(
        query_frequencies and embedding_backend is not None and vector_weight > 0
    )
    if strict_vectors and query_frequencies and vector_weight > 0:
        if embedding_backend is None:
            raise RuntimeError("strict vector search requires an embedding backend")
    if vector_requested:
        query_embedding = _query_vector(
            embedding_backend,
            query or "",
            strict=strict_vectors,
        )

    with _savepoint(connection):
        return _score_query_snapshot(
            connection,
            requested_ids=requested_ids,
            query_frequencies=query_frequencies,
            query_embedding=query_embedding,
            lexical_weight=lexical_weight,
            vector_weight=vector_weight,
            strict_vectors=strict_vectors,
            bm25_k1=bm25_k1,
            bm25_b=bm25_b,
        )


def generate_query_search_scores(
    connection: sqlite3.Connection,
    query: str | None,
    *,
    candidate_recipe_ids: Iterable[str | int] | str | int | None = None,
    embedding_backend: EmbeddingBackend | None = None,
    lexical_weight: float = 0.65,
    vector_weight: float = 0.35,
    strict_vectors: bool = False,
    bm25_k1: float = 1.2,
    bm25_b: float = 0.75,
) -> dict[str, float]:
    """Generate deterministic ``recipe_id -> similarity`` scores for Track 7.

    With no candidate filter, every indexed recipe is represented.  With a
    filter, every requested ID is represented, including unknown IDs with a
    score of ``0.0``.  This stable shape lets retrieval callers apply their own
    thresholds without special-casing lexical misses.  Search weights apply
    when both signals are present; unavailable vectors deliberately fall back
    to the lexical score unless ``strict_vectors`` is true or lexical scoring
    was explicitly assigned zero weight.
    """

    requested_ids, detailed = _score_query(
        connection,
        query,
        candidate_recipe_ids=candidate_recipe_ids,
        embedding_backend=embedding_backend,
        lexical_weight=lexical_weight,
        vector_weight=vector_weight,
        strict_vectors=strict_vectors,
        bm25_k1=bm25_k1,
        bm25_b=bm25_b,
    )
    if requested_ids is None:
        score_ids = tuple(sorted(detailed))
    else:
        score_ids = requested_ids
    return {
        recipe_id: detailed[recipe_id].score if recipe_id in detailed else 0.0
        for recipe_id in score_ids
    }


def search_recipes(
    connection: sqlite3.Connection,
    query: str | None,
    *,
    limit: int = 20,
    min_score: float = 0.0,
    candidate_recipe_ids: Iterable[str | int] | str | int | None = None,
    embedding_backend: EmbeddingBackend | None = None,
    lexical_weight: float = 0.65,
    vector_weight: float = 0.35,
    strict_vectors: bool = False,
    bm25_k1: float = 1.2,
    bm25_b: float = 0.75,
) -> list[SearchResult]:
    """Return positive matches ordered by score descending, then recipe ID."""

    if not isinstance(limit, int) or isinstance(limit, bool):
        raise TypeError("limit must be an integer")
    if limit <= 0:
        return []
    min_score = _finite_float(min_score, label="min_score")
    _, detailed = _score_query(
        connection,
        query,
        candidate_recipe_ids=candidate_recipe_ids,
        embedding_backend=embedding_backend,
        lexical_weight=lexical_weight,
        vector_weight=vector_weight,
        strict_vectors=strict_vectors,
        bm25_k1=bm25_k1,
        bm25_b=bm25_b,
    )
    matches = [
        result
        for result in detailed.values()
        if result.score > 0.0 and result.score >= min_score
    ]
    def order_key(result: SearchResult) -> tuple[float, str]:
        return -result.score, result.recipe_id

    if len(matches) <= limit:
        matches.sort(key=order_key)
        return matches
    return heapq.nsmallest(limit, matches, key=order_key)

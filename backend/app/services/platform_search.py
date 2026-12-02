"""Generic category-driven lexical (BM25F) + semantic (FAISS) hybrid search pipeline.

Owned directly by Search_Admin as the core General Search Platform engine.
Preserves full hybrid retrieval, weighted semantic vectors, query understanding,
technical token support (C, C++, C#), synonym expansion, typed filters, and
weighted Reciprocal Rank Fusion (RRF).
"""
from __future__ import annotations

import threading
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

import faiss
import numpy as np

from app.repositories import category_store
from app.schemas.platform import CategoryConfig
from app.services.embedding_model import EMBEDDING_DIM, get_model
from app.services.platform_common import (
    _token_forms,
    build_inverted_index,
    build_vocabulary,
    candidate_indices,
    clean_searchable_text,
    contains_loose,
    correct_query,
    shares_any_word,
)
from app.services.query_understanding import (
    contains_phrase as _contains_phrase,
    interpret_query,
    normalise_query,
    split_field_values,
    supports_discrete_field_values,
)
from app.services.ranking_v2 import (
    build_corpus_statistics,
    hybrid_fusion_score,
    reciprocal_rank_fusion_score,
    score_bm25f,
)

_STOP_WORDS = {"a", "an", "and", "at", "for", "in", "near", "of", "on", "the", "to", "with"}
_INDEX_LOCK = threading.RLock()
_CATEGORY_BUILD_LOCKS: dict[str, threading.Lock] = {}


@dataclass
class CategoryIndex:
    version: int
    documents: list[dict[str, Any]]
    vectors_index: faiss.Index | None
    vocabulary: Counter
    inverted_index: dict[str, set[int]]
    field_values: dict[str, set[str]]
    document_id_lookup: dict[str, set[int]] = field(default_factory=dict)
    ranking_statistics: dict[str, Any] = field(default_factory=dict)
    config_version: int | None = None
    config_signature: str | None = None
    index_signature: str | None = None


_INDEXES: dict[str, CategoryIndex] = {}


def _get_category_build_lock(category_id: str) -> threading.Lock:
    with _INDEX_LOCK:
        lock = _CATEGORY_BUILD_LOCKS.get(category_id)
        if lock is None:
            lock = threading.Lock()
            _CATEGORY_BUILD_LOCKS[category_id] = lock
        return lock


def _normalise(value: Any) -> str:
    return normalise_query(value)


def _build_weighted_semantic_vectors(
    config: CategoryConfig,
    documents: list[dict[str, Any]],
) -> np.ndarray:
    """Build one normalized semantic vector per document using field weights."""
    vectors = np.zeros((len(documents), EMBEDDING_DIM), dtype="float32")
    total_weights = np.zeros(len(documents), dtype="float32")
    pending_texts: list[str] = []
    pending_rows: list[int] = []
    pending_weights: list[float] = []

    for field_config in config.fields:
        if (
            not field_config.searchable
            or not field_config.semantic
            or field_config.weight <= 0
        ):
            continue
        for row_index, document in enumerate(documents):
            value = document.get("fields", {}).get(field_config.key)
            cleaned_value = clean_searchable_text(value).strip()
            if not cleaned_value:
                continue
            pending_texts.append(f"{field_config.label}: {cleaned_value}")
            pending_rows.append(row_index)
            pending_weights.append(float(field_config.weight))

    if not pending_texts:
        return vectors

    model = get_model()
    chunk_size = 256
    for chunk_start in range(0, len(pending_texts), chunk_size):
        chunk_end = min(chunk_start + chunk_size, len(pending_texts))
        model_vectors = model.encode(
            pending_texts[chunk_start:chunk_end],
            convert_to_numpy=True,
            batch_size=64,
        )
        model_vectors = np.ascontiguousarray(model_vectors, dtype="float32")
        expected_shape = (chunk_end - chunk_start, EMBEDDING_DIM)
        if model_vectors.ndim != 2 or model_vectors.shape != expected_shape:
            raise ValueError("Embedding model returned an unexpected vector shape")
        # Normalize each field vector before applying its configured weight;
        # otherwise raw embedding magnitude can distort the intended weights.
        faiss.normalize_L2(model_vectors)

        for offset, vector in enumerate(model_vectors):
            row_index = pending_rows[chunk_start + offset]
            weight = pending_weights[chunk_start + offset]
            vectors[row_index] += vector * weight
            total_weights[row_index] += weight

    populated_rows = total_weights > 0
    vectors[populated_rows] /= total_weights[populated_rows, None]
    faiss.normalize_L2(vectors)
    return vectors


def _field_text(
    config: CategoryConfig,
    document: dict[str, Any],
    *,
    semantic_only: bool = False,
) -> str:
    parts: list[str] = []
    values = document.get("fields", {})
    for field_cfg in config.fields:
        if not field_cfg.searchable or (semantic_only and not field_cfg.semantic):
            continue
        value = values.get(field_cfg.key)
        if value is None:
            continue
        value_text = clean_searchable_text(value).strip()
        if value_text:
            # Field labels give the embedding model context without requiring
            # category-specific embedding code.
            parts.append(f"{field_cfg.label}: {value_text}")
    return " ".join(parts)


def _field_values_text(config: CategoryConfig, document: dict[str, Any]) -> str:
    """Join actual searchable values without synthetic field labels."""
    values = document.get("fields", {})
    return " ".join(
        clean_searchable_text(values.get(field_cfg.key)).strip()
        for field_cfg in config.fields
        if field_cfg.searchable
        and values.get(field_cfg.key) is not None
        and clean_searchable_text(values.get(field_cfg.key)).strip()
    )


def invalidate_category_index(
    category_id: str,
    *,
    cache: dict[str, CategoryIndex] | None = None,
) -> None:
    target_cache = _INDEXES if cache is None else cache
    with _INDEX_LOCK:
        target_cache.pop(category_id, None)


def clear_all_category_indexes(*, cache: dict[str, CategoryIndex] | None = None) -> None:
    """Evict all cached per-category indexes (useful for tests and maintenance)."""
    target_cache = _INDEXES if cache is None else cache
    with _INDEX_LOCK:
        target_cache.clear()
        if cache is None:
            _CATEGORY_BUILD_LOCKS.clear()


def sync_cached_config_version(
    category_id: str,
    *,
    config_version: int,
    index_version: int,
    cache: dict[str, CategoryIndex] | None = None,
) -> None:
    """Update cached config_version metadata after a query-time-only update without rebuilding."""
    target_cache = _INDEXES if cache is None else cache
    with _INDEX_LOCK:
        cached = target_cache.get(category_id)
        if cached is not None and cached.version == int(index_version):
            cached.config_version = int(config_version)


def _has_semantic_fields(config: CategoryConfig) -> bool:
    return any(
        field_cfg.searchable and field_cfg.semantic and field_cfg.weight > 0
        for field_cfg in config.fields
    )


def _has_semantic_values(config: CategoryConfig, documents: list[dict[str, Any]]) -> bool:
    return any(
        document.get("fields", {}).get(field_cfg.key) is not None
        and str(document.get("fields", {}).get(field_cfg.key)).strip()
        for document in documents
        for field_cfg in config.fields
        if field_cfg.searchable and field_cfg.semantic and field_cfg.weight > 0
    )


def _is_cached_index_compatible(
    cached: CategoryIndex | None,
    *,
    version: int,
    index_signature: str,
    config: CategoryConfig,
) -> bool:
    if cached is None:
        return False
    if cached.version != version:
        return False
    if cached.index_signature != index_signature:
        return False
    if (
        config.rules.semantic_enabled
        and cached.vectors_index is None
        and _has_semantic_fields(config)
        and _has_semantic_values(config, cached.documents)
    ):
        return False
    return True


def _build_category_index(
    config: CategoryConfig,
    documents: list[dict[str, Any]],
    *,
    version: int,
    config_version: int | None,
) -> CategoryIndex:
    vectors_index = None
    if (
        config.rules.semantic_enabled
        and _has_semantic_fields(config)
        and _has_semantic_values(config, documents)
    ):
        vectors = _build_weighted_semantic_vectors(config, documents)
        vectors_index = faiss.IndexFlatIP(EMBEDDING_DIM)
        vectors_index.add(vectors)

    combined_text = lambda doc: _field_text(config, doc)
    vocabulary = build_vocabulary(documents, combined_text)
    inverted_index = build_inverted_index(documents, combined_text)
    field_values: dict[str, set[str]] = {}
    for field_cfg in config.fields:
        if not field_cfg.searchable and not field_cfg.filterable:
            continue
        if not supports_discrete_field_values(field_cfg):
            field_values[field_cfg.key] = set()
            continue
        values: set[str] = set()
        for document in documents:
            raw_value = document.get("fields", {}).get(field_cfg.key)
            if raw_value is None:
                continue
            for clean_item in split_field_values(raw_value):
                min_value_length = (
                    1
                    if field_cfg.role == "skill"
                    or field_cfg.data_type in {"integer", "number", "boolean"}
                    else 2
                )
                normalized_item = _normalise(clean_item).replace(" ", "")
                if len(normalized_item) >= min_value_length:
                    values.add(clean_item)
        field_values[field_cfg.key] = values

    document_id_lookup: dict[str, set[int]] = {}
    for position, document in enumerate(documents):
        raw_id = str(document.get("document_id") or "").strip()
        if raw_id:
            document_id_lookup.setdefault(raw_id, set()).add(position)

    return CategoryIndex(
        version=version,
        documents=documents,
        vectors_index=vectors_index,
        vocabulary=vocabulary,
        inverted_index=inverted_index,
        field_values=field_values,
        document_id_lookup=document_id_lookup,
        ranking_statistics=build_corpus_statistics(config, documents),
        config_version=config_version,
        config_signature=config.model_dump_json(),
        index_signature=category_store.index_structure_signature(config),
    )


def get_category_index_statuses(
    *,
    cache: dict[str, CategoryIndex] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return a read-only snapshot of in-memory category index cache states."""
    target_cache = _INDEXES if cache is None else cache
    with _INDEX_LOCK:
        return {
            category_id: {
                "cached": True,
                "cached_index_version": int(entry.version),
                "cached_config_version": (
                    int(entry.config_version)
                    if entry.config_version is not None
                    else None
                ),
                "cached_document_count": len(entry.documents),
                "vector_index_built": entry.vectors_index is not None,
            }
            for category_id, entry in target_cache.items()
        }


def _get_category_index(
    category: dict[str, Any],
    *,
    cache: dict[str, CategoryIndex] | None = None,
) -> CategoryIndex:
    config: CategoryConfig = category["config"]
    category_id = config.category_id
    version = int(category["index_version"])
    config_version = (
        int(category["config_version"])
        if category.get("config_version") is not None
        else None
    )
    index_signature = category_store.index_structure_signature(config)
    target_cache = _INDEXES if cache is None else cache

    # Fast path: reuse compatible warm index without acquiring per-category build lock.
    with _INDEX_LOCK:
        cached = target_cache.get(category_id)
        if _is_cached_index_compatible(
            cached,
            version=version,
            index_signature=index_signature,
            config=config,
        ):
            assert cached is not None
            if config_version is not None and cached.config_version != config_version:
                cached.config_version = config_version
            return cached

    # Slow path: double-checked per-category lock prevents duplicate FAISS rebuilds
    # under concurrent searches while leaving other categories completely unblocked.
    build_lock = _get_category_build_lock(category_id)
    with build_lock:
        with _INDEX_LOCK:
            cached = target_cache.get(category_id)
            if _is_cached_index_compatible(
                cached,
                version=version,
                index_signature=index_signature,
                config=config,
            ):
                assert cached is not None
                if config_version is not None and cached.config_version != config_version:
                    cached.config_version = config_version
                return cached

        documents = category_store.list_documents(category_id)
        if not documents:
            raise ValueError(
                f"Category '{category_id}' has no indexed documents. Sync or ingest data first."
            )

        built = _build_category_index(
            config,
            documents,
            version=version,
            config_version=config_version,
        )
        with _INDEX_LOCK:
            target_cache[category_id] = built
        return built


def _query_understanding(
    query: str,
    config: CategoryConfig,
    documents: list[dict[str, Any]] | None = None,
    field_values: dict[str, set[str]] | None = None,
) -> dict[str, Any]:
    """Compatibility wrapper around the shared query interpretation module."""
    return interpret_query(
        query,
        config,
        documents=documents,
        field_values=field_values,
    )


def _lexical_score(
    query: str,
    config: CategoryConfig,
    document: dict[str, Any],
    *,
    synonym_expansions: list[dict[str, Any]] | None = None,
) -> tuple[float, list[str]]:
    expansions = synonym_expansions or []
    primary_synonym_tokens = {
        token
        for expansion in expansions
        for token in str(expansion.get("matched_term", "")).split()
    }
    query_tokens = [
        token
        for token in _normalise(query).split()
        if token not in _STOP_WORDS and token not in primary_synonym_tokens
    ]

    searchable_fields = [
        field_cfg for field_cfg in config.fields if field_cfg.searchable and field_cfg.weight > 0
    ]
    total_weight = sum(field_cfg.weight for field_cfg in searchable_fields)
    if total_weight <= 0:
        return 0.0, []

    values = document.get("fields", {})
    token_weights: dict[str, float] = {}
    matched_fields: list[str] = []
    for field_cfg in searchable_fields:
        value = _normalise(values.get(field_cfg.key))
        if not value:
            continue
        matched_tokens = [
            token for token in set(query_tokens) if contains_loose(token, value)
        ]
        if matched_tokens:
            matched_fields.append(field_cfg.key)
        for token in matched_tokens:
            token_weights[token] = max(token_weights.get(token, 0.0), field_cfg.weight)

        for index, expansion in enumerate(expansions):
            primary = str(expansion.get("matched_term", ""))
            alternatives = [str(term) for term in expansion.get("alternatives", [])]
            direct_match = bool(primary and _contains_phrase(value, primary))
            alternative_match = any(
                _contains_phrase(value, alternative) for alternative in alternatives
            )
            if direct_match:
                contribution = field_cfg.weight
            elif alternative_match:
                contribution = field_cfg.weight * 0.85
            else:
                continue
            group_key = f"__synonym_group_{index}"
            token_weights[group_key] = max(
                token_weights.get(group_key, 0.0), contribution
            )
            if field_cfg.key not in matched_fields:
                matched_fields.append(field_cfg.key)

    score = sum(token_weights.values()) / total_weight * 100.0
    return min(100.0, score), matched_fields


def _phrase_score(
    query: str,
    config: CategoryConfig,
    document: dict[str, Any],
) -> float:
    """Return a weighted exact-phrase signal for phrases within a longer query."""
    tokens = _normalise(query).split()
    if len(tokens) < 2:
        return 0.0

    phrases = {
        " ".join(tokens[start : start + size])
        for size in range(2, min(4, len(tokens)) + 1)
        for start in range(0, len(tokens) - size + 1)
    }
    searchable_fields = [
        field_cfg for field_cfg in config.fields if field_cfg.searchable and field_cfg.weight > 0
    ]
    total_weight = sum(field_cfg.weight for field_cfg in searchable_fields)
    if total_weight <= 0:
        return 0.0

    values = document.get("fields", {})
    best_weight = 0.0
    for field_cfg in searchable_fields:
        field_text = _normalise(values.get(field_cfg.key))
        if field_text and any(
            _contains_phrase(field_text, phrase) for phrase in phrases
        ):
            best_weight = max(best_weight, field_cfg.weight)
    return min(100.0, best_weight / total_weight * 100.0)


def _semantic_candidate_is_acceptable(
    score: float,
    query: str,
    config: CategoryConfig,
    document: dict[str, Any],
    *,
    synonym_expansions: list[dict[str, Any]] | None = None,
) -> bool:
    """Reject medium-confidence candidates supported by only one generic concept."""
    expansions = synonym_expansions or []
    primary_synonym_tokens = {
        token
        for expansion in expansions
        for token in _normalise(expansion.get("matched_term", "")).split()
    }
    direct_concepts = list(
        dict.fromkeys(
            token
            for token in _normalise(query).split()
            if token not in _STOP_WORDS and token not in primary_synonym_tokens
        )
    )

    normalised_target = _normalise(_field_values_text(config, document))
    target_tokens = {
        variant
        for token in normalised_target.split()
        if token not in _STOP_WORDS
        for variant in _token_forms(token)
    }

    matched_concepts = 0
    for token in direct_concepts:
        if any(variant in target_tokens for variant in _token_forms(token)):
            matched_concepts += 1

    valid_expansions = 0
    for expansion in expansions:
        primary = _normalise(expansion.get("matched_term", ""))
        alternatives = [
            _normalise(term)
            for term in expansion.get("alternatives", [])
            if _normalise(term)
        ]
        phrases = ([primary] if primary else []) + alternatives
        if not phrases:
            continue
        valid_expansions += 1
        if any(_contains_phrase(normalised_target, phrase) for phrase in phrases):
            matched_concepts += 1

    total_concepts = len(direct_concepts) + valid_expansions
    required_overlap = min(2, total_concepts)
    if total_concepts and matched_concepts >= required_overlap:
        return True
    semantic_only_threshold = min(
        100.0,
        max(90.0, config.rules.semantic_high_confidence_score + 10.0),
    )
    return score >= semantic_only_threshold


def _parse_boolean(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    text_value = str(value).strip().lower()
    if text_value in {"true", "1", "yes", "y"}:
        return True
    if text_value in {"false", "0", "no", "n"}:
        return False
    return None


def _coerce_filter_value(value: Any, data_type: str) -> Any:
    if value is None:
        return None
    if data_type == "integer":
        try:
            numeric = Decimal(str(value).strip())
        except (InvalidOperation, ValueError):
            raise ValueError(
                f"Expected an integer filter value, received {value!r}"
            ) from None
        if not numeric.is_finite() or numeric != numeric.to_integral_value():
            raise ValueError(
                f"Expected a finite integer filter value, received {value!r}"
            )
        return int(numeric)
    if data_type == "number":
        try:
            numeric = Decimal(str(value).strip())
            if not numeric.is_finite():
                raise InvalidOperation
            return numeric
        except (InvalidOperation, ValueError):
            raise ValueError(
                f"Expected a finite numeric filter value, received {value!r}"
            ) from None
    if data_type == "boolean":
        parsed = _parse_boolean(value)
        if parsed is None:
            raise ValueError(f"Expected a boolean filter value, received {value!r}")
        return parsed
    if data_type == "date":
        try:
            if isinstance(value, datetime):
                parsed = value
            elif isinstance(value, date):
                parsed = datetime.combine(value, datetime.min.time())
            else:
                text_value = str(value).strip().replace("Z", "+00:00")
                parsed = datetime.fromisoformat(text_value)
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
            return parsed
        except (TypeError, ValueError):
            raise ValueError(
                f"Expected an ISO date or datetime filter value, received {value!r}"
            ) from None
    return _normalise(value)


def _raw_field_values(value: Any, data_type: str) -> list[Any]:
    if value is None:
        return []
    if data_type in {"integer", "number", "boolean", "date"}:
        return [value]
    return split_field_values(value)


def _compare_filter_value(
    actual: Any,
    expected: Any,
    data_type: str,
    operator: str,
) -> bool:
    if operator == "contains":
        if actual is None:
            return False
        return _contains_phrase(_normalise(actual), _normalise(expected))
    try:
        actual_value = _coerce_filter_value(actual, data_type)
        expected_value = _coerce_filter_value(expected, data_type)
    except ValueError:
        return False
    if operator == "eq":
        return actual_value == expected_value
    if operator == "ne":
        return actual_value != expected_value
    if operator == "gte":
        return (
            actual_value is not None
            and expected_value is not None
            and actual_value >= expected_value
        )
    if operator == "lte":
        return (
            actual_value is not None
            and expected_value is not None
            and actual_value <= expected_value
        )
    return False


def _validate_query_filters(
    config: CategoryConfig,
    filters: list[dict[str, Any]],
) -> None:
    fields = {field_cfg.key: field_cfg for field_cfg in config.fields}
    for item in filters:
        field_cfg = fields.get(str(item.get("field", "")).strip())
        if field_cfg is None or not field_cfg.filterable:
            raise ValueError(
                f"Field '{item.get('field')}' is not configured as filterable"
            )
        operator = item.get("operator")
        data_type = field_cfg.data_type
        allowed = {"eq", "ne", "in", "is_null", "not_null"}
        if data_type in {"text", "keyword"}:
            allowed.add("contains")
        if data_type in {"integer", "number", "date"}:
            allowed.update({"gte", "lte", "between"})
        if operator not in allowed:
            raise ValueError(
                f"Operator '{operator}' is not valid for {data_type} field '{field_cfg.key}'"
            )
        if operator in {"eq", "ne", "contains", "gte", "lte"}:
            _coerce_filter_value(item.get("value"), data_type)
        if operator == "in":
            if not item.get("values"):
                raise ValueError(f"Filter '{field_cfg.key}' requires one or more values")
            for value in item["values"]:
                _coerce_filter_value(value, data_type)
        if operator == "between":
            values = item.get("values") or []
            if len(values) != 2:
                raise ValueError(
                    f"Between filter for '{field_cfg.key}' requires exactly two values"
                )
            low, high = (_coerce_filter_value(value, data_type) for value in values)
            if low > high:
                raise ValueError(
                    f"Between filter lower bound exceeds upper bound for '{field_cfg.key}'"
                )


def _document_matches_filter(
    document: dict[str, Any],
    field_cfg: Any,
    item: dict[str, Any],
) -> bool:
    raw = document.get("fields", {}).get(field_cfg.key)
    operator = item["operator"]
    values = _raw_field_values(raw, field_cfg.data_type)
    if operator == "is_null":
        return not values
    if operator == "not_null":
        return bool(values)
    if operator == "in":
        expected = item.get("values", [])
        return any(
            _compare_filter_value(actual, candidate, field_cfg.data_type, "eq")
            for actual in values
            for candidate in expected
        )
    if operator == "ne":
        return bool(values) and not any(
            _compare_filter_value(actual, item.get("value"), field_cfg.data_type, "eq")
            for actual in values
        )
    if operator == "between":
        low, high = item["values"]
        return any(
            _compare_filter_value(actual, low, field_cfg.data_type, "gte")
            and _compare_filter_value(actual, high, field_cfg.data_type, "lte")
            for actual in values
        )
    return any(
        _compare_filter_value(actual, item.get("value"), field_cfg.data_type, operator)
        for actual in values
    )


def _document_matches_query_constraint(
    document: dict[str, Any],
    field_cfg: Any,
    constraint: dict[str, Any],
) -> bool:
    actual_values = _raw_field_values(
        document.get("fields", {}).get(field_cfg.key), field_cfg.data_type
    )
    expected_values = constraint.get("values", [])
    if not actual_values or not expected_values:
        return False
    matched = [
        any(
            _compare_filter_value(actual, expected, field_cfg.data_type, "eq")
            for actual in actual_values
        )
        for expected in expected_values
    ]
    return all(matched) if field_cfg.query_match == "all" else any(matched)


def _query_constraint_match_ratio(
    document: dict[str, Any],
    field_cfg: Any,
    constraint: dict[str, Any],
) -> float:
    """Return the fraction (0.0..1.0) of distinct constraint concepts matched by document."""
    actual_values = _raw_field_values(
        document.get("fields", {}).get(field_cfg.key), field_cfg.data_type
    )
    expected_values = constraint.get("values", [])
    if not actual_values or not expected_values:
        return 0.0
    matched_by_value: dict[str, bool] = {}
    norm_by_value: dict[str, str] = {}
    for expected in expected_values:
        key = str(expected)
        norm_by_value[key] = _normalise(expected)
        matched_by_value[key] = any(
            _compare_filter_value(actual, expected, field_cfg.data_type, "eq")
            for actual in actual_values
        )
    if field_cfg.query_match == "all":
        return 1.0 if all(matched_by_value.values()) else 0.0

    keys = list(dict.fromkeys(str(v) for v in expected_values))
    maximal_keys: list[str] = []
    subsumed_by: dict[str, list[str]] = {}
    for key in keys:
        norm_key = norm_by_value[key]
        enclosing = [
            other
            for other in keys
            if other != key
            and len(norm_by_value[other]) > len(norm_key)
            and _contains_phrase(norm_by_value[other], norm_key)
        ]
        if enclosing:
            longest_parent = max(enclosing, key=lambda item: len(norm_by_value[item]))
            subsumed_by.setdefault(longest_parent, []).append(key)
        else:
            maximal_keys.append(key)

    if not maximal_keys:
        maximal_keys = keys

    concept_scores: list[float] = []
    for maximal_key in maximal_keys:
        if matched_by_value.get(maximal_key, False):
            concept_scores.append(1.0)
        elif any(
            matched_by_value.get(sub, False)
            for sub in subsumed_by.get(maximal_key, [])
        ):
            concept_scores.append(0.5)
        else:
            concept_scores.append(0.0)
    return sum(concept_scores) / len(maximal_keys)


def _apply_result_filters(
    documents: list[dict[str, Any]],
    config: CategoryConfig,
    constraints: list[dict[str, Any]],
    explicit_filters: list[dict[str, Any]],
) -> tuple[set[int], dict[str, Any]]:
    """Apply configured required query constraints and explicit API filters."""
    _validate_query_filters(config, explicit_filters)
    fields = {field_cfg.key: field_cfg for field_cfg in config.fields}
    required_constraints = [
        item for item in constraints if item.get("applied_as") == "hard_filter"
    ]
    eligible: set[int] = set()
    for position, document in enumerate(documents):
        matches_required = all(
            _document_matches_query_constraint(document, fields[item["field"]], item)
            for item in required_constraints
        )
        matches_explicit = all(
            _document_matches_filter(document, fields[item["field"]], item)
            for item in explicit_filters
        )
        if matches_required and matches_explicit:
            eligible.add(position)

    info = {
        "filters_applied": bool(required_constraints or explicit_filters),
        "automatic_filters": required_constraints,
        "explicit_filters": explicit_filters,
        "filtered_document_count": len(documents) - len(eligible),
        "eligible_document_count": len(eligible),
    }
    return eligible, info


def _preferred_constraint_bonus(
    document: dict[str, Any],
    config: CategoryConfig,
    constraints: list[dict[str, Any]],
) -> float:
    """Apply a small generic boost for recognized field values."""
    fields = {field_cfg.key: field_cfg for field_cfg in config.fields}
    hints = [
        item
        for item in constraints
        if item.get("applied_as") == "ranking_hint_only" and item.get("field") in fields
    ]
    if not hints:
        return 0.0

    role_boosts = {
        "title": 1.5,
        "skill": 1.4,
        "category": 1.2,
        "location": 1.1,
        "description": 0.8,
        "general": 0.8,
    }
    matched_weight = 0.0
    total_weight = 0.0
    for item in hints:
        field_cfg = fields[item["field"]]
        weight = max(float(field_cfg.weight), 1.0) * role_boosts.get(field_cfg.role, 0.8)
        total_weight += weight
        matched_weight += weight * _query_constraint_match_ratio(
            document, field_cfg, item
        )
    return round(6.0 * matched_weight / total_weight, 2) if total_weight else 0.0


def _term_boost_adjustment(
    document: dict[str, Any],
    config: CategoryConfig,
) -> tuple[float, list[dict[str, Any]]]:
    """Apply deterministic per-term boost or demotion rules to a matched candidate."""
    rules = getattr(config, "term_boosts", None) or []
    if not rules:
        return 0.0, []

    values = document.get("fields", {})
    searchable_fields = [field_cfg for field_cfg in config.fields if field_cfg.searchable]
    field_map = {field_cfg.key: field_cfg for field_cfg in config.fields}
    total_boost = 0.0
    matched_rules: list[dict[str, Any]] = []

    for rule in rules:
        target_fields = (
            [field_map[rule.field_key]]
            if rule.field_key is not None and rule.field_key in field_map
            else searchable_fields
        )
        matched_in: list[str] = []
        for field_cfg in target_fields:
            raw_val = values.get(field_cfg.key)
            if raw_val is None:
                continue
            norm_val = _normalise(raw_val)
            if norm_val and _contains_phrase(norm_val, rule.term):
                matched_in.append(field_cfg.key)
        if matched_in:
            delta = float(rule.boost)
            total_boost += delta
            matched_rules.append(
                {
                    "term": rule.term,
                    "field_key": rule.field_key,
                    "matched_fields": matched_in,
                    "boost": round(delta, 2),
                }
            )
    return round(total_boost, 2), matched_rules


def _execute_search_with_index(
    *,
    query: str,
    category_id: str,
    config: CategoryConfig,
    index: CategoryIndex,
    config_version: int,
    page: int = 1,
    page_size: int = 10,
    filters: list[dict[str, Any]] | None = None,
    public_only: bool = False,
) -> dict[str, Any]:
    """Execute hybrid BM25F + FAISS + RRF + term-boost search against a prepared index."""
    public_field_keys: set[str] | None = (
        {
            field_cfg.key
            for field_cfg in config.fields
            if getattr(field_cfg, "public_visible", True)
        }
        if public_only
        else None
    )
    docs = index.documents
    understanding = interpret_query(query, config, field_values=index.field_values)
    lexical_query = correct_query(understanding["lexical_query"], index.vocabulary)
    explicit_filters = filters or []
    if public_field_keys is not None:
        for item in explicit_filters:
            filter_field = str(item.get("field", "")).strip()
            if filter_field and filter_field not in public_field_keys:
                raise ValueError(
                    f"Field '{filter_field}' is not available for public search filtering"
                )
    eligible_positions, filter_info = _apply_result_filters(
        docs, config, understanding.get("constraints", []), explicit_filters
    )
    exact_identifier_positions = index.document_id_lookup.get(query.strip(), set())
    synonym_expansions = understanding.get("synonym_expansions", [])
    expansion_terms = [
        term
        for expansion in synonym_expansions
        for term in expansion.get("alternatives", [])
    ]
    expanded_lexical_query = " ".join([lexical_query, *expansion_terms]).strip()

    semantic_scores: dict[int, float] = {}
    semantic_rejected_count = 0
    if (
        not exact_identifier_positions
        and config.rules.semantic_enabled
        and index.vectors_index is not None
    ):
        query_vector = get_model().encode([query], convert_to_numpy=True)
        query_vector = np.asarray(query_vector, dtype="float32")
        faiss.normalize_L2(query_vector)
        limit = min(config.rules.semantic_candidate_limit, len(docs))
        similarities, positions = index.vectors_index.search(query_vector, limit)
        for similarity, position in zip(similarities[0], positions[0]):
            if position < 0:
                continue
            semantic_score = max(0.0, float(similarity) * 100.0)
            if not _semantic_candidate_is_acceptable(
                semantic_score,
                lexical_query,
                config,
                docs[int(position)],
                synonym_expansions=synonym_expansions,
            ):
                semantic_rejected_count += 1
                continue
            if semantic_score >= config.rules.semantic_min_score:
                semantic_scores[int(position)] = semantic_score
            else:
                semantic_rejected_count += 1

    searchable_config_fields = {field_cfg.key: field_cfg for field_cfg in config.fields}
    hint_constraints = [
        item
        for item in understanding.get("constraints", [])
        if item.get("applied_as") == "ranking_hint_only"
        and item.get("field") in searchable_config_fields
    ]
    hint_positions: set[int] = set()
    if hint_constraints and not exact_identifier_positions:
        for position in eligible_positions:
            document = docs[position]
            if any(
                _document_matches_query_constraint(
                    document,
                    searchable_config_fields[item["field"]],
                    item,
                )
                for item in hint_constraints
            ):
                hint_positions.add(position)

    lexical_terms = [
        token
        for token in _normalise(expanded_lexical_query).split()
        if token not in _STOP_WORDS
    ]
    lexical_positions = (
        candidate_indices(expanded_lexical_query, index.inverted_index, len(docs))
        if config.rules.lexical_enabled
        and not exact_identifier_positions
        and lexical_terms
        else set()
    )
    candidate_positions = (
        set(exact_identifier_positions)
        if exact_identifier_positions
        else lexical_positions | set(semantic_scores) | hint_positions
    ) & eligible_positions

    ranking_statistics = index.ranking_statistics or build_corpus_statistics(config, docs)
    lexical_evidence: dict[int, tuple[float, list[str], dict[str, Any]]] = {}
    if config.rules.lexical_enabled and not exact_identifier_positions:
        for position in lexical_positions & eligible_positions:
            lexical_evidence[position] = score_bm25f(
                lexical_query,
                config,
                docs[position],
                ranking_statistics,
                synonym_expansions=synonym_expansions,
                stop_words=_STOP_WORDS,
            )

    lexical_order = sorted(
        (
            position
            for position, evidence in lexical_evidence.items()
            if evidence[0] > 0
        ),
        key=lambda position: (
            lexical_evidence[position][0],
            lexical_evidence[position][2]["query_term_coverage"],
        ),
        reverse=True,
    )
    semantic_order = sorted(
        (position for position in semantic_scores if position in eligible_positions),
        key=lambda position: semantic_scores[position],
        reverse=True,
    )
    lexical_ranks = {
        position: rank for rank, position in enumerate(lexical_order, start=1)
    }
    semantic_ranks = {
        position: rank for rank, position in enumerate(semantic_order, start=1)
    }
    hybrid_available = bool(lexical_ranks and semantic_ranks)
    max_bm25f_raw = max(
        (
            lexical_evidence[position][2]["bm25f_raw"]
            for position in lexical_order
        ),
        default=0.0,
    )
    max_query_coverage = max(
        (
            lexical_evidence[position][2]["query_term_coverage"]
            for position in lexical_order
        ),
        default=0.0,
    )
    max_semantic_score = max(
        (semantic_scores[position] for position in semantic_order),
        default=0.0,
    )

    scored: list[dict[str, Any]] = []
    for position in sorted(candidate_positions):
        document = docs[position]
        exact_identifier_match = position in exact_identifier_positions
        lexical_score, matched_fields, lexical_details = lexical_evidence.get(
            position,
            (
                0.0,
                [],
                {
                    "bm25f_raw": 0.0,
                    "query_term_coverage": 0.0,
                    "matched_terms": [],
                    "missing_terms": [],
                    "matched_term_fields": {},
                    "title_coverage": 0.0,
                    "non_semantic_title_coverage": 0.0,
                    "phrase_score": 0.0,
                    "phrase_match": False,
                },
            ),
        )
        semantic_score = semantic_scores.get(position, 0.0)
        if exact_identifier_match:
            lexical_score = 100.0
            matched_fields = ["document_id"]
            lexical_details = {
                "bm25f_raw": 0.0,
                "query_term_coverage": 1.0,
                "matched_terms": ["document_id"],
                "missing_terms": [],
                "matched_term_fields": {"document_id": ["document_id"]},
                "title_coverage": 1.0,
                "non_semantic_title_coverage": 0.0,
                "phrase_score": 0.0,
                "phrase_match": False,
            }

        lexical_rank = lexical_ranks.get(position)
        semantic_rank = semantic_ranks.get(position)
        preferred_bonus = _preferred_constraint_bonus(
            document, config, understanding.get("constraints", [])
        )
        if (
            not exact_identifier_match
            and lexical_score <= 0
            and semantic_score <= 0
            and preferred_bonus <= 0
        ):
            continue

        raw_rrf = 0.0
        if exact_identifier_match:
            base_score = 100.0
        elif hybrid_available:
            lex_weight = config.rules.lexical_weight if config.rules.lexical_enabled else 0.0
            sem_weight = config.rules.semantic_weight if config.rules.semantic_enabled else 0.0
            raw_rrf = reciprocal_rank_fusion_score(
                lexical_rank,
                semantic_rank,
                lexical_weight=lex_weight,
                semantic_weight=sem_weight,
            )
            relative_lex = (
                lexical_details["bm25f_raw"] / max_bm25f_raw
                if max_bm25f_raw > 0 and lexical_rank is not None
                else 0.0
            )
            relative_sem = (
                semantic_score / max_semantic_score
                if max_semantic_score > 0 and semantic_rank is not None
                else 0.0
            )
            base_score = hybrid_fusion_score(
                lexical_rank,
                semantic_rank,
                lexical_score=lexical_score,
                semantic_score=semantic_score,
                lexical_weight=lex_weight,
                semantic_weight=sem_weight,
                relative_lexical_score=relative_lex,
                relative_semantic_score=relative_sem,
                max_query_coverage=max_query_coverage,
                non_semantic_title_coverage=lexical_details.get(
                    "non_semantic_title_coverage", 0.0
                ),
            )
        elif lexical_ranks:
            base_score = lexical_score
        else:
            base_score = semantic_score

        if not exact_identifier_match and base_score <= 0 and preferred_bonus <= 0:
            continue

        if exact_identifier_match:
            term_boost_total, matched_term_boosts = 0.0, []
            score = 100.0
        else:
            term_boost_total, matched_term_boosts = _term_boost_adjustment(
                document, config
            )
            score = max(0.0, min(100.0, base_score + preferred_bonus + term_boost_total))

        exposed_matched_fields = (
            [
                key
                for key in matched_fields
                if key == "document_id" or key in public_field_keys
            ]
            if public_field_keys is not None
            else matched_fields
        )
        raw_matched_term_fields = lexical_details.get("matched_term_fields", {})
        exposed_matched_term_fields = (
            {
                term: [
                    key
                    for key in field_list
                    if key == "document_id" or key in public_field_keys
                ]
                for term, field_list in raw_matched_term_fields.items()
            }
            if public_field_keys is not None
            else raw_matched_term_fields
        )
        ranking_signals: dict[str, Any] = {
            "engine": "bm25f_rrf_v2",
            "fusion": "rrf" if hybrid_available else "single_channel",
            "lexical_rank": lexical_rank,
            "semantic_rank": semantic_rank,
            "bm25f_raw": lexical_details["bm25f_raw"],
            "query_term_coverage": lexical_details["query_term_coverage"],
            "matched_terms": lexical_details["matched_terms"],
            "missing_terms": lexical_details["missing_terms"],
            "matched_term_fields": exposed_matched_term_fields,
            "title_coverage": lexical_details.get("title_coverage", 0.0),
            "non_semantic_title_coverage": lexical_details.get(
                "non_semantic_title_coverage", 0.0
            ),
            "phrase_match": lexical_details["phrase_match"],
            "rrf_score": round(raw_rrf, 2),
            "rank_fusion_score": round(base_score, 2),
            "constraint_boost": preferred_bonus,
            "term_boost": term_boost_total,
        }
        if matched_term_boosts:
            if public_field_keys is not None:
                exposed_term_boosts = [
                    {
                        **entry,
                        "matched_fields": [
                            k for k in entry.get("matched_fields", []) if k in public_field_keys
                        ],
                    }
                    for entry in matched_term_boosts
                    if entry.get("field_key") is None
                    or entry.get("field_key") in public_field_keys
                ]
                if exposed_term_boosts:
                    ranking_signals["matched_term_boosts"] = exposed_term_boosts
            else:
                ranking_signals["matched_term_boosts"] = matched_term_boosts

        doc_fields = document.get("fields", {})
        exposed_fields = (
            {k: v for k, v in doc_fields.items() if k in public_field_keys}
            if public_field_keys is not None
            else doc_fields
        )
        result = {
            "id": document["document_id"],
            "title": document.get("title") or document["document_id"],
            "fields": exposed_fields,
            "metadata": document.get("metadata", {}),
            "score": round(score, 2),
            "lexical_score": round(lexical_score, 2),
            "phrase_score": round(lexical_details["phrase_score"], 2),
            "semantic_score": round(semantic_score, 2),
            "preferred_filter_bonus": preferred_bonus,
            "matched_fields": exposed_matched_fields,
            "ranking_signals": ranking_signals,
            "exact_identifier_match": exact_identifier_match,
            "category": category_id,
        }
        scored.append(result)

    scored.sort(
        key=lambda item: (
            item["exact_identifier_match"],
            item["score"],
            item["lexical_score"],
            item["semantic_score"],
            item["ranking_signals"]["query_term_coverage"],
        ),
        reverse=True,
    )
    total = len(scored)
    offset = (page - 1) * page_size
    if public_field_keys is not None:
        exposed_matched_values = {
            k: v
            for k, v in understanding.get("matched_values", {}).items()
            if k in public_field_keys
        }
        exposed_understanding = {
            **understanding,
            "field_hints": {
                k: v
                for k, v in understanding.get("field_hints", {}).items()
                if k in public_field_keys
            },
            "matched_aliases": {
                k: v
                for k, v in understanding.get("matched_aliases", {}).items()
                if k in public_field_keys
            },
            "matched_fields": {
                k: v
                for k, v in understanding.get("matched_fields", {}).items()
                if k in public_field_keys
            },
            "matched_values": exposed_matched_values,
            "constraints": [
                c
                for c in understanding.get("constraints", [])
                if c.get("field") in public_field_keys
            ],
        }
        exposed_filter_info = {
            **filter_info,
            "automatic_filters": [
                c
                for c in filter_info.get("automatic_filters", [])
                if c.get("field") in public_field_keys
            ],
        }
    else:
        exposed_understanding = understanding
        exposed_filter_info = filter_info

    return {
        "query": query,
        "category": category_id,
        "query_understanding": exposed_understanding,
        "query_plan": {
            "query_type": exposed_understanding["query_type"],
            "matched_aliases": exposed_understanding["matched_aliases"],
            "matched_values": exposed_understanding["matched_values"],
            "constraints": exposed_understanding["constraints"],
            "unmatched_tokens": exposed_understanding["unmatched_tokens"],
            "lexical_query": lexical_query,
            "expanded_lexical_query": expanded_lexical_query,
            "synonym_expansions": synonym_expansions,
            "semantic_query": query,
            **exposed_filter_info,
            "ranking_engine": "bm25f_rrf_v2",
            "ranking_fusion": "reciprocal_rank_fusion" if hybrid_available else "single_channel",
            "lexical_candidates": len(lexical_order),
            "semantic_candidates_kept": len(semantic_order),
            "semantic_candidates_rejected": semantic_rejected_count,
            "semantic_high_confidence_score": config.rules.semantic_high_confidence_score,
            "explanation": exposed_understanding["explanation"],
        },
        "corrected_query": lexical_query,
        "data": scored[offset : offset + page_size],
        "total_count": total,
        "page": page,
        "page_size": page_size,
        "config_version": int(config_version),
        "index_version": index.version,
    }


def search_category(
    *,
    query: str,
    category_id: str,
    page: int = 1,
    page_size: int = 10,
    filters: list[dict[str, Any]] | None = None,
    cache: dict[str, CategoryIndex] | None = None,
    category: dict[str, Any] | None = None,
    public_only: bool = False,
) -> dict[str, Any]:
    """Search one category with shared BM25F retrieval and hybrid rank fusion."""
    if category is None:
        category = category_store.get_category(category_id)
    else:
        loaded_config = category.get("config")
        if loaded_config is None or loaded_config.category_id != category_id:
            raise ValueError(
                f"Preloaded category does not match requested category_id '{category_id}'"
            )
    config: CategoryConfig = category["config"]
    if category["status"] != "active" or not config.active:
        raise ValueError(f"Category '{category_id}' is not active")

    index = (
        _get_category_index(category)
        if cache is None
        else _get_category_index(category, cache=cache)
    )
    return _execute_search_with_index(
        query=query,
        category_id=category_id,
        config=config,
        index=index,
        config_version=int(category["config_version"]),
        page=page,
        page_size=page_size,
        filters=filters,
        public_only=public_only,
    )


def preview_search_category(
    *,
    query: str,
    category_id: str,
    draft_config: CategoryConfig,
    page: int = 1,
    page_size: int = 10,
    filters: list[dict[str, Any]] | None = None,
    cache: dict[str, CategoryIndex] | None = None,
) -> dict[str, Any]:
    """Execute a dry-run search against an unsaved draft config without mutating live state.

    Reuses the live cached index read-only when index structure matches; otherwise
    builds an ephemeral in-memory index that is never stored into ``_INDEXES``.
    """
    if draft_config.category_id != category_id:
        raise ValueError("draft_config.category_id must match category_id")

    live_category = category_store.get_category(category_id)
    live_config_version = int(live_category["config_version"])
    live_index_version = int(live_category["index_version"])
    draft_index_signature = category_store.index_structure_signature(draft_config)
    target_cache = _INDEXES if cache is None else cache

    reused_live_index = False
    cached_docs: list[dict[str, Any]] | None = None
    index: CategoryIndex | None = None

    with _INDEX_LOCK:
        cached = target_cache.get(category_id)
        if _is_cached_index_compatible(
            cached,
            version=live_index_version,
            index_signature=draft_index_signature,
            config=draft_config,
        ):
            index = cached
            reused_live_index = True
        elif cached is not None and cached.version == live_index_version:
            cached_docs = cached.documents

    if index is None:
        documents = (
            cached_docs
            if cached_docs is not None
            else category_store.list_documents(category_id)
        )
        if not documents:
            raise ValueError(
                f"Category '{category_id}' has no indexed documents. Sync or ingest data first."
            )
        index = _build_category_index(
            draft_config,
            documents,
            version=live_index_version,
            config_version=live_config_version,
        )

    result = _execute_search_with_index(
        query=query,
        category_id=category_id,
        config=draft_config,
        index=index,
        config_version=live_config_version,
        page=page,
        page_size=page_size,
        filters=filters,
    )
    result["is_draft_preview"] = True
    result["reused_live_index"] = reused_live_index
    return result

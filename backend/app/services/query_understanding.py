"""Deterministic query interpretation for configuration-driven search engines.

The interpreter is category-local: aliases and values come only from the
selected category. Exact values can become actual query-time filters only when
an administrator explicitly configures that field as filterable with
query_filter_mode="required".
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from app.schemas.platform import CategoryConfig
from app.services.platform_common import clean_searchable_text

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[+#]+)?")
_STOP_WORDS = {
    "a", "an", "and", "at", "by", "find", "for", "from", "get", "in", "is",
    "me", "near", "need", "of", "on", "or", "search", "show", "the", "to",
    "want", "with",
}


@dataclass(frozen=True)
class DiscreteValueMatcher:
    """Pre-indexed O(1) n-gram phrase matcher for discrete filterable facet fields."""

    phrase_to_entries: dict[str, tuple[tuple[str, str], ...]]
    max_phrase_tokens: int


def normalise_query(value: Any) -> str:
    """Return the token-normalised form used by the generic search pipeline."""
    return " ".join(_TOKEN_RE.findall(clean_searchable_text(value).lower()))


def contains_phrase(normal_query: str, phrase: str) -> bool:
    """Match a whole phrase, not a substring inside another token."""
    phrase_text = normalise_query(phrase)
    if not normal_query or not phrase_text:
        return False
    # Fast exact token-boundary check when normal_query is already space-delimited tokens.
    if f" {phrase_text} " in f" {normal_query} ":
        return True
    pattern = r"(?<![a-z0-9+#])" + re.escape(phrase_text) + r"(?![a-z0-9+#])"
    return re.search(pattern, normal_query) is not None


def split_field_values(value: Any) -> list[str]:
    """Split common multi-value source fields without splitting ordinary phrases."""
    if value is None:
        return []
    return [
        item.strip()
        for item in re.split(r"[,;|\n]+", str(value))
        if item and item.strip()
    ]


def _can_index_discrete_field_values(field: Any) -> bool:
    """Return True if a field is structurally eligible for discrete facet indexing.

    Excludes high-cardinality title/description prose fields and numeric/date range
    fields; includes filterable discrete fields regardless of current query_filter_mode
    so toggling query_filter_mode between none/preferred/required never needs an index rebuild.
    """
    if not getattr(field, "filterable", False):
        return False
    data_type = str(getattr(field, "data_type", "text"))
    if data_type in {"integer", "number", "date"}:
        return False
    role = str(getattr(field, "role", "general"))
    if role in {"title", "description"}:
        return False
    return True


def supports_discrete_field_values(field: Any) -> bool:
    """Return True when a field actively extracts discrete query constraints."""
    if not _can_index_discrete_field_values(field):
        return False
    query_filter_mode = str(getattr(field, "query_filter_mode", "none"))
    return query_filter_mode in {"preferred", "required"}


def build_discrete_value_matcher(
    config: CategoryConfig,
    documents: list[dict[str, Any]],
    *,
    field_values: dict[str, set[str]] | None = None,
) -> DiscreteValueMatcher:
    """Build an index-time normalized phrase -> (field_key, raw_value) lookup table."""
    phrase_buckets: dict[str, list[tuple[str, str]]] = {}
    max_tokens = 0

    for field in config.fields:
        if not _can_index_discrete_field_values(field):
            continue
        min_length = 1 if field.role == "skill" or field.data_type == "boolean" else 2
        if field_values is not None:
            raw_candidates = field_values.get(field.key, set())
        else:
            raw_candidates = set()
            for document in documents:
                raw_value = document.get("fields", {}).get(field.key)
                if raw_value is None:
                    continue
                for clean_item in split_field_values(raw_value):
                    raw_candidates.add(clean_item)

        seen_pairs: set[tuple[str, str]] = set()
        for candidate in raw_candidates:
            value_text = str(candidate).strip()
            normalised_value = normalise_query(value_text)
            if not normalised_value:
                continue
            if len(normalised_value.replace(" ", "")) < min_length:
                continue
            pair = (field.key, value_text)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            phrase_buckets.setdefault(normalised_value, []).append(pair)
            token_count = normalised_value.count(" ") + 1
            if token_count > max_tokens:
                max_tokens = token_count

    return DiscreteValueMatcher(
        phrase_to_entries={
            phrase: tuple(entries) for phrase, entries in phrase_buckets.items()
        },
        max_phrase_tokens=max_tokens,
    )


def _protects_exact_values_from_synonyms(field: Any) -> bool:
    """Return True when matched values in this field should block synonym expansion."""
    role = str(getattr(field, "role", "general"))
    filterable = bool(getattr(field, "filterable", False))
    query_filter_mode = str(getattr(field, "query_filter_mode", "none"))
    if filterable and query_filter_mode == "required":
        return True
    if role == "title":
        return True
    if role == "skill" and query_filter_mode != "preferred":
        return True
    return False


def _phrase_variants(phrase: str) -> tuple[str, ...]:
    """Return conservative singular/plural forms for a configured alias."""
    words = phrase.split()
    if not words:
        return ()
    last = words[-1]
    if len(last) < 3:
        return (phrase,)
    if last.endswith("y") and len(last) > 1 and last[-2] not in "aeiou":
        plural = last[:-1] + "ies"
    elif last.endswith(("s", "x", "z", "ch", "sh")):
        plural = last + "es"
    else:
        plural = last + "s"
    plural_phrase = " ".join([*words[:-1], plural])
    return (phrase, plural_phrase) if plural_phrase != phrase else (phrase,)


def _without_phrases(query: str, phrases: set[str]) -> str:
    result = query
    for phrase in sorted(phrases, key=lambda item: (-len(item), item)):
        if not phrase:
            continue
        pattern = r"(?<![a-z0-9+#])" + re.escape(phrase) + r"(?![a-z0-9+#])"
        result = re.sub(pattern, " ", result)
    return " ".join(result.split())


def _expand_synonym_groups(
    query: str,
    groups: list[Any],
    protected_phrases: set[str],
) -> tuple[str, list[dict[str, Any]]]:
    """Expand category-local synonyms without rewriting exact indexed values."""
    normalised_query = normalise_query(query)
    additions: list[str] = []
    expansions: list[dict[str, Any]] = []
    seen_additions: set[str] = set(normalised_query.split())

    for group in groups:
        terms = [
            normalise_query(term)
            for term in getattr(group, "terms", [])
        ]
        terms = [term for term in terms if len(term.replace(" ", "")) >= 2]
        matched = [
            term
            for term in terms
            if contains_phrase(normalised_query, term) and term not in protected_phrases
        ]
        if not matched:
            continue

        matched_term = sorted(matched, key=lambda item: (-len(item), item))[0]
        alternatives = [
            term
            for term in terms
            if term != matched_term
            and term not in protected_phrases
            and (
                not contains_phrase(normalised_query, term)
                or contains_phrase(matched_term, term)
            )
            and (
                term not in seen_additions
                or contains_phrase(matched_term, term)
            )
        ]
        if not alternatives:
            continue

        expansions.append(
            {
                "matched_term": matched_term,
                "alternatives": alternatives,
            }
        )
        for alternative in alternatives:
            if not contains_phrase(normalised_query, alternative) and alternative not in seen_additions:
                additions.extend(alternative.split())
            seen_additions.add(alternative)

    return " ".join([query, *additions]).strip(), expansions


def interpret_query(
    query: str,
    config: CategoryConfig,
    *,
    field_values: dict[str, set[str]] | None = None,
    documents: list[dict[str, Any]] | None = None,
    discrete_matcher: DiscreteValueMatcher | None = None,
) -> dict[str, Any]:
    """Build a transparent field/value plan using only this category's schema."""
    normalised = normalise_query(query)
    padded_normalised = f" {normalised} " if normalised else ""
    matched_aliases: dict[str, list[str]] = {}
    matched_values: dict[str, list[str]] = {}
    matched_fields: dict[str, list[str]] = {}
    alias_phrases: set[str] = set()
    recognised_phrases: set[str] = set()
    protected_value_phrases: set[str] = set()

    active_discrete_fields: dict[str, Any] = {}
    aliases_by_field: dict[str, set[str]] = {}

    for field in config.fields:
        if not field.searchable and not field.filterable:
            continue

        aliases: set[str] = set()
        if padded_normalised:
            for alias in field.aliases:
                alias_text = normalise_query(alias)
                if len(alias_text.replace(" ", "")) < 2:
                    continue
                for variant in _phrase_variants(alias_text):
                    if f" {variant} " in padded_normalised:
                        aliases.add(alias.strip())
                        alias_phrases.add(variant)
                        recognised_phrases.add(variant)
                        break
        if aliases:
            aliases_by_field[field.key] = aliases

        if supports_discrete_field_values(field):
            active_discrete_fields[field.key] = field

    values_by_field: dict[str, set[str]] = {}
    if normalised and active_discrete_fields:
        matcher = discrete_matcher
        if matcher is None:
            matcher = build_discrete_value_matcher(
                config,
                documents or [],
                field_values=field_values,
            )
        if matcher.phrase_to_entries and matcher.max_phrase_tokens > 0:
            q_tokens = normalised.split()
            q_len = len(q_tokens)
            max_span = min(q_len, matcher.max_phrase_tokens)
            for start in range(q_len):
                end_limit = min(q_len, start + max_span)
                for end in range(start + 1, end_limit + 1):
                    phrase = " ".join(q_tokens[start:end])
                    entries = matcher.phrase_to_entries.get(phrase)
                    if not entries:
                        continue
                    for field_key, value_text in entries:
                        field_cfg = active_discrete_fields.get(field_key)
                        if field_cfg is None:
                            continue
                        values_by_field.setdefault(field_key, set()).add(value_text)
                        recognised_phrases.add(phrase)
                        if _protects_exact_values_from_synonyms(field_cfg):
                            protected_value_phrases.add(phrase)

    for field in config.fields:
        if not field.searchable and not field.filterable:
            continue
        aliases = aliases_by_field.get(field.key, set())
        values = values_by_field.get(field.key, set())
        if aliases:
            matched_aliases[field.key] = sorted(aliases)
        if values:
            matched_values[field.key] = sorted(values)
        combined = aliases | values
        if combined:
            matched_fields[field.key] = sorted(combined)

    lexical_query = _without_phrases(normalised, alias_phrases)
    recognised_tokens = set(" ".join(recognised_phrases).split())
    unmatched_tokens = sorted(
        {
            token
            for token in normalised.split()
            if token not in _STOP_WORDS and token not in recognised_tokens
        }
    )

    constraints: list[dict[str, Any]] = []
    for field in config.fields:
        if not supports_discrete_field_values(field):
            continue
        values = matched_values.get(field.key, [])
        if not values:
            continue
        hard_filter = bool(
            field.filterable
            and field.query_filter_mode == "required"
            and field.data_type in {"text", "keyword", "boolean"}
        )
        constraints.append(
            {
                "field": field.key,
                "role": field.role,
                "values": values,
                "match": "exact_index_value",
                "query_match": field.query_match,
                "applied_as": "hard_filter" if hard_filter else "ranking_hint_only",
            }
        )

    expanded_lexical_query, synonym_expansions = _expand_synonym_groups(
        lexical_query,
        config.synonyms,
        protected_value_phrases,
    )
    has_recognised = bool(matched_aliases or matched_values)
    hard_filter_count = sum(
        1 for constraint in constraints if constraint["applied_as"] == "hard_filter"
    )

    if hard_filter_count:
        explanation = (
            f"Recognised configured field values and applied {hard_filter_count} required "
            "query constraint(s) as filters. Other terms remain in lexical/semantic search."
        )
    elif has_recognised:
        explanation = (
            "Recognised configured field aliases and values. They guide ranking only; "
            "no automatic hard filters are configured for these fields."
        )
    else:
        explanation = (
            "No configured field aliases or exact indexed values were recognised; "
            "the complete query is used for general search."
        )

    return {
        "normalised_query": normalised,
        "query_type": "field_guided" if has_recognised else "free_text",
        "field_hints": matched_aliases,
        "matched_aliases": matched_aliases,
        "matched_values": matched_values,
        "matched_fields": matched_fields,
        "constraints": constraints,
        "lexical_query": lexical_query,
        "expanded_lexical_query": expanded_lexical_query,
        "synonym_expansions": synonym_expansions,
        "unmatched_tokens": unmatched_tokens,
        "explanation": explanation,
    }

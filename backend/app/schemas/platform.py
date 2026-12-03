"""Validated General Search Platform configuration, document, filter, and search schemas.

Owned directly by Search_Admin. Preserves strict validation (extra="forbid")
for categories, SQL/Push sources, field roles, synonyms, typed query filters,
document ingestion, rollbacks, and search execution.
"""
from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
CATEGORY_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,62}$")
PROFILE_ID_RE = re.compile(r"^[A-Z0-9_]{1,80}$")

# Compatibility aliases used across extracted engine helpers
_IDENTIFIER_RE = IDENTIFIER_RE
_CATEGORY_RE = CATEGORY_ID_RE


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchFieldConfig(StrictModel):
    """Maps one source column into searchable and/or filterable category data."""

    key: str = Field(min_length=1, max_length=64)
    source_column: str = Field(min_length=1, max_length=128)
    label: str = Field(min_length=1, max_length=100)
    role: Literal["title", "skill", "location", "category", "description", "general"] = "general"
    weight: float = Field(default=1.0, ge=0.0, le=100.0)
    searchable: bool = True
    semantic: bool = True
    aliases: list[str] = Field(default_factory=list, max_length=20)
    filterable: bool = False
    public_visible: bool = True
    data_type: Literal["text", "keyword", "integer", "number", "boolean", "date"] = "text"
    query_filter_mode: Literal["none", "preferred", "required"] = "none"
    query_match: Literal["any", "all"] = "all"

    @model_validator(mode="after")
    def validate_filter_settings(self) -> "SearchFieldConfig":
        if self.query_filter_mode != "none" and not self.filterable:
            raise ValueError("query_filter_mode requires filterable=true")
        if self.query_filter_mode == "required" and self.data_type in {"integer", "number", "date"}:
            raise ValueError(
                "Automatic required query filters are only supported for text, keyword, and boolean fields; "
                "use explicit numeric or date filters for ranges"
            )
        return self

    @field_validator("key")
    @classmethod
    def validate_key(cls, value: str) -> str:
        value = value.strip().lower()
        if not IDENTIFIER_RE.fullmatch(value):
            raise ValueError("Field key must contain only letters, numbers and underscores")
        return value

    @field_validator("source_column")
    @classmethod
    def validate_source_column(cls, value: str) -> str:
        value = value.strip()
        if not IDENTIFIER_RE.fullmatch(value):
            raise ValueError("Source column must be a simple SQL identifier")
        return value

    @field_validator("aliases")
    @classmethod
    def clean_aliases(cls, values: list[str]) -> list[str]:
        return [item.strip().lower() for item in values if item.strip()]


class SQLSourceFilter(StrictModel):
    column: str = Field(min_length=1, max_length=128)
    operator: Literal["eq", "ne", "in", "is_null", "not_null"]
    value: str | int | float | bool | None = None
    values: list[str | int | float | bool] = Field(default_factory=list, max_length=50)

    @field_validator("column")
    @classmethod
    def validate_column(cls, value: str) -> str:
        value = value.strip()
        if not IDENTIFIER_RE.fullmatch(value):
            raise ValueError("Filter column must be a simple SQL identifier")
        return value

    @model_validator(mode="after")
    def validate_filter_value(self) -> "SQLSourceFilter":
        if self.operator in {"eq", "ne"} and self.value is None:
            raise ValueError("eq/ne filters require a value")
        if self.operator == "in" and not self.values:
            raise ValueError("in filters require at least one value")
        if self.operator in {"is_null", "not_null"} and (self.value is not None or self.values):
            raise ValueError("null filters do not accept values")
        return self


class SQLServerSourceConfig(StrictModel):
    type: Literal["sqlserver"] = "sqlserver"
    # Credentials remain exclusively on the server in SEARCH_SOURCE_* env vars.
    connection_env: str = Field(pattern=r"^SEARCH_SOURCE_[A-Z0-9_]{1,80}$")
    schema: str = Field(default="dbo", min_length=1, max_length=128)
    table: str = Field(min_length=1, max_length=128)
    id_column: str = Field(min_length=1, max_length=128)
    filters: list[SQLSourceFilter] = Field(default_factory=list, max_length=20)
    max_records: int = Field(default=50000, ge=1, le=100000)

    @field_validator("schema", "table", "id_column")
    @classmethod
    def validate_identifiers(cls, value: str) -> str:
        value = value.strip()
        if not IDENTIFIER_RE.fullmatch(value):
            raise ValueError("Schema, table and id column must be simple SQL identifiers")
        return value


class SourceValidationRequest(StrictModel):
    """Preflight a SQL source and verify its chosen document ID column."""

    schema: str = Field(min_length=1, max_length=128)
    table: str = Field(min_length=1, max_length=128)
    id_column: str = Field(min_length=1, max_length=128)
    filters: list[SQLSourceFilter] = Field(default_factory=list, max_length=20)
    max_records: int = Field(default=50000, ge=1, le=100000)

    @field_validator("schema", "table", "id_column")
    @classmethod
    def validate_identifiers(cls, value: str) -> str:
        value = value.strip()
        if not IDENTIFIER_RE.fullmatch(value):
            raise ValueError("Schema, table and ID column must be simple SQL identifiers")
        return value


class PushSourceConfig(StrictModel):
    """Source for applications that push normalized records to the ingestion API."""

    type: Literal["push"] = "push"


SourceConfig = Annotated[
    SQLServerSourceConfig | PushSourceConfig,
    Field(discriminator="type"),
]


class CategoryRules(StrictModel):
    lexical_enabled: bool = True
    semantic_enabled: bool = True
    semantic_min_score: float = Field(default=20.0, ge=0.0, le=100.0)
    semantic_high_confidence_score: float = Field(default=75.0, ge=0.0, le=100.0)
    semantic_candidate_limit: int = Field(default=50, ge=1, le=200)
    lexical_weight: float = Field(default=0.65, ge=0.0, le=1.0)
    semantic_weight: float = Field(default=0.35, ge=0.0, le=1.0)
    min_score_cutoff: float = Field(default=0.0, ge=0.0, le=100.0)
    relative_score_floor: float = Field(default=0.0, ge=0.0, le=1.0)
    min_query_term_coverage: float = Field(default=0.0, ge=0.0, le=1.0)
    require_core_field_match: bool = False
    semantic_trigger_mode: Literal["always", "fallback"] = "always"
    lexical_result_threshold: int = Field(default=20, ge=1, le=500)

    @model_validator(mode="after")
    def at_least_one_search_method(self) -> "CategoryRules":
        if not self.lexical_enabled and not self.semantic_enabled:
            raise ValueError("At least one of lexical_enabled or semantic_enabled must be true")
        if self.lexical_enabled and self.lexical_weight <= 0:
            raise ValueError("Enabled lexical search requires a lexical_weight greater than zero")
        if self.semantic_enabled and self.semantic_weight <= 0:
            raise ValueError("Enabled semantic search requires a semantic_weight greater than zero")
        return self


class SearchSynonymGroup(StrictModel):
    """Category-local alternatives representing the same search concept."""

    terms: list[str] = Field(min_length=2, max_length=12)

    @field_validator("terms")
    @classmethod
    def clean_terms(cls, values: list[str]) -> list[str]:
        cleaned = [item.strip().lower() for item in values if item and item.strip()]
        if len(cleaned) < 2:
            raise ValueError("A synonym group requires at least two non-empty terms")
        normalised = [
            " ".join(re.findall(r"[a-z0-9]+(?:[+#]+)?", item))
            for item in cleaned
        ]
        if any(len(item.replace(" ", "")) < 2 for item in normalised):
            raise ValueError("Synonyms must contain at least two letters or numbers")
        if len(set(normalised)) != len(normalised):
            raise ValueError("Synonym terms must be unique after normalization")
        return cleaned


class SearchTermBoostRule(StrictModel):
    """Deterministic per-term score boost or demotion rule scoped to one engine."""

    term: str = Field(min_length=1, max_length=100)
    boost: float = Field(ge=-20.0, le=20.0, allow_inf_nan=False)
    field_key: str | None = Field(default=None, max_length=64)

    @field_validator("term")
    @classmethod
    def validate_term(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError(
                "Term boost rule term must contain at least one non-whitespace character"
            )
        if not re.findall(r"[a-z0-9]+(?:[+#]+)?", cleaned.lower()):
            raise ValueError(
                "Term boost rule term must contain at least one letter or number"
            )
        return cleaned

    @field_validator("field_key")
    @classmethod
    def validate_field_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().lower()
        if not cleaned:
            return None
        if not IDENTIFIER_RE.fullmatch(cleaned):
            raise ValueError("Term boost field_key must be a valid field key")
        return cleaned


class CategoryConfig(StrictModel):
    category_id: str = Field(min_length=2, max_length=64)
    display_name: str = Field(min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    source: SourceConfig
    fields: list[SearchFieldConfig] = Field(min_length=1, max_length=30)
    synonyms: list[SearchSynonymGroup] = Field(default_factory=list, max_length=100)
    rules: CategoryRules = Field(default_factory=CategoryRules)
    instructions: str | None = Field(default=None, max_length=2000)
    term_boosts: list[SearchTermBoostRule] = Field(default_factory=list, max_length=50)
    active: bool = True
    # Categories are private by default unless an operator explicitly enables public search.
    public_search_enabled: bool = False

    @field_validator("category_id")
    @classmethod
    def validate_category_id(cls, value: str) -> str:
        value = value.strip().lower()
        if not CATEGORY_ID_RE.fullmatch(value):
            raise ValueError(
                "Category ID must start with a letter and contain only letters, numbers, '-' or '_'"
            )
        return value

    @field_validator("instructions")
    @classmethod
    def clean_instructions(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def validate_unique_field_keys(self) -> "CategoryConfig":
        keys = [item.key for item in self.fields]
        if len(keys) != len(set(keys)):
            raise ValueError("Field keys must be unique within a category")
        columns = [item.source_column.lower() for item in self.fields]
        if len(columns) != len(set(columns)):
            raise ValueError("Source columns must be unique within a category")
        if not any(item.searchable for item in self.fields):
            raise ValueError("At least one field must be searchable")
        if not any(item.role == "title" for item in self.fields):
            raise ValueError("At least one field must have the title role")

        synonym_owners: dict[str, int] = {}
        for group_index, group in enumerate(self.synonyms):
            for term in group.terms:
                normalised_term = " ".join(
                    re.findall(r"[a-z0-9]+(?:[+#]+)?", term.lower())
                )
                previous_group = synonym_owners.get(normalised_term)
                if previous_group is not None and previous_group != group_index:
                    raise ValueError(
                        "A synonym term can belong to only one group per category"
                    )
                synonym_owners[normalised_term] = group_index

        field_key_set = set(keys)
        seen_boost_keys: set[tuple[str, str | None]] = set()
        for boost_rule in self.term_boosts:
            if boost_rule.field_key is not None and boost_rule.field_key not in field_key_set:
                raise ValueError(
                    f"Term boost rule references unknown field_key '{boost_rule.field_key}'"
                )
            normalised_term = " ".join(
                re.findall(r"[a-z0-9]+(?:[+#]+)?", boost_rule.term.lower())
            )
            dedup_key = (normalised_term, boost_rule.field_key)
            if dedup_key in seen_boost_keys:
                raise ValueError(
                    f"Duplicate term boost rule for term '{boost_rule.term}'"
                    + (f" on field '{boost_rule.field_key}'" if boost_rule.field_key else "")
                )
            seen_boost_keys.add(dedup_key)
        return self


class CategoryUpdateRequest(StrictModel):
    expected_version: int = Field(ge=1)
    config: CategoryConfig
    change_reason: str | None = Field(default=None, max_length=1000)


class CategoryRollbackRequest(StrictModel):
    target_version: int = Field(ge=1)
    expected_version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=900)

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError(
                "Rollback reason must contain at least one non-whitespace character"
            )
        return cleaned


class SourceJoinSelection(StrictModel):
    constraint_name: str = Field(min_length=1, max_length=128)
    from_schema: str = Field(min_length=1, max_length=128)
    from_table: str = Field(min_length=1, max_length=128)
    to_schema: str = Field(min_length=1, max_length=128)
    to_table: str = Field(min_length=1, max_length=128)


class JoinViewPreviewRequest(StrictModel):
    base_schema: str = Field(min_length=1, max_length=128)
    base_table: str = Field(min_length=1, max_length=128)
    base_id_column: str = Field(min_length=1, max_length=128)
    view_schema: str = Field(min_length=1, max_length=128)
    view_name: str = Field(min_length=1, max_length=128)
    selected_relationships: list[SourceJoinSelection] = Field(min_length=1, max_length=10)


class SearchDocument(StrictModel):
    document_id: str = Field(min_length=1, max_length=200)
    title: str = Field(default="", max_length=1000)
    fields: dict[str, str | int | float | bool | None]
    metadata: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class IngestRequest(StrictModel):
    documents: list[SearchDocument] = Field(min_length=1, max_length=5000)
    replace_all: bool = False


class SearchQueryFilter(StrictModel):
    """A typed, category-field-scoped result filter (not a SQL source-sync filter)."""

    field: str = Field(min_length=1, max_length=64)
    operator: Literal["eq", "ne", "in", "contains", "gte", "lte", "between", "is_null", "not_null"]
    value: str | int | float | bool | None = None
    values: list[str | int | float | bool] = Field(default_factory=list, max_length=20)

    @field_validator("field")
    @classmethod
    def validate_field_key(cls, value: str) -> str:
        value = value.strip().lower()
        if not IDENTIFIER_RE.fullmatch(value):
            raise ValueError("Filter field must be a configured field key")
        return value

    @model_validator(mode="after")
    def validate_filter_values(self) -> "SearchQueryFilter":
        if self.operator in {"eq", "ne", "contains", "gte", "lte"} and self.value is None:
            raise ValueError(f"{self.operator} filter requires a value")
        if self.operator == "in" and not self.values:
            raise ValueError("in filter requires at least one value")
        if self.operator == "between" and len(self.values) != 2:
            raise ValueError("between filter requires exactly two values")
        if self.operator in {"in", "between"} and self.value is not None:
            raise ValueError(f"{self.operator} filter does not accept a scalar value")
        if self.operator in {"is_null", "not_null"} and (self.value is not None or self.values):
            raise ValueError("null filters do not accept values")
        if self.operator not in {"in", "between"} and self.values:
            raise ValueError(f"{self.operator} filter does not accept a values list")
        return self


class PlatformSearchRequest(StrictModel):
    query: str = Field(min_length=1, max_length=500)
    category: str = Field(min_length=2, max_length=64)
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=10, ge=1, le=100)
    filters: list[SearchQueryFilter] = Field(default_factory=list, max_length=20)

    @field_validator("query")
    @classmethod
    def validate_query(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Search query must contain at least one non-whitespace character")
        return value


class PlatformDraftPreviewRequest(StrictModel):
    """Dry-run search payload against an unsaved draft configuration."""

    query: str = Field(min_length=1, max_length=500)
    draft_config: CategoryConfig
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=10, ge=1, le=100)
    filters: list[SearchQueryFilter] = Field(default_factory=list, max_length=20)

    @field_validator("query")
    @classmethod
    def validate_query(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Search query must contain at least one non-whitespace character")
        return value


class TestFeedbackUpsertRequest(StrictModel):
    """Admin/tester relevance judgment and optional note for one engine test result."""

    query: str = Field(min_length=1, max_length=500)
    document_id: str = Field(min_length=1, max_length=200)
    is_relevant: bool
    note: str | None = Field(default=None, max_length=1000)
    result_rank: int | None = Field(default=None, ge=1, le=1000)
    result_score: float | None = Field(default=None, allow_inf_nan=False)
    config_version: int = Field(ge=1)
    index_version: int = Field(ge=1)

    @field_validator("query")
    @classmethod
    def validate_query(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Search query must contain at least one non-whitespace character")
        return cleaned

    @field_validator("document_id")
    @classmethod
    def validate_document_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("document_id must contain at least one non-whitespace character")
        return cleaned

    @field_validator("note")
    @classmethod
    def clean_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class TestFeedbackItem(StrictModel):
    """Persisted admin/tester relevance rating and note for one engine test result."""

    test_feedback_id: int
    category_id: str
    query: str
    normalized_query: str
    document_id: str
    is_relevant: bool
    note: str | None = None
    result_rank: int | None = None
    result_score: float | None = None
    config_version: int
    index_version: int
    created_by: str
    updated_at_utc: str


class TestFeedbackListResponse(StrictModel):
    """Summary counts and recent tester relevance ratings for one search category."""

    total_count: int = Field(ge=0)
    relevant_count: int = Field(ge=0)
    not_relevant_count: int = Field(ge=0)
    items: list[TestFeedbackItem]

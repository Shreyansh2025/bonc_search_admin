"""General Search Platform persistence for search categories, history, rollback, documents & feedback.

Operates strictly against the ``searchai.*`` schema owned by Search_Admin via
``app.db.platform_db.get_platform_engine()``. Uses exact T-SQL (``COUNT_BIG``,
``SELECT TOP``, ``MERGE``) on SQL Server (``mssql``) and native equivalent SQL
on SQLite (``sqlite``) for isolated automated tests.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text

from app.db.platform_db import get_platform_engine, is_sqlite_engine
from app.schemas.platform import CategoryConfig, SearchDocument


class CategoryNotFoundError(LookupError):
    pass


class CategoryHistoryNotFoundError(LookupError):
    pass


class CategoryAlreadyExistsError(ValueError):
    pass


class CategoryStoreError(RuntimeError):
    pass


class CategoryVersionConflictError(CategoryStoreError):
    pass


def _utc_now_naive() -> datetime:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return now.replace(microsecond=(now.microsecond // 1000) * 1000)


def _format_utc_iso(value: Any) -> str:
    if isinstance(value, datetime):
        dt = value
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt.isoformat(timespec="milliseconds") + "Z"
    text_val = str(value)
    try:
        parsed = datetime.fromisoformat(text_val.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed.isoformat(timespec="milliseconds") + "Z"
    except ValueError:
        return text_val


def _normalize_test_feedback_query(raw_query: str) -> tuple[str, str]:
    cleaned = (raw_query or "").strip()
    if not cleaned:
        raise ValueError("Search query must contain at least one non-whitespace character")
    bounded = cleaned[:500]
    normalized = " ".join(bounded.split()).lower()[:500]
    return bounded, normalized


def index_structure_signature(config: CategoryConfig) -> str:
    """Canonical fingerprint of index-affecting config structure (source & indexed schema).

    Excludes query-time settings (synonyms, rules, instructions, term_boosts,
    field weight/aliases/query_filter_mode/query_match/label, display_name,
    description, active, public_search_enabled) so tuning them does not require
    re-embedding documents or bumping IndexVersion.
    """
    payload = {
        "source": config.source.model_dump(mode="json"),
        "fields": [
            {
                "key": f.key,
                "source_column": f.source_column,
                "role": f.role,
                "searchable": bool(f.searchable),
                "semantic": bool(f.semantic),
                "filterable": bool(f.filterable),
                "data_type": f.data_type,
            }
            for f in sorted(config.fields, key=lambda item: item.key)
        ],
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def config_requires_index_rebuild(
    previous: CategoryConfig, updated: CategoryConfig
) -> bool:
    """Return True only when index-affecting structure (source or indexed fields) changed."""
    return index_structure_signature(previous) != index_structure_signature(updated)


_GET_CATEGORY = text(
    """
    SELECT c.CategoryId, c.ConfigJson, c.Status, c.ConfigVersion, c.IndexVersion,
           c.UpdatedAtUtc, c.UpdatedBy
    FROM searchai.SearchCategories c
    WHERE c.CategoryId = :category_id
    """
)

_GET_CATEGORY_WITH_COUNT_MSSQL = text(
    """
    SELECT c.CategoryId, c.ConfigJson, c.Status, c.ConfigVersion, c.IndexVersion,
           c.UpdatedAtUtc, c.UpdatedBy,
           (SELECT COUNT_BIG(*) FROM searchai.SearchDocuments d WHERE d.CategoryId = c.CategoryId) AS DocumentCount
    FROM searchai.SearchCategories c
    WHERE c.CategoryId = :category_id
    """
)

_GET_CATEGORY_WITH_COUNT_SQLITE = text(
    """
    SELECT c.CategoryId, c.ConfigJson, c.Status, c.ConfigVersion, c.IndexVersion,
           c.UpdatedAtUtc, c.UpdatedBy,
           (SELECT COUNT(*) FROM searchai.SearchDocuments d WHERE d.CategoryId = c.CategoryId) AS DocumentCount
    FROM searchai.SearchCategories c
    WHERE c.CategoryId = :category_id
    """
)

_LIST_CATEGORIES = text(
    """
    SELECT c.CategoryId, c.ConfigJson, c.Status, c.ConfigVersion, c.IndexVersion,
           c.UpdatedAtUtc, c.UpdatedBy
    FROM searchai.SearchCategories c
    ORDER BY c.DisplayName
    """
)

_LIST_CATEGORIES_WITH_COUNTS_MSSQL = text(
    """
    SELECT c.CategoryId, c.ConfigJson, c.Status, c.ConfigVersion, c.IndexVersion,
           c.UpdatedAtUtc, c.UpdatedBy,
           COALESCE(doc_counts.DocumentCount, 0) AS DocumentCount
    FROM searchai.SearchCategories c
    LEFT JOIN (
        SELECT CategoryId, COUNT_BIG(*) AS DocumentCount
        FROM searchai.SearchDocuments
        GROUP BY CategoryId
    ) doc_counts ON doc_counts.CategoryId = c.CategoryId
    ORDER BY c.DisplayName
    """
)

_LIST_CATEGORIES_WITH_COUNTS_SQLITE = text(
    """
    SELECT c.CategoryId, c.ConfigJson, c.Status, c.ConfigVersion, c.IndexVersion,
           c.UpdatedAtUtc, c.UpdatedBy,
           COALESCE(doc_counts.DocumentCount, 0) AS DocumentCount
    FROM searchai.SearchCategories c
    LEFT JOIN (
        SELECT CategoryId, COUNT(*) AS DocumentCount
        FROM searchai.SearchDocuments
        GROUP BY CategoryId
    ) doc_counts ON doc_counts.CategoryId = c.CategoryId
    ORDER BY c.DisplayName
    """
)

_INSERT_CATEGORY = text(
    """
    INSERT INTO searchai.SearchCategories
        (CategoryId, DisplayName, ConfigJson, Status, ConfigVersion, IndexVersion,
         CreatedAtUtc, UpdatedAtUtc, UpdatedBy)
    VALUES
        (:category_id, :display_name, :config_json, :status, 1, 0,
         :created_at_utc, :updated_at_utc, :updated_by)
    """
)

_INSERT_CATEGORY_HISTORY = text(
    """
    INSERT INTO searchai.SearchCategoryHistory
        (CategoryId, ConfigVersion, ConfigJson, Status, ChangedAtUtc,
         ChangedBy, ChangeReason, RolledBackFromVersion)
    VALUES
        (:category_id, :version, :config_json, :status, :changed_at_utc,
         :updated_by, :change_reason, :rolled_back_from_version)
    """
)

_LIST_CATEGORY_HISTORY = text(
    """
    SELECT HistoryId, ConfigVersion, ConfigJson, Status,
           ChangedAtUtc, ChangedBy, ChangeReason, RolledBackFromVersion
    FROM searchai.SearchCategoryHistory
    WHERE CategoryId = :category_id
    ORDER BY ConfigVersion DESC
    """
)

_GET_CATEGORY_HISTORY_VERSION = text(
    """
    SELECT HistoryId, ConfigVersion, ConfigJson, Status,
           ChangedAtUtc, ChangedBy, ChangeReason, RolledBackFromVersion
    FROM searchai.SearchCategoryHistory
    WHERE CategoryId = :category_id AND ConfigVersion = :target_version
    """
)

_UPDATE_CATEGORY_WITH_INDEX_BUMP = text(
    """
    UPDATE searchai.SearchCategories
    SET DisplayName = :display_name,
        ConfigJson = :config_json,
        Status = :status,
        ConfigVersion = ConfigVersion + 1,
        IndexVersion = IndexVersion + 1,
        UpdatedAtUtc = :updated_at_utc,
        UpdatedBy = :updated_by
    WHERE CategoryId = :category_id AND ConfigVersion = :expected_version
    """
)

_UPDATE_CATEGORY_CONFIG_ONLY = text(
    """
    UPDATE searchai.SearchCategories
    SET DisplayName = :display_name,
        ConfigJson = :config_json,
        Status = :status,
        ConfigVersion = ConfigVersion + 1,
        UpdatedAtUtc = :updated_at_utc,
        UpdatedBy = :updated_by
    WHERE CategoryId = :category_id AND ConfigVersion = :expected_version
    """
)

# Backwards-compatible alias
_UPDATE_CATEGORY = _UPDATE_CATEGORY_WITH_INDEX_BUMP

_COUNT_CATEGORY_DOCUMENTS = text(
    """
    SELECT COUNT(DocumentId)
    FROM searchai.SearchDocuments
    WHERE CategoryId = :category_id
    """
)

_LIST_FEEDBACK_MSSQL = text(
    """
    SELECT TOP (:limit)
        FeedbackId, QueryText, DocumentId, IsRelevant, Comment, CreatedAtUtc, CreatedBy,
        ResultRank, ResultScore, ConfigVersion, IndexVersion
    FROM searchai.SearchFeedback
    WHERE CategoryId = :category_id
    ORDER BY CreatedAtUtc DESC, FeedbackId DESC
    """
)

_LIST_FEEDBACK_SQLITE = text(
    """
    SELECT
        FeedbackId, QueryText, DocumentId, IsRelevant, Comment, CreatedAtUtc, CreatedBy,
        ResultRank, ResultScore, ConfigVersion, IndexVersion
    FROM searchai.SearchFeedback
    WHERE CategoryId = :category_id
    ORDER BY CreatedAtUtc DESC, FeedbackId DESC
    LIMIT :limit
    """
)

_FEEDBACK_COUNTS_MSSQL = text(
    """
    SELECT
        COUNT_BIG(*) AS TotalCount,
        SUM(CASE WHEN IsRelevant = 1 THEN 1 ELSE 0 END) AS RelevantCount,
        SUM(CASE WHEN IsRelevant = 0 THEN 1 ELSE 0 END) AS NotRelevantCount
    FROM searchai.SearchFeedback
    WHERE CategoryId = :category_id
    """
)

_FEEDBACK_COUNTS_SQLITE = text(
    """
    SELECT
        COUNT(*) AS TotalCount,
        SUM(CASE WHEN IsRelevant = 1 THEN 1 ELSE 0 END) AS RelevantCount,
        SUM(CASE WHEN IsRelevant = 0 THEN 1 ELSE 0 END) AS NotRelevantCount
    FROM searchai.SearchFeedback
    WHERE CategoryId = :category_id
    """
)

_UPSERT_TEST_FEEDBACK_MSSQL = text(
    """
    MERGE searchai.SearchTestFeedback WITH (HOLDLOCK) AS target
    USING (
        SELECT :category_id AS CategoryId,
               :query_text AS QueryText,
               :normalized_query AS NormalizedQuery,
               :document_id AS DocumentId,
               :is_relevant AS IsRelevant,
               :note AS Note,
               :result_rank AS ResultRank,
               :result_score AS ResultScore,
               :config_version AS ConfigVersion,
               :index_version AS IndexVersion,
               :created_by AS CreatedBy,
               :updated_at_utc AS UpdatedAtUtc
    ) AS source
    ON target.CategoryId = source.CategoryId
       AND target.NormalizedQuery = source.NormalizedQuery
       AND target.DocumentId = source.DocumentId
       AND target.ConfigVersion = source.ConfigVersion
       AND target.IndexVersion = source.IndexVersion
       AND target.CreatedBy = source.CreatedBy
    WHEN MATCHED THEN
        UPDATE SET QueryText = source.QueryText,
                   IsRelevant = source.IsRelevant,
                   Note = source.Note,
                   ResultRank = source.ResultRank,
                   ResultScore = source.ResultScore,
                   UpdatedAtUtc = source.UpdatedAtUtc
    WHEN NOT MATCHED THEN
        INSERT (CategoryId, QueryText, NormalizedQuery, DocumentId, IsRelevant, Note,
                ResultRank, ResultScore, ConfigVersion, IndexVersion, CreatedBy, UpdatedAtUtc)
        VALUES (source.CategoryId, source.QueryText, source.NormalizedQuery, source.DocumentId,
                source.IsRelevant, source.Note, source.ResultRank, source.ResultScore,
                source.ConfigVersion, source.IndexVersion, source.CreatedBy, source.UpdatedAtUtc);
    """
)

_UPSERT_TEST_FEEDBACK_SQLITE = text(
    """
    INSERT INTO searchai.SearchTestFeedback
        (CategoryId, QueryText, NormalizedQuery, DocumentId, IsRelevant, Note,
         ResultRank, ResultScore, ConfigVersion, IndexVersion, CreatedBy, UpdatedAtUtc)
    VALUES
        (:category_id, :query_text, :normalized_query, :document_id, :is_relevant, :note,
         :result_rank, :result_score, :config_version, :index_version, :created_by, :updated_at_utc)
    ON CONFLICT (CategoryId, NormalizedQuery, DocumentId, ConfigVersion, IndexVersion, CreatedBy)
    DO UPDATE SET
        QueryText = excluded.QueryText,
        IsRelevant = excluded.IsRelevant,
        Note = excluded.Note,
        ResultRank = excluded.ResultRank,
        ResultScore = excluded.ResultScore,
        UpdatedAtUtc = excluded.UpdatedAtUtc
    """
)

_GET_TEST_FEEDBACK_BY_KEY = text(
    """
    SELECT
        TestFeedbackId, CategoryId, QueryText, NormalizedQuery, DocumentId,
        IsRelevant, Note, ResultRank, ResultScore, ConfigVersion, IndexVersion,
        CreatedBy, UpdatedAtUtc
    FROM searchai.SearchTestFeedback
    WHERE CategoryId = :category_id
      AND NormalizedQuery = :normalized_query
      AND DocumentId = :document_id
      AND ConfigVersion = :config_version
      AND IndexVersion = :index_version
      AND CreatedBy = :created_by
    """
)

_LIST_TEST_FEEDBACK_MSSQL = text(
    """
    SELECT TOP (:limit)
        TestFeedbackId, CategoryId, QueryText, NormalizedQuery, DocumentId,
        IsRelevant, Note, ResultRank, ResultScore, ConfigVersion, IndexVersion,
        CreatedBy, UpdatedAtUtc
    FROM searchai.SearchTestFeedback
    WHERE CategoryId = :category_id
    ORDER BY UpdatedAtUtc DESC, TestFeedbackId DESC
    """
)

_LIST_TEST_FEEDBACK_SQLITE = text(
    """
    SELECT
        TestFeedbackId, CategoryId, QueryText, NormalizedQuery, DocumentId,
        IsRelevant, Note, ResultRank, ResultScore, ConfigVersion, IndexVersion,
        CreatedBy, UpdatedAtUtc
    FROM searchai.SearchTestFeedback
    WHERE CategoryId = :category_id
    ORDER BY UpdatedAtUtc DESC, TestFeedbackId DESC
    LIMIT :limit
    """
)

_TEST_FEEDBACK_COUNTS_MSSQL = text(
    """
    SELECT
        COUNT_BIG(*) AS TotalCount,
        SUM(CASE WHEN IsRelevant = 1 THEN 1 ELSE 0 END) AS RelevantCount,
        SUM(CASE WHEN IsRelevant = 0 THEN 1 ELSE 0 END) AS NotRelevantCount
    FROM searchai.SearchTestFeedback
    WHERE CategoryId = :category_id
    """
)

_TEST_FEEDBACK_COUNTS_SQLITE = text(
    """
    SELECT
        COUNT(*) AS TotalCount,
        SUM(CASE WHEN IsRelevant = 1 THEN 1 ELSE 0 END) AS RelevantCount,
        SUM(CASE WHEN IsRelevant = 0 THEN 1 ELSE 0 END) AS NotRelevantCount
    FROM searchai.SearchTestFeedback
    WHERE CategoryId = :category_id
    """
)

_DELETE_DOCUMENTS = text("DELETE FROM searchai.SearchDocuments WHERE CategoryId = :category_id")

_INSERT_DOCUMENT = text(
    """
    INSERT INTO searchai.SearchDocuments
        (CategoryId, DocumentId, Title, FieldsJson, MetadataJson)
    VALUES
        (:category_id, :document_id, :title, :fields_json, :metadata_json)
    """
)

_UPSERT_DOCUMENT_MSSQL = text(
    """
    MERGE searchai.SearchDocuments AS target
    USING (
        SELECT :category_id AS CategoryId,
               :document_id AS DocumentId,
               :title AS Title,
               :fields_json AS FieldsJson,
               :metadata_json AS MetadataJson
    ) AS source
    ON target.CategoryId = source.CategoryId
       AND target.DocumentId = source.DocumentId
    WHEN MATCHED THEN
        UPDATE SET Title = source.Title,
                   FieldsJson = source.FieldsJson,
                   MetadataJson = source.MetadataJson,
                   UpdatedAtUtc = SYSUTCDATETIME()
    WHEN NOT MATCHED THEN
        INSERT (CategoryId, DocumentId, Title, FieldsJson, MetadataJson)
        VALUES (source.CategoryId, source.DocumentId, source.Title,
                source.FieldsJson, source.MetadataJson);
    """
)

_UPSERT_DOCUMENT_SQLITE = text(
    """
    INSERT INTO searchai.SearchDocuments
        (CategoryId, DocumentId, Title, FieldsJson, MetadataJson, UpdatedAtUtc)
    VALUES
        (:category_id, :document_id, :title, :fields_json, :metadata_json, CURRENT_TIMESTAMP)
    ON CONFLICT (CategoryId, DocumentId) DO UPDATE SET
        Title = excluded.Title,
        FieldsJson = excluded.FieldsJson,
        MetadataJson = excluded.MetadataJson,
        UpdatedAtUtc = CURRENT_TIMESTAMP
    """
)

_LIST_DOCUMENTS = text(
    """
    SELECT DocumentId, Title, FieldsJson, MetadataJson
    FROM searchai.SearchDocuments
    WHERE CategoryId = :category_id
    ORDER BY DocumentId
    """
)

_BUMP_INDEX_VERSION = text(
    """
    UPDATE searchai.SearchCategories
    SET IndexVersion = IndexVersion + 1,
        UpdatedAtUtc = :updated_at_utc,
        UpdatedBy = :updated_by
    WHERE CategoryId = :category_id
    """
)


def _category_from_row(row: Any) -> dict[str, Any]:
    config = CategoryConfig.model_validate_json(row["ConfigJson"])
    record: dict[str, Any] = {
        "config": config,
        "status": row["Status"],
        "config_version": int(row["ConfigVersion"]),
        "index_version": int(row["IndexVersion"]),
        "updated_at_utc": row["UpdatedAtUtc"],
        "updated_by": row["UpdatedBy"],
    }
    if "DocumentCount" in row:
        record["document_count"] = int(row["DocumentCount"] or 0)
    return record


def get_category(category_id: str, *, include_document_count: bool = False) -> dict[str, Any]:
    engine = get_platform_engine()
    if include_document_count:
        statement = (
            _GET_CATEGORY_WITH_COUNT_SQLITE
            if is_sqlite_engine(engine)
            else _GET_CATEGORY_WITH_COUNT_MSSQL
        )
    else:
        statement = _GET_CATEGORY
    with engine.connect() as connection:
        row = connection.execute(statement, {"category_id": category_id}).mappings().first()
    if row is None:
        raise CategoryNotFoundError(category_id)
    return _category_from_row(row)


def list_categories(*, include_document_count: bool = True) -> list[dict[str, Any]]:
    engine = get_platform_engine()
    if include_document_count:
        statement = (
            _LIST_CATEGORIES_WITH_COUNTS_SQLITE
            if is_sqlite_engine(engine)
            else _LIST_CATEGORIES_WITH_COUNTS_MSSQL
        )
    else:
        statement = _LIST_CATEGORIES
    with engine.connect() as connection:
        rows = connection.execute(statement).mappings().all()
    return [_category_from_row(row) for row in rows]


def create_category(config: CategoryConfig, *, updated_by: str) -> dict[str, Any]:
    now_utc = _utc_now_naive()
    values = {
        "category_id": config.category_id,
        "display_name": config.display_name,
        "config_json": config.model_dump_json(),
        "status": "active" if config.active else "disabled",
        "created_at_utc": now_utc,
        "updated_at_utc": now_utc,
        "updated_by": updated_by,
    }
    try:
        with get_platform_engine().begin() as connection:
            connection.execute(_INSERT_CATEGORY, values)
            connection.execute(
                _INSERT_CATEGORY_HISTORY,
                {
                    "category_id": config.category_id,
                    "version": 1,
                    "config_json": values["config_json"],
                    "status": values["status"],
                    "changed_at_utc": now_utc,
                    "updated_by": updated_by,
                    "change_reason": "Category created",
                    "rolled_back_from_version": None,
                },
            )
    except Exception as exc:
        err_text = str(exc).lower()
        if "duplicate" in err_text or "unique" in err_text or "2627" in err_text:
            raise CategoryAlreadyExistsError(config.category_id) from exc
        raise CategoryStoreError("Unable to create search category") from exc
    record = get_category(config.category_id)
    record["document_count"] = 0
    return record


def update_category(
    config: CategoryConfig,
    *,
    expected_version: int,
    updated_by: str,
    change_reason: str | None = None,
) -> dict[str, Any]:
    now_utc = _utc_now_naive()
    config_json = config.model_dump_json()
    status = "active" if config.active else "disabled"
    values = {
        "category_id": config.category_id,
        "display_name": config.display_name,
        "config_json": config_json,
        "status": status,
        "expected_version": expected_version,
        "updated_at_utc": now_utc,
        "updated_by": updated_by,
    }
    with get_platform_engine().begin() as connection:
        current_row = connection.execute(
            text(
                "SELECT ConfigVersion, ConfigJson FROM searchai.SearchCategories "
                "WHERE CategoryId = :category_id"
            ),
            {"category_id": config.category_id},
        ).mappings().first()
        if current_row is None:
            raise CategoryNotFoundError(config.category_id)
        current_version = int(current_row["ConfigVersion"])
        if current_version != expected_version:
            raise CategoryVersionConflictError(
                f"Configuration version conflict; current version is {current_version}"
            )
        previous_config = CategoryConfig.model_validate_json(current_row["ConfigJson"])
        needs_index_rebuild = config_requires_index_rebuild(previous_config, config)
        update_stmt = (
            _UPDATE_CATEGORY_WITH_INDEX_BUMP
            if needs_index_rebuild
            else _UPDATE_CATEGORY_CONFIG_ONLY
        )
        result = connection.execute(update_stmt, values)
        if result.rowcount != 1:
            current = connection.execute(
                text(
                    "SELECT ConfigVersion FROM searchai.SearchCategories "
                    "WHERE CategoryId = :category_id"
                ),
                {"category_id": config.category_id},
            ).scalar_one_or_none()
            if current is None:
                raise CategoryNotFoundError(config.category_id)
            raise CategoryVersionConflictError(
                f"Configuration version conflict; current version is {current}"
            )
        connection.execute(
            _INSERT_CATEGORY_HISTORY,
            {
                "category_id": config.category_id,
                "version": expected_version + 1,
                "config_json": config_json,
                "status": status,
                "changed_at_utc": now_utc,
                "updated_by": updated_by,
                "change_reason": change_reason,
                "rolled_back_from_version": None,
            },
        )
        doc_count = int(
            connection.execute(
                _COUNT_CATEGORY_DOCUMENTS, {"category_id": config.category_id}
            ).scalar_one()
            or 0
        )
    record = get_category(config.category_id)
    record["document_count"] = doc_count
    record["index_rebuild_required"] = needs_index_rebuild
    return record


def rollback_category(
    category_id: str,
    *,
    target_version: int,
    expected_version: int,
    updated_by: str,
    reason: str,
) -> dict[str, Any]:
    """Atomically restore a historical category configuration as a new version.

    - Preserves all current and previous rows in searchai.SearchCategoryHistory.
    - Always increments ConfigVersion; increments IndexVersion only when index-affecting
      structure (source or indexed field schema) differs from the current version.
    - Enforces optimistic concurrency via expected_version.
    - Never invents a default configuration; target_version must exist in history.
    """
    if target_version < 1:
        raise ValueError("target_version must be at least 1")
    if expected_version < 1:
        raise ValueError("expected_version must be at least 1")
    cleaned_reason = (reason or "").strip()
    if not cleaned_reason:
        raise ValueError("Rollback reason is required")

    now_utc = _utc_now_naive()
    audit_reason = f"Rollback to v{target_version}: {cleaned_reason}"[:1000]

    with get_platform_engine().begin() as connection:
        current_row = connection.execute(
            text(
                "SELECT ConfigVersion, ConfigJson FROM searchai.SearchCategories "
                "WHERE CategoryId = :category_id"
            ),
            {"category_id": category_id},
        ).mappings().first()
        if current_row is None:
            raise CategoryNotFoundError(category_id)

        current_version = int(current_row["ConfigVersion"])
        if current_version != expected_version:
            raise CategoryVersionConflictError(
                f"Configuration version conflict; current version is {current_version}"
            )

        history_row = connection.execute(
            _GET_CATEGORY_HISTORY_VERSION,
            {"category_id": category_id, "target_version": target_version},
        ).mappings().first()
        if history_row is None:
            raise CategoryHistoryNotFoundError(
                f"Historical configuration version {target_version} was not found for category '{category_id}'"
            )

        if target_version == current_version:
            raise CategoryVersionConflictError(
                f"Target version {target_version} is already the active configuration version"
            )

        try:
            restored_config = CategoryConfig.model_validate_json(history_row["ConfigJson"])
        except Exception as exc:
            raise CategoryStoreError(
                f"Historical configuration version {target_version} failed validation"
            ) from exc

        if restored_config.category_id != category_id:
            raise CategoryStoreError(
                "Historical configuration category_id does not match target category"
            )

        current_config = CategoryConfig.model_validate_json(current_row["ConfigJson"])
        needs_index_rebuild = config_requires_index_rebuild(current_config, restored_config)
        update_stmt = (
            _UPDATE_CATEGORY_WITH_INDEX_BUMP
            if needs_index_rebuild
            else _UPDATE_CATEGORY_CONFIG_ONLY
        )

        restored_json = restored_config.model_dump_json()
        restored_status = "active" if restored_config.active else "disabled"
        new_version = expected_version + 1

        update_result = connection.execute(
            update_stmt,
            {
                "category_id": category_id,
                "display_name": restored_config.display_name,
                "config_json": restored_json,
                "status": restored_status,
                "expected_version": expected_version,
                "updated_at_utc": now_utc,
                "updated_by": updated_by,
            },
        )
        if update_result.rowcount != 1:
            latest = connection.execute(
                text(
                    "SELECT ConfigVersion FROM searchai.SearchCategories "
                    "WHERE CategoryId = :category_id"
                ),
                {"category_id": category_id},
            ).scalar_one_or_none()
            if latest is None:
                raise CategoryNotFoundError(category_id)
            raise CategoryVersionConflictError(
                f"Configuration version conflict; current version is {latest}"
            )

        connection.execute(
            _INSERT_CATEGORY_HISTORY,
            {
                "category_id": category_id,
                "version": new_version,
                "config_json": restored_json,
                "status": restored_status,
                "changed_at_utc": now_utc,
                "updated_by": updated_by,
                "change_reason": audit_reason,
                "rolled_back_from_version": target_version,
            },
        )

        doc_count = int(
            connection.execute(
                _COUNT_CATEGORY_DOCUMENTS, {"category_id": category_id}
            ).scalar_one()
            or 0
        )

    record = get_category(category_id)
    record["document_count"] = doc_count
    record["rolled_back_from_version"] = target_version
    record["previous_config_version"] = expected_version
    record["rollback_reason"] = cleaned_reason
    record["index_rebuild_required"] = needs_index_rebuild
    return record


def get_category_history(category_id: str) -> list[dict[str, Any]]:
    get_category(category_id)
    with get_platform_engine().connect() as connection:
        rows = connection.execute(
            _LIST_CATEGORY_HISTORY, {"category_id": category_id}
        ).mappings().all()
    return [
        {
            "history_id": int(row["HistoryId"]),
            "config_version": int(row["ConfigVersion"]),
            "config": CategoryConfig.model_validate_json(row["ConfigJson"]),
            "status": row["Status"],
            "changed_at_utc": row["ChangedAtUtc"],
            "changed_by": row["ChangedBy"],
            "change_reason": row["ChangeReason"],
            "rolled_back_from_version": (
                int(row["RolledBackFromVersion"])
                if row.get("RolledBackFromVersion") is not None
                else None
            ),
        }
        for row in rows
    ]


def get_feedback(category_id: str, *, limit: int = 100) -> dict[str, Any]:
    """Read-only retrieval of historical feedback judgments for one category."""
    get_category(category_id)
    if not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")
    engine = get_platform_engine()
    list_stmt = _LIST_FEEDBACK_SQLITE if is_sqlite_engine(engine) else _LIST_FEEDBACK_MSSQL
    counts_stmt = _FEEDBACK_COUNTS_SQLITE if is_sqlite_engine(engine) else _FEEDBACK_COUNTS_MSSQL

    with engine.connect() as connection:
        rows = connection.execute(list_stmt, {"category_id": category_id, "limit": limit}).mappings().all()
        counts = connection.execute(counts_stmt, {"category_id": category_id}).mappings().one()
    return {
        "total_count": int(counts["TotalCount"] or 0),
        "relevant_count": int(counts["RelevantCount"] or 0),
        "not_relevant_count": int(counts["NotRelevantCount"] or 0),
        "items": [
            {
                "feedback_id": int(row["FeedbackId"]),
                "query": row["QueryText"],
                "document_id": row["DocumentId"],
                "is_relevant": bool(row["IsRelevant"]),
                "comment": row["Comment"],
                "created_at_utc": row["CreatedAtUtc"],
                "created_by": row["CreatedBy"],
                "result_rank": int(row["ResultRank"]) if row["ResultRank"] is not None else None,
                "result_score": float(row["ResultScore"]) if row["ResultScore"] is not None else None,
                "config_version": int(row["ConfigVersion"]) if row["ConfigVersion"] is not None else None,
                "index_version": int(row["IndexVersion"]) if row["IndexVersion"] is not None else None,
            }
            for row in rows
        ],
    }


def _test_feedback_from_row(row: Any) -> dict[str, Any]:
    return {
        "test_feedback_id": int(row["TestFeedbackId"]),
        "category_id": str(row["CategoryId"]),
        "query": str(row["QueryText"]),
        "normalized_query": str(row["NormalizedQuery"]),
        "document_id": str(row["DocumentId"]),
        "is_relevant": bool(row["IsRelevant"]),
        "note": row["Note"],
        "result_rank": int(row["ResultRank"]) if row["ResultRank"] is not None else None,
        "result_score": float(row["ResultScore"]) if row["ResultScore"] is not None else None,
        "config_version": int(row["ConfigVersion"]),
        "index_version": int(row["IndexVersion"]),
        "created_by": str(row["CreatedBy"]),
        "updated_at_utc": _format_utc_iso(row["UpdatedAtUtc"]),
    }


def upsert_test_feedback(
    category_id: str,
    *,
    query: str,
    document_id: str,
    is_relevant: bool,
    config_version: int,
    index_version: int,
    created_by: str,
    note: str | None = None,
    result_rank: int | None = None,
    result_score: float | None = None,
) -> dict[str, Any]:
    """Create or update an admin/tester relevance rating and note for one result.

    Isolated strictly to ``searchai.SearchTestFeedback``: never mutates
    ``SearchCategories.ConfigVersion``, ``SearchCategories.IndexVersion``, or
    ``searchai.SearchFeedback``.
    """
    cleaned_query, normalized_query = _normalize_test_feedback_query(query)
    cleaned_doc_id = (document_id or "").strip()
    if not cleaned_doc_id:
        raise ValueError("document_id must contain at least one non-whitespace character")
    cleaned_doc_id = cleaned_doc_id[:200]

    cleaned_created_by = (created_by or "").strip()
    if not cleaned_created_by:
        raise ValueError("created_by must contain at least one non-whitespace character")
    cleaned_created_by = cleaned_created_by[:255]

    cleaned_note: str | None = None
    if note is not None:
        stripped_note = str(note).strip()
        if stripped_note:
            cleaned_note = stripped_note[:1000]

    if result_rank is not None and not 1 <= int(result_rank) <= 1000:
        raise ValueError("result_rank must be between 1 and 1000")
    if int(config_version) < 1:
        raise ValueError("config_version must be at least 1")
    if int(index_version) < 1:
        raise ValueError("index_version must be at least 1")

    engine = get_platform_engine()
    upsert_stmt = (
        _UPSERT_TEST_FEEDBACK_SQLITE
        if is_sqlite_engine(engine)
        else _UPSERT_TEST_FEEDBACK_MSSQL
    )
    now_utc = _utc_now_naive()

    params = {
        "category_id": category_id,
        "query_text": cleaned_query,
        "normalized_query": normalized_query,
        "document_id": cleaned_doc_id,
        "is_relevant": 1 if bool(is_relevant) else 0,
        "note": cleaned_note,
        "result_rank": int(result_rank) if result_rank is not None else None,
        "result_score": float(result_score) if result_score is not None else None,
        "config_version": int(config_version),
        "index_version": int(index_version),
        "created_by": cleaned_created_by,
        "updated_at_utc": now_utc,
    }
    key_params = {
        "category_id": category_id,
        "normalized_query": normalized_query,
        "document_id": cleaned_doc_id,
        "config_version": int(config_version),
        "index_version": int(index_version),
        "created_by": cleaned_created_by,
    }

    with engine.begin() as connection:
        exists = connection.execute(
            text("SELECT 1 FROM searchai.SearchCategories WHERE CategoryId = :category_id"),
            {"category_id": category_id},
        ).first()
        if exists is None:
            raise CategoryNotFoundError(category_id)

        connection.execute(upsert_stmt, params)
        saved_row = connection.execute(_GET_TEST_FEEDBACK_BY_KEY, key_params).mappings().one()

    return _test_feedback_from_row(saved_row)


def list_test_feedback(category_id: str, limit: int = 100) -> dict[str, Any]:
    """List saved admin/tester relevance judgments and notes for one category."""
    get_category(category_id)
    if not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")

    engine = get_platform_engine()
    list_stmt = (
        _LIST_TEST_FEEDBACK_SQLITE
        if is_sqlite_engine(engine)
        else _LIST_TEST_FEEDBACK_MSSQL
    )
    counts_stmt = (
        _TEST_FEEDBACK_COUNTS_SQLITE
        if is_sqlite_engine(engine)
        else _TEST_FEEDBACK_COUNTS_MSSQL
    )

    with engine.connect() as connection:
        rows = connection.execute(
            list_stmt, {"category_id": category_id, "limit": limit}
        ).mappings().all()
        counts = connection.execute(counts_stmt, {"category_id": category_id}).mappings().one()

    return {
        "total_count": int(counts["TotalCount"] or 0),
        "relevant_count": int(counts["RelevantCount"] or 0),
        "not_relevant_count": int(counts["NotRelevantCount"] or 0),
        "items": [_test_feedback_from_row(row) for row in rows],
    }


def list_documents(category_id: str) -> list[dict[str, Any]]:
    with get_platform_engine().connect() as connection:
        rows = connection.execute(_LIST_DOCUMENTS, {"category_id": category_id}).mappings().all()
    documents: list[dict[str, Any]] = []
    for row in rows:
        documents.append(
            {
                "document_id": str(row["DocumentId"]),
                "title": row["Title"] or "",
                "fields": json.loads(row["FieldsJson"]),
                "metadata": json.loads(row["MetadataJson"]),
            }
        )
    return documents


def replace_documents(
    category_id: str,
    documents: list[SearchDocument],
    *,
    updated_by: str,
    replace_all: bool = False,
) -> int:
    """Upsert documents (or replace the full snapshot) and bump index version."""
    if not documents:
        raise ValueError("At least one document is required")
    ids = [doc.document_id for doc in documents]
    if len(ids) != len(set(ids)):
        raise ValueError("Document IDs must be unique in one ingestion batch")

    engine = get_platform_engine()
    upsert_stmt = _UPSERT_DOCUMENT_SQLITE if is_sqlite_engine(engine) else _UPSERT_DOCUMENT_MSSQL
    statement = _INSERT_DOCUMENT if replace_all else upsert_stmt

    with engine.begin() as connection:
        exists = connection.execute(
            text("SELECT 1 FROM searchai.SearchCategories WHERE CategoryId = :category_id"),
            {"category_id": category_id},
        ).first()
        if exists is None:
            raise CategoryNotFoundError(category_id)

        if replace_all:
            connection.execute(_DELETE_DOCUMENTS, {"category_id": category_id})
        connection.execute(
            statement,
            [
                {
                    "category_id": category_id,
                    "document_id": doc.document_id,
                    "title": doc.title,
                    "fields_json": json.dumps(doc.fields, ensure_ascii=False),
                    "metadata_json": json.dumps(doc.metadata, ensure_ascii=False),
                }
                for doc in documents
            ],
        )
        connection.execute(
            _BUMP_INDEX_VERSION,
            {
                "category_id": category_id,
                "updated_at_utc": _utc_now_naive(),
                "updated_by": updated_by,
            },
        )
    return len(documents)

"""Tests for admin/tester engine-testing relevance feedback (searchai.SearchTestFeedback)."""
from __future__ import annotations

import hashlib
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db import platform_db  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services import admin_auth, bonc_auth, embedding_model, platform_search  # noqa: E402


class _MultiActorBoncVerifier(bonc_auth.BoncTokenVerifier):
    def __init__(self, tokens: dict[str, tuple[str, tuple[str, ...]]]) -> None:
        self._tokens = tokens

    def is_configured(self) -> bool:
        return True

    def verify_access_token(self, raw_token: str) -> bonc_auth.VerifiedBoncIdentity:
        entry = self._tokens.get(raw_token)
        if entry is None:
            raise bonc_auth.BoncTokenInvalidError("Invalid test BONC token")
        actor, roles = entry
        return bonc_auth.VerifiedBoncIdentity(
            user_id=actor,
            username=actor,
            expires_at_utc=None,
            roles=roles,
        )


class _FakeEmbeddingModel:
    def encode(self, texts: list[str], convert_to_numpy: bool = True, batch_size: int = 64):
        out = np.zeros((len(texts), embedding_model.EMBEDDING_DIM), dtype="float32")
        for row_idx, text in enumerate(texts):
            for tok in str(text).lower().split():
                digest = hashlib.sha256(tok.encode("utf-8")).digest()
                bucket = int.from_bytes(digest[:2], "big") % embedding_model.EMBEDDING_DIM
                out[row_idx, bucket] += 1.0
            norm = float(np.linalg.norm(out[row_idx]))
            out[row_idx] = out[row_idx] / norm if norm > 0 else np.eye(1, embedding_model.EMBEDDING_DIM)[0]
        return out


def _category_payload(category_id: str = "engineers", display_name: str = "Engineers") -> dict:
    return {
        "category_id": category_id,
        "display_name": display_name,
        "description": "Searchable test directory",
        "source": {"type": "push"},
        "fields": [
            {
                "key": "title",
                "source_column": "Title",
                "label": "Title",
                "role": "title",
                "weight": 4.0,
                "searchable": True,
                "semantic": True,
                "aliases": ["name"],
                "filterable": False,
                "data_type": "text",
                "query_filter_mode": "none",
                "query_match": "all",
            },
            {
                "key": "skills",
                "source_column": "Skills",
                "label": "Skills",
                "role": "skill",
                "weight": 3.0,
                "searchable": True,
                "semantic": True,
                "aliases": ["skill"],
                "filterable": True,
                "data_type": "keyword",
                "query_filter_mode": "preferred",
                "query_match": "any",
            },
        ],
        "synonyms": [],
        "rules": {
            "lexical_enabled": True,
            "semantic_enabled": True,
            "semantic_min_score": 20.0,
            "semantic_high_confidence_score": 75.0,
            "semantic_candidate_limit": 20,
            "lexical_weight": 0.65,
            "semantic_weight": 0.35,
        },
        "active": True,
        "public_search_enabled": False,
    }


class TestSearchTestFeedback(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_env = dict(os.environ)
        os.environ["APP_ENV"] = "local"
        os.environ["PRODUCTION_OBSERVABILITY_ENABLED"] = "false"
        os.environ["SEARCH_PLATFORM_WARMUP_EMBEDDING_MODEL"] = "false"

        self.tester1_headers = {"Authorization": "Bearer tester-1-token"}
        self.tester2_headers = {"Authorization": "Bearer tester-2-token"}
        self.search_only_headers = {"Authorization": "Bearer search-only-token"}
        self.analytics_only_headers = {"Authorization": "Bearer analytics-only-token"}

        admin_auth.reset_auth_provider()
        admin_auth.set_auth_provider(
            bonc_auth.BoncJwtAuthProvider(
                verifier=_MultiActorBoncVerifier(
                    {
                        "tester-1-token": ("admin:tester-1", ("Admin",)),
                        "tester-2-token": ("admin:tester-2", ("Admin",)),
                        "search-only-token": ("admin:search-only", ("SearchTester",)),
                        "analytics-only-token": ("admin:analytics-only", ("AnalyticsViewer",)),
                    }
                ),
                claims_config=bonc_auth.BoncClaimsValidationConfig.delegated_server_verification(),
                role_policy=bonc_auth.BoncRoleAuthorizationPolicy(
                    allowed_admin_roles=frozenset({"Admin", "SuperAdmin"}),
                    role_permission_map={
                        "SearchTester": frozenset({bonc_auth.ADMIN_PERMISSION_SEARCH_EXECUTE}),
                        "AnalyticsViewer": frozenset({bonc_auth.ADMIN_PERMISSION_ANALYTICS_READ}),
                    },
                ),
            )
        )
        platform_db.reset_platform_engine()
        platform_search.clear_all_category_indexes()
        platform_db.set_platform_engine(platform_db.create_in_memory_sqlite_platform_engine())

        self._model_patch = patch(
            "app.services.platform_search.get_model",
            return_value=_FakeEmbeddingModel(),
        )
        self._model_patch.start()

    def tearDown(self) -> None:
        self._model_patch.stop()
        admin_auth.reset_auth_provider()
        platform_search.clear_all_category_indexes()
        platform_db.reset_platform_engine()
        os.environ.clear()
        os.environ.update(self._orig_env)

    def _seed_engine(self, client: TestClient, category_id: str = "engineers") -> None:
        create_resp = client.post(
            "/api/admin/platform/categories",
            json=_category_payload(category_id=category_id, display_name=category_id.title()),
            headers=self.tester1_headers,
        )
        self.assertEqual(create_resp.status_code, 201)
        ingest_resp = client.post(
            f"/api/admin/platform/categories/{category_id}/ingest",
            json={
                "documents": [
                    {
                        "document_id": "doc-1",
                        "title": "Asha Rao",
                        "fields": {"title": "Asha Rao", "skills": "Python, C++"},
                    },
                    {
                        "document_id": "doc-2",
                        "title": "Rohan Mehta",
                        "fields": {"title": "Rohan Mehta", "skills": "Java, Python"},
                    },
                ],
                "replace_all": True,
            },
            headers=self.tester1_headers,
        )
        self.assertEqual(ingest_resp.status_code, 200)

    def test_upsert_updates_in_place_and_keeps_versions_and_index_cache_untouched(self) -> None:
        app = create_app(warmup_embedding_model=False, connect_platform_database=False)
        with TestClient(app) as client:
            self._seed_engine(client, "engineers")

            # Warm in-memory search index cache
            search_resp = client.post(
                "/api/admin/platform/search",
                json={"category": "engineers", "query": "Python C++"},
                headers=self.tester1_headers,
            )
            self.assertEqual(search_resp.status_code, 200)
            search_body = search_resp.json()
            cfg_ver = search_body["config_version"]
            idx_ver = search_body["index_version"]
            self.assertEqual(cfg_ver, 1)
            self.assertEqual(idx_ver, 1)
            cached_index_before = platform_search._INDEXES["engineers"]

            # 1. Create initial rating + note
            create_fb = client.post(
                "/api/admin/platform/categories/engineers/test-feedback",
                json={
                    "query": "  Python   C++  ",
                    "document_id": "doc-1",
                    "is_relevant": True,
                    "note": "  Strong exact match  ",
                    "result_rank": 1,
                    "result_score": 92.5,
                    "config_version": cfg_ver,
                    "index_version": idx_ver,
                },
                headers=self.tester1_headers,
            )
            self.assertEqual(create_fb.status_code, 200)
            first = create_fb.json()
            self.assertEqual(first["category_id"], "engineers")
            self.assertEqual(first["query"], "Python   C++")
            self.assertEqual(first["normalized_query"], "python c++")
            self.assertEqual(first["document_id"], "doc-1")
            self.assertTrue(first["is_relevant"])
            self.assertEqual(first["note"], "Strong exact match")
            self.assertEqual(first["result_rank"], 1)
            self.assertEqual(first["result_score"], 92.5)
            self.assertEqual(first["config_version"], 1)
            self.assertEqual(first["index_version"], 1)
            self.assertEqual(first["created_by"], "admin:tester-1")
            self.assertTrue(first["updated_at_utc"].endswith("Z"))

            # 2. Repeat click by same tester on same normalized query/doc/versions -> updates in place
            update_fb = client.post(
                "/api/admin/platform/categories/engineers/test-feedback",
                json={
                    "query": "python c++",
                    "document_id": "doc-1",
                    "is_relevant": False,
                    "note": "   ",
                    "result_rank": 2,
                    "result_score": 61.25,
                    "config_version": cfg_ver,
                    "index_version": idx_ver,
                },
                headers=self.tester1_headers,
            )
            self.assertEqual(update_fb.status_code, 200)
            updated = update_fb.json()
            self.assertEqual(updated["test_feedback_id"], first["test_feedback_id"])
            self.assertFalse(updated["is_relevant"])
            self.assertIsNone(updated["note"])
            self.assertEqual(updated["result_rank"], 2)
            self.assertEqual(updated["result_score"], 61.25)
            self.assertEqual(updated["query"], "python c++")

            list_after_upsert = client.get(
                "/api/admin/platform/categories/engineers/test-feedback",
                headers=self.tester1_headers,
            )
            self.assertEqual(list_after_upsert.status_code, 200)
            summary = list_after_upsert.json()
            self.assertEqual(summary["total_count"], 1)
            self.assertEqual(summary["relevant_count"], 0)
            self.assertEqual(summary["not_relevant_count"], 1)
            self.assertEqual(len(summary["items"]), 1)

            # 3. Different doc, different tester, or different version creates distinct rows
            for payload, hdrs in [
                (
                    {
                        "query": "python c++",
                        "document_id": "doc-2",
                        "is_relevant": True,
                        "note": "Good backup",
                        "result_rank": 2,
                        "result_score": 78.0,
                        "config_version": 1,
                        "index_version": 1,
                    },
                    self.tester1_headers,
                ),
                (
                    {
                        "query": "python c++",
                        "document_id": "doc-1",
                        "is_relevant": True,
                        "note": "Tester 2 agrees",
                        "config_version": 1,
                        "index_version": 1,
                    },
                    self.tester2_headers,
                ),
                (
                    {
                        "query": "python c++",
                        "document_id": "doc-1",
                        "is_relevant": True,
                        "config_version": 2,
                        "index_version": 2,
                    },
                    self.tester1_headers,
                ),
            ]:
                resp = client.post(
                    "/api/admin/platform/categories/engineers/test-feedback",
                    json=payload,
                    headers=hdrs,
                )
                self.assertEqual(resp.status_code, 200)

            full_list = client.get(
                "/api/admin/platform/categories/engineers/test-feedback",
                headers=self.tester1_headers,
            ).json()
            self.assertEqual(full_list["total_count"], 4)
            self.assertEqual(full_list["relevant_count"], 3)
            self.assertEqual(full_list["not_relevant_count"], 1)
            self.assertEqual(len(full_list["items"]), 4)

            # 4. ConfigVersion, IndexVersion, and in-memory index cache must be completely untouched
            cats = client.get(
                "/api/admin/platform/categories", headers=self.tester1_headers
            ).json()
            eng = next(c for c in cats if c["config"]["category_id"] == "engineers")
            self.assertEqual(eng["config_version"], 1)
            self.assertEqual(eng["index_version"], 1)
            self.assertIs(platform_search._INDEXES["engineers"], cached_index_before)

    def test_category_isolation_limit_and_kpi_isolation(self) -> None:
        app = create_app(warmup_embedding_model=False, connect_platform_database=False)
        with TestClient(app) as client:
            self._seed_engine(client, "engineers")
            self._seed_engine(client, "companies")

            for doc_id, relevant in [("doc-1", True), ("doc-2", False)]:
                r = client.post(
                    "/api/admin/platform/categories/engineers/test-feedback",
                    json={
                        "query": "python",
                        "document_id": doc_id,
                        "is_relevant": relevant,
                        "config_version": 1,
                        "index_version": 1,
                    },
                    headers=self.tester1_headers,
                )
                self.assertEqual(r.status_code, 200)

            r_comp = client.post(
                "/api/admin/platform/categories/companies/test-feedback",
                json={
                    "query": "acme",
                    "document_id": "doc-1",
                    "is_relevant": True,
                    "config_version": 1,
                    "index_version": 1,
                },
                headers=self.tester1_headers,
            )
            self.assertEqual(r_comp.status_code, 200)

            # Limit truncates items list while counts reflect the full category
            eng_limited = client.get(
                "/api/admin/platform/categories/engineers/test-feedback?limit=1",
                headers=self.tester1_headers,
            ).json()
            self.assertEqual(eng_limited["total_count"], 2)
            self.assertEqual(eng_limited["relevant_count"], 1)
            self.assertEqual(eng_limited["not_relevant_count"], 1)
            self.assertEqual(len(eng_limited["items"]), 1)

            comp_list = client.get(
                "/api/admin/platform/categories/companies/test-feedback",
                headers=self.tester1_headers,
            ).json()
            self.assertEqual(comp_list["total_count"], 1)
            self.assertEqual(comp_list["items"][0]["category_id"], "companies")

            # Legacy SearchFeedback, KPIs, and relevance metrics remain untouched
            legacy_fb = client.get(
                "/api/admin/platform/categories/engineers/feedback",
                headers=self.tester1_headers,
            )
            self.assertEqual(legacy_fb.status_code, 200)
            self.assertEqual(legacy_fb.json()["total_count"], 0)

            kpis = client.get(
                "/api/admin/platform/metrics/kpis",
                headers=self.tester1_headers,
            )
            self.assertEqual(kpis.status_code, 200)
            self.assertEqual(kpis.json()["relevance_feedback"]["total_rated_results"], 0)

            rel = client.get(
                "/api/admin/platform/metrics/relevance",
                headers=self.tester1_headers,
            )
            self.assertEqual(rel.status_code, 200)
            self.assertEqual(rel.json()["summary"]["total_rated_results"], 0)

    def test_unknown_category_404_and_invalid_payloads_422(self) -> None:
        app = create_app(warmup_embedding_model=False, connect_platform_database=False)
        with TestClient(app) as client:
            self._seed_engine(client, "engineers")

            valid_payload = {
                "query": "python",
                "document_id": "doc-1",
                "is_relevant": True,
                "note": "Looks good",
                "result_rank": 1,
                "result_score": 88.5,
                "config_version": 1,
                "index_version": 1,
            }

            # Unknown category -> 404 on both POST and GET
            post_404 = client.post(
                "/api/admin/platform/categories/unknown_engine/test-feedback",
                json=valid_payload,
                headers=self.tester1_headers,
            )
            self.assertEqual(post_404.status_code, 404)

            get_404 = client.get(
                "/api/admin/platform/categories/unknown_engine/test-feedback",
                headers=self.tester1_headers,
            )
            self.assertEqual(get_404.status_code, 404)

            # Invalid payloads -> 422
            invalid_cases = [
                {**valid_payload, "extra_field": "forbidden"},
                {**valid_payload, "query": "   "},
                {**valid_payload, "query": "a" * 501},
                {**valid_payload, "document_id": "   "},
                {**valid_payload, "document_id": "d" * 201},
                {**valid_payload, "note": "n" * 1001},
                {**valid_payload, "result_rank": 0},
                {**valid_payload, "result_rank": 1001},
                {**valid_payload, "config_version": 0},
                {**valid_payload, "index_version": 0},
                {"query": "python", "document_id": "doc-1"},
            ]
            for bad_payload in invalid_cases:
                resp = client.post(
                    "/api/admin/platform/categories/engineers/test-feedback",
                    json=bad_payload,
                    headers=self.tester1_headers,
                )
                self.assertEqual(resp.status_code, 422, f"Expected 422 for payload: {bad_payload}")

            # Invalid query limit -> 422
            self.assertEqual(
                client.get(
                    "/api/admin/platform/categories/engineers/test-feedback?limit=0",
                    headers=self.tester1_headers,
                ).status_code,
                422,
            )
            self.assertEqual(
                client.get(
                    "/api/admin/platform/categories/engineers/test-feedback?limit=501",
                    headers=self.tester1_headers,
                ).status_code,
                422,
            )

    def test_auth_and_permission_boundaries(self) -> None:
        app = create_app(warmup_embedding_model=False, connect_platform_database=False)
        with TestClient(app) as client:
            self._seed_engine(client, "engineers")
            payload = {
                "query": "python",
                "document_id": "doc-1",
                "is_relevant": True,
                "config_version": 1,
                "index_version": 1,
            }

            # Unauthenticated -> 401
            self.assertEqual(
                client.post(
                    "/api/admin/platform/categories/engineers/test-feedback", json=payload
                ).status_code,
                401,
            )
            self.assertEqual(
                client.get("/api/admin/platform/categories/engineers/test-feedback").status_code,
                401,
            )

            # admin:search:execute can POST, cannot GET
            self.assertEqual(
                client.post(
                    "/api/admin/platform/categories/engineers/test-feedback",
                    json=payload,
                    headers=self.search_only_headers,
                ).status_code,
                200,
            )
            self.assertEqual(
                client.get(
                    "/api/admin/platform/categories/engineers/test-feedback",
                    headers=self.search_only_headers,
                ).status_code,
                403,
            )

            # admin:analytics:read can GET, cannot POST
            self.assertEqual(
                client.get(
                    "/api/admin/platform/categories/engineers/test-feedback",
                    headers=self.analytics_only_headers,
                ).status_code,
                200,
            )
            self.assertEqual(
                client.post(
                    "/api/admin/platform/categories/engineers/test-feedback",
                    json=payload,
                    headers=self.analytics_only_headers,
                ).status_code,
                403,
            )


if __name__ == "__main__":
    unittest.main()

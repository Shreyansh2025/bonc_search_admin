"""Step 4 tests: KPI surface isolation, public_visible field allow-list, and public search rate limiting."""
from __future__ import annotations

import hashlib
import os
import sys
import threading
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
from app.services import (  # noqa: E402
    admin_auth,
    bonc_auth,
    embedding_model,
    platform_search,
    rate_limiter,
)


class _Step4BoncVerifier(bonc_auth.BoncTokenVerifier):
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
            if norm > 0:
                out[row_idx] /= norm
            else:
                out[row_idx, 0] = 1.0
        return out


def _products_companies_config(category_id: str = "products_companies") -> dict:
    """Representative Products & Companies engine with both public and internal fields."""
    return {
        "category_id": category_id,
        "display_name": "Products & Companies",
        "description": "BONC B2B products and verified supplier directory",
        "source": {"type": "push"},
        "fields": [
            {
                "key": "product_name",
                "source_column": "ProductName",
                "label": "Product Name",
                "role": "title",
                "weight": 4.5,
                "searchable": True,
                "semantic": True,
                "aliases": ["product", "item"],
                "filterable": False,
                # Intentionally omit public_visible to verify backwards-compatible default=True
                "data_type": "text",
                "query_filter_mode": "none",
                "query_match": "all",
            },
            {
                "key": "company_name",
                "source_column": "CompanyName",
                "label": "Company Name",
                "role": "category",
                "weight": 3.5,
                "searchable": True,
                "semantic": True,
                "aliases": ["company", "supplier", "vendor"],
                "filterable": True,
                "public_visible": True,
                "data_type": "keyword",
                "query_filter_mode": "preferred",
                "query_match": "any",
            },
            {
                "key": "city",
                "source_column": "City",
                "label": "City",
                "role": "location",
                "weight": 2.0,
                "searchable": True,
                "semantic": False,
                "aliases": ["city", "location"],
                "filterable": True,
                "public_visible": True,
                "data_type": "keyword",
                "query_filter_mode": "preferred",
                "query_match": "any",
            },
            {
                "key": "internal_margin_notes",
                "source_column": "InternalMarginNotes",
                "label": "Internal Margin Notes",
                "role": "description",
                "weight": 1.0,
                "searchable": True,
                "semantic": False,
                "aliases": ["margin", "internal"],
                "filterable": False,
                "public_visible": False,
                "data_type": "text",
                "query_filter_mode": "none",
                "query_match": "all",
            },
            {
                "key": "internal_tier",
                "source_column": "InternalTier",
                "label": "Internal Tier",
                "role": "general",
                "weight": 1.0,
                "searchable": True,
                "semantic": False,
                "aliases": ["tier"],
                "filterable": True,
                "public_visible": False,
                "data_type": "keyword",
                "query_filter_mode": "preferred",
                "query_match": "any",
            },
        ],
        "synonyms": [{"terms": ["valve", "valves"]}],
        "instructions": "Prefer verified industrial manufacturers in Indore and Pune.",
        "term_boosts": [{"term": "industrial", "boost": 4.0, "field_key": "product_name"}],
        "rules": {
            "lexical_enabled": True,
            "semantic_enabled": True,
            "semantic_min_score": 15.0,
            "semantic_high_confidence_score": 75.0,
            "semantic_candidate_limit": 50,
            "lexical_weight": 0.7,
            "semantic_weight": 0.3,
        },
        "active": True,
        "public_search_enabled": True,
    }


def _sample_products() -> list[dict]:
    return [
        {
            "document_id": "prod-1",
            "title": "Industrial Brass Valve",
            "fields": {
                "product_name": "Industrial Brass Valve",
                "company_name": "Apex Hydraulics Pvt Ltd",
                "city": "Indore",
                "internal_margin_notes": "CONFIDENTIAL 38% dealer margin",
                "internal_tier": "gold_secret_tier",
            },
            "metadata": {"sku": "BV-100"},
        },
        {
            "document_id": "prod-2",
            "title": "Stainless Steel Pump",
            "fields": {
                "product_name": "Stainless Steel Pump",
                "company_name": "Deccan Flow Systems",
                "city": "Pune",
                "internal_margin_notes": "CONFIDENTIAL 22% dealer margin",
                "internal_tier": "silver_secret_tier",
            },
            "metadata": {"sku": "SP-200"},
        },
    ]


class Step4PublicSafetyAndKpisTests(unittest.TestCase):
    def setUp(self) -> None:
        self._env_backup = dict(os.environ)
        os.environ["PRODUCTION_OBSERVABILITY_ENABLED"] = "false"
        os.environ["BONC_AUTH_VERIFY_URL"] = "https://bonc-test.local/api/userService/getUserDetail"
        os.environ["PUBLIC_SEARCH_RATE_LIMIT_ENABLED"] = "true"
        os.environ["PUBLIC_SEARCH_RATE_LIMIT_REQUESTS"] = "60"
        os.environ["PUBLIC_SEARCH_RATE_LIMIT_WINDOW_SECONDS"] = "60"
        os.environ["PUBLIC_SEARCH_TRUST_PROXY_HEADERS"] = "false"

        admin_auth.reset_auth_provider()
        admin_auth.set_auth_provider(
            bonc_auth.BoncJwtAuthProvider(
                verifier=_Step4BoncVerifier(
                    {
                        "bonc-admin-token": ("admin.step4", ("Admin",)),
                    }
                ),
                claims_config=bonc_auth.BoncClaimsValidationConfig.delegated_server_verification(),
                role_policy=bonc_auth.BoncRoleAuthorizationPolicy(
                    allowed_admin_roles=frozenset({"Admin", "SuperAdmin"}),
                ),
            )
        )
        platform_db.reset_platform_engine()
        platform_search.clear_all_category_indexes()
        rate_limiter.reset_public_search_rate_limiter()
        platform_db.set_platform_engine(platform_db.create_in_memory_sqlite_platform_engine())
        self.admin_headers = {"Authorization": "Bearer bonc-admin-token"}

        self.fake_model = _FakeEmbeddingModel()
        self._model_patcher = patch(
            "app.services.platform_search.get_model",
            return_value=self.fake_model,
        )
        self._model_patcher.start()

    def tearDown(self) -> None:
        self._model_patcher.stop()
        admin_auth.reset_auth_provider()
        platform_search.clear_all_category_indexes()
        rate_limiter.reset_public_search_rate_limiter()
        platform_db.reset_platform_engine()
        os.environ.clear()
        os.environ.update(self._env_backup)

    def _seed_products_engine(self, client: TestClient) -> dict:
        created = client.post(
            "/api/admin/platform/categories",
            json=_products_companies_config(),
            headers=self.admin_headers,
        )
        self.assertEqual(created.status_code, 201, created.text)
        ingested = client.post(
            "/api/admin/platform/categories/products_companies/ingest",
            json={"replace_all": True, "documents": _sample_products()},
            headers=self.admin_headers,
        )
        self.assertEqual(ingested.status_code, 200, ingested.text)
        return created.json()

    def test_kpis_exclude_admin_surface_by_default_and_support_toggle_and_isolate_test_feedback(
        self,
    ) -> None:
        app = create_app(warmup_embedding_model=False, connect_platform_database=False)
        with TestClient(app) as client:
            self._seed_products_engine(client)

            # 1 public search with hits + 1 public zero-result search
            pub_hit = client.post(
                "/api/platform/search",
                json={"category": "products_companies", "query": "Industrial Brass Valve"},
            )
            self.assertEqual(pub_hit.status_code, 200)
            self.assertGreaterEqual(pub_hit.json()["total_count"], 1)

            pub_zero = client.post(
                "/api/platform/search",
                json={"category": "products_companies", "query": "zzznonexistentwidget"},
            )
            self.assertEqual(pub_zero.status_code, 200)
            self.assertEqual(pub_zero.json()["total_count"], 0)

            # 3 admin test searches (2 zero-result + 1 hit)
            for query in ("zzzadmintestone", "zzzadmintesttwo", "Stainless Steel Pump"):
                adm = client.post(
                    "/api/admin/platform/search",
                    json={"category": "products_companies", "query": query},
                    headers=self.admin_headers,
                )
                self.assertEqual(adm.status_code, 200)

            # Save tester feedback in SearchTestFeedback -> must NEVER affect KPIs or relevance
            fb = client.post(
                "/api/admin/platform/categories/products_companies/test-feedback",
                json={
                    "query": "Industrial Brass Valve",
                    "document_id": "prod-1",
                    "is_relevant": False,
                    "note": "Tester note only",
                    "result_rank": 1,
                    "result_score": 92.0,
                    "config_version": 1,
                    "index_version": 1,
                },
                headers=self.admin_headers,
            )
            self.assertEqual(fb.status_code, 200)

            # Default KPIs: surface="public" ONLY (2 public attempts, 1 zero-result = 50.0%)
            default_kpis = client.get(
                "/api/admin/platform/metrics/kpis?category=products_companies",
                headers=self.admin_headers,
            )
            self.assertEqual(default_kpis.status_code, 200)
            default_body = default_kpis.json()
            self.assertEqual(default_body["window"]["surface"], "public")
            self.assertFalse(default_body["window"]["include_admin"])
            self.assertEqual(default_body["search_kpis"]["total_search_attempts"], 2)
            self.assertEqual(default_body["search_kpis"]["zero_result_searches"], 1)
            self.assertEqual(default_body["search_kpis"]["zero_result_rate_pct"], 50.0)
            self.assertEqual(default_body["relevance_feedback"]["total_rated_results"], 0)

            # include_admin=true: includes both public (2) and admin (3) = 5 total, 3 zero-result = 60.0%
            all_kpis = client.get(
                "/api/admin/platform/metrics/kpis?category=products_companies&include_admin=true",
                headers=self.admin_headers,
            )
            self.assertEqual(all_kpis.status_code, 200)
            all_body = all_kpis.json()
            self.assertEqual(all_body["window"]["surface"], "all")
            self.assertTrue(all_body["window"]["include_admin"])
            self.assertEqual(all_body["search_kpis"]["total_search_attempts"], 5)
            self.assertEqual(all_body["search_kpis"]["zero_result_searches"], 3)
            self.assertEqual(all_body["search_kpis"]["zero_result_rate_pct"], 60.0)
            self.assertEqual(all_body["relevance_feedback"]["total_rated_results"], 0)

            # Explicit surface=admin: only the 3 admin test searches
            admin_only_kpis = client.get(
                "/api/admin/platform/metrics/kpis?category=products_companies&surface=admin",
                headers=self.admin_headers,
            )
            self.assertEqual(admin_only_kpis.status_code, 200)
            admin_body = admin_only_kpis.json()
            self.assertEqual(admin_body["window"]["surface"], "admin")
            self.assertTrue(admin_body["window"]["include_admin"])
            self.assertEqual(admin_body["search_kpis"]["total_search_attempts"], 3)
            self.assertEqual(admin_body["search_kpis"]["zero_result_searches"], 2)

            # Explicit surface=all matches include_admin=true
            explicit_all = client.get(
                "/api/admin/platform/metrics/kpis?category=products_companies&surface=all",
                headers=self.admin_headers,
            ).json()
            self.assertEqual(explicit_all["search_kpis"]["total_search_attempts"], 5)

            # Invalid surface parameter rejected with 422
            bad_surface = client.get(
                "/api/admin/platform/metrics/kpis?surface=invalid_surface",
                headers=self.admin_headers,
            )
            self.assertEqual(bad_surface.status_code, 422)

            # Relevance metrics endpoint also stays isolated from SearchTestFeedback
            rel = client.get(
                "/api/admin/platform/metrics/relevance?category=products_companies",
                headers=self.admin_headers,
            ).json()
            self.assertEqual(rel["summary"]["total_rated_results"], 0)

    def test_public_visible_filters_public_responses_without_reindexing_while_admin_sees_all_fields(
        self,
    ) -> None:
        app = create_app(warmup_embedding_model=False, connect_platform_database=False)
        with TestClient(app) as client:
            created = self._seed_products_engine(client)
            # Backwards-compatible default: product_name omitted public_visible -> True
            product_field = next(
                f for f in created["config"]["fields"] if f["key"] == "product_name"
            )
            self.assertTrue(product_field["public_visible"])

            # 1. Public search omits fields with public_visible=False
            pub_resp = client.post(
                "/api/platform/search",
                json={
                    "category": "products_companies",
                    "query": "Industrial Brass Valve Indore gold_secret_tier",
                },
            )
            self.assertEqual(pub_resp.status_code, 200, pub_resp.text)
            pub_body = pub_resp.json()
            self.assertGreaterEqual(len(pub_body["data"]), 1)
            top_pub = pub_body["data"][0]
            self.assertEqual(top_pub["id"], "prod-1")
            self.assertIn("product_name", top_pub["fields"])
            self.assertIn("company_name", top_pub["fields"])
            self.assertIn("city", top_pub["fields"])
            self.assertNotIn("internal_margin_notes", top_pub["fields"])
            self.assertNotIn("internal_tier", top_pub["fields"])
            self.assertNotIn("internal_margin_notes", top_pub["matched_fields"])
            self.assertNotIn("internal_tier", top_pub["matched_fields"])
            self.assertNotIn("internal_tier", pub_body["query_understanding"]["matched_values"])
            self.assertNotIn("internal_tier", pub_body["query_plan"]["matched_values"])
            for constraint in pub_body["query_understanding"]["constraints"]:
                self.assertNotEqual(constraint.get("field"), "internal_tier")

            # Explicit public filter on a hidden field is rejected cleanly with 400
            hidden_filter_resp = client.post(
                "/api/platform/search",
                json={
                    "category": "products_companies",
                    "query": "Industrial Brass Valve",
                    "filters": [
                        {
                            "field": "internal_tier",
                            "operator": "eq",
                            "value": "gold_secret_tier",
                        }
                    ],
                },
            )
            self.assertEqual(hidden_filter_resp.status_code, 400)

            # 2. Admin search returns ALL mapped fields (including public_visible=False)
            adm_resp = client.post(
                "/api/admin/platform/search",
                json={
                    "category": "products_companies",
                    "query": "Industrial Brass Valve",
                },
                headers=self.admin_headers,
            )
            self.assertEqual(adm_resp.status_code, 200)
            top_adm = adm_resp.json()["data"][0]
            self.assertIn("internal_margin_notes", top_adm["fields"])
            self.assertEqual(
                top_adm["fields"]["internal_margin_notes"],
                "CONFIDENTIAL 38% dealer margin",
            )
            self.assertEqual(top_adm["fields"]["internal_tier"], "gold_secret_tier")

            # 3. Draft preview search also returns ALL mapped fields for admin inspection
            draft_cfg = _products_companies_config()
            prev_resp = client.post(
                "/api/admin/platform/categories/products_companies/preview-search",
                json={"query": "Industrial Brass Valve", "draft_config": draft_cfg},
                headers=self.admin_headers,
            )
            self.assertEqual(prev_resp.status_code, 200)
            top_prev = prev_resp.json()["data"][0]
            self.assertIn("internal_margin_notes", top_prev["fields"])
            self.assertIn("internal_tier", top_prev["fields"])

            # 4. Toggling public_visible on city -> False is query-time-only (no index rebuild)
            cached_index_before = platform_search._INDEXES["products_companies"]
            updated_cfg = _products_companies_config()
            for field in updated_cfg["fields"]:
                if field["key"] == "city":
                    field["public_visible"] = False
            upd_resp = client.put(
                "/api/admin/platform/categories/products_companies",
                json={
                    "expected_version": 1,
                    "config": updated_cfg,
                    "change_reason": "Hide city from public payload",
                },
                headers=self.admin_headers,
            )
            self.assertEqual(upd_resp.status_code, 200, upd_resp.text)
            upd_body = upd_resp.json()
            self.assertEqual(upd_body["config_version"], 2)
            self.assertEqual(upd_body["index_version"], 1)
            self.assertFalse(upd_body["index_rebuild_required"])
            self.assertIs(
                platform_search._INDEXES["products_companies"], cached_index_before
            )

            # Next public search immediately hides city without rebuilding FAISS index
            pub_after = client.post(
                "/api/platform/search",
                json={"category": "products_companies", "query": "Industrial Brass Valve"},
            ).json()
            self.assertNotIn("city", pub_after["data"][0]["fields"])
            self.assertIn("product_name", pub_after["data"][0]["fields"])

    def test_public_search_rate_limiting_returns_429_and_logs_search_log_cleanly(self) -> None:
        os.environ["PUBLIC_SEARCH_RATE_LIMIT_ENABLED"] = "true"
        os.environ["PUBLIC_SEARCH_RATE_LIMIT_REQUESTS"] = "3"
        os.environ["PUBLIC_SEARCH_RATE_LIMIT_WINDOW_SECONDS"] = "60"
        rate_limiter.reset_public_search_rate_limiter()

        app = create_app(warmup_embedding_model=False, connect_platform_database=False)
        with TestClient(app) as client:
            self._seed_products_engine(client)

            # First 3 requests for default client succeed
            for i in range(3):
                resp = client.post(
                    "/api/platform/search",
                    json={"category": "products_companies", "query": f"Brass Valve {i}"},
                )
                self.assertEqual(resp.status_code, 200, f"Request #{i + 1} failed: {resp.text}")

            # 4th request exceeds limit -> HTTP 429 with Retry-After header and clear detail
            limited = client.post(
                "/api/platform/search",
                json={"category": "products_companies", "query": "Brass Valve 4"},
            )
            self.assertEqual(limited.status_code, 429)
            self.assertIn("rate limit", limited.json()["detail"].lower())
            retry_after = int(limited.headers.get("retry-after", "0"))
            self.assertGreaterEqual(retry_after, 1)
            self.assertLessEqual(retry_after, 60)

            # A different anonymous session cookie gets its own independent quota
            other_session = client.post(
                "/api/platform/search",
                json={"category": "products_companies", "query": "Stainless Steel Pump"},
                cookies={"search_session_id": "distinct-session-cookie-001"},
            )
            self.assertEqual(other_session.status_code, 200)

            # Admin search endpoint is NOT blocked by the public rate limiter
            adm = client.post(
                "/api/admin/platform/search",
                json={"category": "products_companies", "query": "Brass Valve"},
                headers=self.admin_headers,
            )
            self.assertEqual(adm.status_code, 200)

            # Verify the 429 attempt was cleanly persisted in SearchLogs (surface="public")
            logs = client.get(
                "/api/admin/platform/search-logs?surface=public&status_code=429",
                headers=self.admin_headers,
            )
            self.assertEqual(logs.status_code, 200)
            logs_body = logs.json()
            self.assertEqual(logs_body["summary"]["total_attempts"], 1)
            item = logs_body["items"][0]
            self.assertEqual(item["http_status"], 429)
            self.assertEqual(item["outcome"], "client_error")
            self.assertEqual(item["error_code"], "http_429_rate_limited")
            self.assertEqual(item["search_surface"], "public")
            self.assertEqual(item["category_id"], "products_companies")

            # Verify public KPIs count the 429 as a 4xx client error (not a 5xx server failure)
            kpis = client.get(
                "/api/admin/platform/metrics/kpis?category=products_companies",
                headers=self.admin_headers,
            ).json()
            # 3 allowed + 1 rate-limited + 1 distinct session = 5 public attempts (admin excluded)
            self.assertEqual(kpis["search_kpis"]["total_search_attempts"], 5)
            self.assertEqual(kpis["search_kpis"]["client_error_searches_4xx"], 1)
            self.assertEqual(kpis["search_kpis"]["server_error_searches_5xx"], 0)

    def test_sliding_window_rate_limiter_expiry_and_thread_safety(self) -> None:
        limiter = rate_limiter.SlidingWindowRateLimiter(max_keys=100)
        self.assertEqual(limiter.check("ip:1.2.3.4", max_requests=2, window_seconds=10, now=100.0), (True, 0))
        self.assertEqual(limiter.check("ip:1.2.3.4", max_requests=2, window_seconds=10, now=102.0), (True, 0))
        allowed, retry_after = limiter.check("ip:1.2.3.4", max_requests=2, window_seconds=10, now=104.0)
        self.assertFalse(allowed)
        self.assertEqual(retry_after, 6)
        # Once the first request slides past the 10s window, the client is allowed again
        self.assertEqual(limiter.check("ip:1.2.3.4", max_requests=2, window_seconds=10, now=110.1), (True, 0))

        # Concurrent check under contention must admit strictly max_requests requests
        limiter.reset()
        admitted = 0
        lock = threading.Lock()
        barrier = threading.Barrier(12)

        def _worker() -> None:
            nonlocal admitted
            barrier.wait()
            ok, _ = limiter.check("ip:concurrent", max_requests=5, window_seconds=60, now=200.0)
            if ok:
                with lock:
                    admitted += 1

        threads = [threading.Thread(target=_worker) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(admitted, 5)


if __name__ == "__main__":
    unittest.main()

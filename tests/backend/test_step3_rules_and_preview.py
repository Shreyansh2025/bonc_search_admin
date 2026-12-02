"""Step 3 tests: IndexVersion decoupling, per-category build locking, instructions, term_boosts & draft preview search."""
from __future__ import annotations

import hashlib
import os
import sys
import threading
import time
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


class _Step3BoncVerifier(bonc_auth.BoncTokenVerifier):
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


class _CountingFakeEmbeddingModel:
    def __init__(self) -> None:
        self.encode_calls = 0

    def encode(self, texts: list[str], convert_to_numpy: bool = True, batch_size: int = 64):
        self.encode_calls += 1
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


def _base_config(category_id: str = "engineers") -> dict:
    return {
        "category_id": category_id,
        "display_name": "Engineers",
        "description": "Engineering talent directory",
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
                "aliases": ["name", "role"],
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
            {
                "key": "city",
                "source_column": "City",
                "label": "City",
                "role": "location",
                "weight": 1.5,
                "searchable": True,
                "semantic": False,
                "aliases": ["city"],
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


class TestStep3RulesAndPreview(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_env = dict(os.environ)
        os.environ["APP_ENV"] = "local"
        os.environ["PRODUCTION_OBSERVABILITY_ENABLED"] = "false"
        os.environ["SEARCH_PLATFORM_WARMUP_EMBEDDING_MODEL"] = "false"

        self.admin_headers = {"Authorization": "Bearer admin-token"}
        self.analytics_only_headers = {"Authorization": "Bearer analytics-only-token"}

        admin_auth.reset_auth_provider()
        admin_auth.set_auth_provider(
            bonc_auth.BoncJwtAuthProvider(
                verifier=_Step3BoncVerifier(
                    {
                        "admin-token": ("admin:step3", ("Admin",)),
                        "analytics-only-token": ("admin:viewer", ("AnalyticsViewer",)),
                    }
                ),
                claims_config=bonc_auth.BoncClaimsValidationConfig.delegated_server_verification(),
                role_policy=bonc_auth.BoncRoleAuthorizationPolicy(
                    allowed_admin_roles=frozenset({"Admin", "SuperAdmin"}),
                    role_permission_map={
                        "AnalyticsViewer": frozenset({bonc_auth.ADMIN_PERMISSION_ANALYTICS_READ}),
                    },
                ),
            )
        )
        platform_db.reset_platform_engine()
        platform_search.clear_all_category_indexes()
        platform_db.set_platform_engine(platform_db.create_in_memory_sqlite_platform_engine())

        self.fake_model = _CountingFakeEmbeddingModel()
        self._model_patch = patch(
            "app.services.platform_search.get_model",
            return_value=self.fake_model,
        )
        self._model_patch.start()

    def tearDown(self) -> None:
        self._model_patch.stop()
        admin_auth.reset_auth_provider()
        platform_search.clear_all_category_indexes()
        platform_db.reset_platform_engine()
        os.environ.clear()
        os.environ.update(self._orig_env)

    def _seed_engine(self, client: TestClient) -> None:
        r = client.post(
            "/api/admin/platform/categories",
            json=_base_config("engineers"),
            headers=self.admin_headers,
        )
        self.assertEqual(r.status_code, 201)
        ingest = client.post(
            "/api/admin/platform/categories/engineers/ingest",
            json={
                "documents": [
                    {
                        "document_id": "eng-1",
                        "title": "Python Backend Developer",
                        "fields": {
                            "title": "Python Backend Developer",
                            "skills": "Python, Django, Intern",
                            "city": "Indore",
                        },
                    },
                    {
                        "document_id": "eng-2",
                        "title": "Python Backend Developer",
                        "fields": {
                            "title": "Python Backend Developer",
                            "skills": "Python, FastAPI, Senior",
                            "city": "Pune",
                        },
                    },
                ],
                "replace_all": True,
            },
            headers=self.admin_headers,
        )
        self.assertEqual(ingest.status_code, 200)

    def test_query_time_updates_preserve_index_version_and_cache_while_structural_updates_rebuild(
        self,
    ) -> None:
        app = create_app(warmup_embedding_model=False, connect_platform_database=False)
        with TestClient(app) as client:
            self._seed_engine(client)

            # Initial search builds FAISS index once
            s1 = client.post(
                "/api/admin/platform/search",
                json={"category": "engineers", "query": "python backend"},
                headers=self.admin_headers,
            )
            self.assertEqual(s1.status_code, 200)
            self.assertEqual(s1.json()["config_version"], 1)
            self.assertEqual(s1.json()["index_version"], 1)
            cached_before = platform_search._INDEXES["engineers"]
            encode_calls_after_warmup = self.fake_model.encode_calls

            # Query-time update: synonyms, rules, instructions, term_boosts, field weight/aliases, display_name
            cfg_v2 = _base_config("engineers")
            cfg_v2["display_name"] = "Engineers Tuned"
            cfg_v2["synonyms"] = [{"terms": ["py", "python"]}]
            cfg_v2["instructions"] = "  Prioritize FastAPI experience and demote interns.  "
            cfg_v2["term_boosts"] = [
                {"term": "fastapi", "boost": 12.0, "field_key": "skills"},
                {"term": "intern", "boost": -15.0, "field_key": None},
            ]
            cfg_v2["rules"]["lexical_weight"] = 0.75
            cfg_v2["rules"]["semantic_weight"] = 0.25
            cfg_v2["fields"][1]["weight"] = 5.0
            cfg_v2["fields"][1]["aliases"] = ["skill", "tech"]

            u2 = client.put(
                "/api/admin/platform/categories/engineers",
                json={
                    "expected_version": 1,
                    "config": cfg_v2,
                    "change_reason": "Query-time tuning",
                },
                headers=self.admin_headers,
            )
            self.assertEqual(u2.status_code, 200)
            u2_body = u2.json()
            self.assertEqual(u2_body["config_version"], 2)
            self.assertEqual(u2_body["index_version"], 1)
            self.assertFalse(u2_body["index_rebuild_required"])
            self.assertEqual(
                u2_body["config"]["instructions"],
                "Prioritize FastAPI experience and demote interns.",
            )
            # Live cache must NOT be evicted or replaced
            self.assertIs(platform_search._INDEXES["engineers"], cached_before)

            # System health must still report cache_status == "warm" (not stale)
            health = client.get(
                "/api/admin/platform/system-health", headers=self.admin_headers
            ).json()
            eng_health = next(
                c
                for c in health["components"]["category_indexes"]["items"]
                if c["category_id"] == "engineers"
            )
            self.assertEqual(eng_health["cache_status"], "warm")
            self.assertEqual(eng_health["config_version"], 2)
            self.assertEqual(eng_health["index_version"], 1)

            # Subsequent search reuses the warm FAISS index (only 1 encode call for the query, NOT doc re-embedding)
            s2 = client.post(
                "/api/admin/platform/search",
                json={"category": "engineers", "query": "py backend"},
                headers=self.admin_headers,
            )
            self.assertEqual(s2.status_code, 200)
            self.assertIs(platform_search._INDEXES["engineers"], cached_before)
            self.assertEqual(self.fake_model.encode_calls, encode_calls_after_warmup + 1)
            self.assertEqual(s2.json()["data"][0]["id"], "eng-2")

            # Query-time-only rollback (v2 -> v1) also preserves IndexVersion & warm cache
            rb_qt = client.post(
                "/api/admin/platform/categories/engineers/rollback",
                json={
                    "target_version": 1,
                    "expected_version": 2,
                    "reason": "Revert query-time tuning",
                },
                headers=self.admin_headers,
            )
            self.assertEqual(rb_qt.status_code, 200)
            self.assertEqual(rb_qt.json()["config_version"], 3)
            self.assertEqual(rb_qt.json()["index_version"], 1)
            self.assertFalse(rb_qt.json()["index_rebuild_required"])
            self.assertIs(platform_search._INDEXES["engineers"], cached_before)

            # Structural update (enabling semantic on city field) MUST increment IndexVersion & evict cache
            cfg_v4 = _base_config("engineers")
            cfg_v4["fields"][2]["semantic"] = True
            u4 = client.put(
                "/api/admin/platform/categories/engineers",
                json={
                    "expected_version": 3,
                    "config": cfg_v4,
                    "change_reason": "Include city in semantic embeddings",
                },
                headers=self.admin_headers,
            )
            self.assertEqual(u4.status_code, 200)
            self.assertEqual(u4.json()["config_version"], 4)
            self.assertEqual(u4.json()["index_version"], 2)
            self.assertTrue(u4.json()["index_rebuild_required"])
            self.assertNotIn("engineers", platform_search._INDEXES)

    def test_per_category_double_checked_locking_prevents_duplicate_builds(self) -> None:
        app = create_app(warmup_embedding_model=False, connect_platform_database=False)
        with TestClient(app) as client:
            self._seed_engine(client)
        platform_search.clear_all_category_indexes()

        build_counter = {"count": 0}
        orig_build = platform_search._build_weighted_semantic_vectors

        def slow_build(*args, **kwargs):
            build_counter["count"] += 1
            time.sleep(0.08)
            return orig_build(*args, **kwargs)

        barrier = threading.Barrier(6)
        errors: list[Exception] = []
        results: list[dict] = []

        def worker():
            try:
                barrier.wait()
                res = platform_search.search_category(
                    query="python backend", category_id="engineers"
                )
                results.append(res)
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        with patch(
            "app.services.platform_search._build_weighted_semantic_vectors",
            side_effect=slow_build,
        ):
            threads = [threading.Thread(target=worker) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 6)
        self.assertEqual(build_counter["count"], 1)

    def test_term_boosts_scoring_ranking_signals_and_validation(self) -> None:
        app = create_app(warmup_embedding_model=False, connect_platform_database=False)
        with TestClient(app) as client:
            self._seed_engine(client)

            # Apply term boost (+15 fastapi) and demotion (-18 intern)
            cfg = _base_config("engineers")
            cfg["instructions"] = "   "  # normalizes to None
            cfg["term_boosts"] = [
                {"term": "fastapi", "boost": 15.0, "field_key": "skills"},
                {"term": "intern", "boost": -18.0, "field_key": None},
            ]
            upd = client.put(
                "/api/admin/platform/categories/engineers",
                json={"expected_version": 1, "config": cfg},
                headers=self.admin_headers,
            )
            self.assertEqual(upd.status_code, 200)
            self.assertIsNone(upd.json()["config"]["instructions"])

            search = client.post(
                "/api/admin/platform/search",
                json={"category": "engineers", "query": "python backend developer"},
                headers=self.admin_headers,
            )
            self.assertEqual(search.status_code, 200)
            data = search.json()["data"]
            self.assertEqual(len(data), 2)
            self.assertEqual(data[0]["id"], "eng-2")
            self.assertEqual(data[1]["id"], "eng-1")
            self.assertEqual(data[0]["ranking_signals"]["term_boost"], 15.0)
            self.assertEqual(
                data[0]["ranking_signals"]["matched_term_boosts"][0]["term"], "fastapi"
            )
            self.assertEqual(data[1]["ranking_signals"]["term_boost"], -18.0)
            self.assertEqual(
                data[1]["ranking_signals"]["matched_term_boosts"][0]["term"], "intern"
            )
            self.assertGreater(data[0]["score"], data[1]["score"])

            # Validation failures -> 422
            bad_configs = []
            # 1. Unknown field_key
            c1 = _base_config("engineers")
            c1["term_boosts"] = [{"term": "fastapi", "boost": 5.0, "field_key": "nonexistent"}]
            bad_configs.append(c1)
            # 2. Duplicate (term, field_key) case-insensitively
            c2 = _base_config("engineers")
            c2["term_boosts"] = [
                {"term": "FastAPI", "boost": 5.0, "field_key": "skills"},
                {"term": "fastapi", "boost": 8.0, "field_key": "skills"},
            ]
            bad_configs.append(c2)
            # 3. Boost out of bounds
            c3 = _base_config("engineers")
            c3["term_boosts"] = [{"term": "fastapi", "boost": 25.0}]
            bad_configs.append(c3)
            c4 = _base_config("engineers")
            c4["term_boosts"] = [{"term": "intern", "boost": -25.0}]
            bad_configs.append(c4)
            # 4. Instructions > 2000 chars
            c5 = _base_config("engineers")
            c5["instructions"] = "x" * 2001
            bad_configs.append(c5)
            # 5. > 50 term_boosts
            c6 = _base_config("engineers")
            c6["term_boosts"] = [{"term": f"term{i}", "boost": 1.0} for i in range(51)]
            bad_configs.append(c6)

            for bad_cfg in bad_configs:
                resp = client.put(
                    "/api/admin/platform/categories/engineers",
                    json={"expected_version": 2, "config": bad_cfg},
                    headers=self.admin_headers,
                )
                self.assertEqual(resp.status_code, 422)

    def test_preview_search_executes_draft_rules_without_mutating_live_state_or_kpis(
        self,
    ) -> None:
        app = create_app(warmup_embedding_model=False, connect_platform_database=False)
        with TestClient(app) as client:
            self._seed_engine(client)

            # 1. Cold-cache preview search must NOT populate live _INDEXES or KPIs
            cold_draft = _base_config("engineers")
            cold_draft["term_boosts"] = [{"term": "fastapi", "boost": 15.0, "field_key": "skills"}]
            cold_prev = client.post(
                "/api/admin/platform/categories/engineers/preview-search",
                json={"query": "python backend", "draft_config": cold_draft},
                headers=self.admin_headers,
            )
            self.assertEqual(cold_prev.status_code, 200)
            self.assertTrue(cold_prev.json()["is_draft_preview"])
            self.assertFalse(cold_prev.json()["reused_live_index"])
            self.assertNotIn("engineers", platform_search._INDEXES)

            kpis_before = client.get(
                "/api/admin/platform/metrics/kpis", headers=self.admin_headers
            ).json()
            self.assertEqual(kpis_before["search_kpis"]["total_search_attempts"], 0)

            # 2. Warm live cache with a real admin search
            live_search = client.post(
                "/api/admin/platform/search",
                json={"category": "engineers", "query": "python backend"},
                headers=self.admin_headers,
            )
            self.assertEqual(live_search.status_code, 200)
            cached_live_index = platform_search._INDEXES["engineers"]

            # 3. Query-time-compatible draft preview reuses warm live index and applies draft rules
            draft_qt = _base_config("engineers")
            draft_qt["synonyms"] = [{"terms": ["py", "python"]}]
            draft_qt["term_boosts"] = [
                {"term": "fastapi", "boost": 16.0, "field_key": "skills"},
                {"term": "intern", "boost": -18.0},
            ]
            prev_qt = client.post(
                "/api/admin/platform/categories/engineers/preview-search",
                json={"query": "py backend", "draft_config": draft_qt},
                headers=self.admin_headers,
            )
            self.assertEqual(prev_qt.status_code, 200)
            prev_qt_body = prev_qt.json()
            self.assertTrue(prev_qt_body["is_draft_preview"])
            self.assertTrue(prev_qt_body["reused_live_index"])
            self.assertEqual(prev_qt_body["data"][0]["id"], "eng-2")
            self.assertEqual(prev_qt_body["data"][0]["ranking_signals"]["term_boost"], 16.0)
            self.assertEqual(prev_qt_body["data"][1]["ranking_signals"]["term_boost"], -18.0)

            # 4. Structurally different draft preview builds ephemeral index without disturbing live cache
            draft_struct = _base_config("engineers")
            draft_struct["fields"][2]["semantic"] = True
            prev_struct = client.post(
                "/api/admin/platform/categories/engineers/preview-search",
                json={"query": "python backend", "draft_config": draft_struct},
                headers=self.admin_headers,
            )
            self.assertEqual(prev_struct.status_code, 200)
            self.assertTrue(prev_struct.json()["is_draft_preview"])
            self.assertFalse(prev_struct.json()["reused_live_index"])
            self.assertIs(platform_search._INDEXES["engineers"], cached_live_index)

            # 5. Live DB config, versions, history, and KPI search attempt count are all untouched
            cats = client.get(
                "/api/admin/platform/categories", headers=self.admin_headers
            ).json()
            eng = next(c for c in cats if c["config"]["category_id"] == "engineers")
            self.assertEqual(eng["config_version"], 1)
            self.assertEqual(eng["index_version"], 1)
            self.assertEqual(eng["config"]["term_boosts"], [])
            history = client.get(
                "/api/admin/platform/categories/engineers/history",
                headers=self.admin_headers,
            ).json()["items"]
            self.assertEqual(len(history), 1)

            # Default KPIs exclude admin test searches (0 public attempts so far)
            kpis_default = client.get(
                "/api/admin/platform/metrics/kpis", headers=self.admin_headers
            ).json()
            self.assertEqual(kpis_default["search_kpis"]["total_search_attempts"], 0)

            # Even with include_admin=true, only the 1 live admin search was logged;
            # the 3 preview searches did NOT affect KPIs
            kpis_after = client.get(
                "/api/admin/platform/metrics/kpis?include_admin=true",
                headers=self.admin_headers,
            ).json()
            self.assertEqual(kpis_after["search_kpis"]["total_search_attempts"], 1)

            # 6. Error & permission boundaries
            mismatch = client.post(
                "/api/admin/platform/categories/engineers/preview-search",
                json={"query": "python", "draft_config": _base_config("other_cat")},
                headers=self.admin_headers,
            )
            self.assertEqual(mismatch.status_code, 422)

            not_found = client.post(
                "/api/admin/platform/categories/missing_cat/preview-search",
                json={"query": "python", "draft_config": _base_config("missing_cat")},
                headers=self.admin_headers,
            )
            self.assertEqual(not_found.status_code, 404)

            unauth = client.post(
                "/api/admin/platform/categories/engineers/preview-search",
                json={"query": "python", "draft_config": draft_qt},
            )
            self.assertEqual(unauth.status_code, 401)

            forbidden = client.post(
                "/api/admin/platform/categories/engineers/preview-search",
                json={"query": "python", "draft_config": draft_qt},
                headers=self.analytics_only_headers,
            )
            self.assertEqual(forbidden.status_code, 403)


if __name__ == "__main__":
    unittest.main()

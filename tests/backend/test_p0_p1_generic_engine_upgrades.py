"""Unit tests covering P0 latency/filter correctness and P1 generic relevance/semantic upgrades."""
from __future__ import annotations

import hashlib
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from pydantic import ValidationError

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db import platform_db  # noqa: E402
from app.repositories import category_store  # noqa: E402
from app.schemas.platform import CategoryConfig, CategoryRules, SearchDocument  # noqa: E402
from app.services import (  # noqa: E402
    embedding_model,
    platform_search,
    query_understanding,
    ranking_v2,
)


class _DeterministicTestModel:
    """Offline 384-d bag-of-tokens embedding model with call counter."""

    def __init__(self) -> None:
        self.encode_calls = 0

    def encode(self, texts: list[str], convert_to_numpy: bool = True, batch_size: int = 64):
        self.encode_calls += 1
        out = np.zeros((len(texts), embedding_model.EMBEDDING_DIM), dtype="float32")
        for row_idx, text in enumerate(texts):
            for tok in str(text).lower().split():
                tok_clean = tok.strip(".,:;!?()[]{}")
                if not tok_clean:
                    continue
                digest = hashlib.sha256(tok_clean.encode("utf-8")).digest()
                bucket = int.from_bytes(digest[:2], "big") % embedding_model.EMBEDDING_DIM
                out[row_idx, bucket] += 1.0
            norm = float(np.linalg.norm(out[row_idx]))
            if norm > 0:
                out[row_idx] /= norm
            else:
                out[row_idx, 0] = 1.0
        return out


def _generic_catalog_config(rules: dict | None = None) -> CategoryConfig:
    return CategoryConfig.model_validate(
        {
            "category_id": "generic_items",
            "display_name": "Generic Items",
            "source": {"type": "push"},
            "fields": [
                {
                    "key": "title",
                    "source_column": "Title",
                    "label": "Title",
                    "role": "title",
                    "weight": 6.0,
                    "searchable": True,
                    "semantic": True,
                    "filterable": False,
                    "data_type": "text",
                    "query_filter_mode": "none",
                },
                {
                    "key": "topic",
                    "source_column": "Topic",
                    "label": "Topic",
                    "role": "category",
                    "weight": 4.0,
                    "searchable": True,
                    "semantic": True,
                    "filterable": True,
                    "data_type": "keyword",
                    "query_filter_mode": "preferred",
                    "query_match": "any",
                },
                {
                    "key": "kind",
                    "source_column": "Kind",
                    "label": "Kind",
                    "role": "category",
                    "weight": 2.0,
                    "searchable": True,
                    "semantic": False,
                    "filterable": True,
                    "data_type": "keyword",
                    "query_filter_mode": "preferred",
                    "query_match": "any",
                },
                {
                    "key": "region",
                    "source_column": "Region",
                    "label": "Region",
                    "role": "location",
                    "weight": 3.0,
                    "searchable": True,
                    "semantic": False,
                    "filterable": True,
                    "data_type": "keyword",
                    "query_filter_mode": "preferred",
                    "query_match": "any",
                },
                {
                    "key": "record_class",
                    "source_column": "RecordClass",
                    "label": "Record Class",
                    "role": "category",
                    "weight": 0.0,
                    "searchable": False,
                    "semantic": False,
                    "filterable": True,
                    "data_type": "keyword",
                    "query_filter_mode": "none",
                    "query_match": "any",
                },
                {
                    "key": "price",
                    "source_column": "Price",
                    "label": "Price",
                    "role": "general",
                    "weight": 0.0,
                    "searchable": False,
                    "semantic": False,
                    "filterable": True,
                    "data_type": "number",
                    "query_filter_mode": "none",
                },
                {
                    "key": "summary",
                    "source_column": "Summary",
                    "label": "Summary",
                    "role": "description",
                    "weight": 1.0,
                    "searchable": True,
                    "semantic": True,
                    "filterable": False,
                    "data_type": "text",
                    "query_filter_mode": "none",
                },
            ],
            "rules": rules
            or {
                "lexical_enabled": True,
                "semantic_enabled": True,
                "semantic_min_score": 40.0,
                "semantic_high_confidence_score": 65.0,
                "semantic_candidate_limit": 20,
                "lexical_weight": 0.7,
                "semantic_weight": 0.3,
            },
            "active": True,
            "public_search_enabled": True,
        }
    )


class TestP0P1GenericEngineUpgrades(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_env = dict(os.environ)
        os.environ["SEARCH_PLATFORM_WARMUP_EMBEDDING_MODEL"] = "false"
        platform_db.reset_platform_engine()
        platform_search.clear_all_category_indexes()
        platform_db.set_platform_engine(platform_db.create_in_memory_sqlite_platform_engine())
        self.fake_model = _DeterministicTestModel()
        self._model_patch = patch(
            "app.services.platform_search.get_model",
            return_value=self.fake_model,
        )
        self._model_patch.start()

    def tearDown(self) -> None:
        self._model_patch.stop()
        platform_search.clear_all_category_indexes()
        platform_db.reset_platform_engine()
        os.environ.clear()
        os.environ.update(self._orig_env)

    def _seed(self, config: CategoryConfig, docs: list[dict]) -> None:
        category_store.create_category(config, updated_by="tester")
        category_store.replace_documents(
            config.category_id,
            [SearchDocument.model_validate(d) for d in docs],
            updated_by="tester",
            replace_all=True,
        )

    def test_p0_stopword_stripping_prevents_full_corpus_bm25f_scan(self) -> None:
        cfg = _generic_catalog_config()
        docs = [
            {
                "document_id": f"noise-{i}",
                "title": f"Item {i} in and for a test",
                "fields": {
                    "title": f"Item {i} in and for a test",
                    "topic": "General",
                    "kind": "Standard",
                    "region": "North",
                    "record_class": "alpha",
                    "price": 100 + i,
                    "summary": "A description with in and for the of to",
                },
            }
            for i in range(40)
        ]
        docs.append(
            {
                "document_id": "target-1",
                "title": "Quantum Sensor",
                "fields": {
                    "title": "Quantum Sensor",
                    "topic": "Optics",
                    "kind": "Hardware",
                    "region": "West",
                    "record_class": "alpha",
                    "price": 500,
                    "summary": "Precision optical sensor",
                },
            }
        )
        self._seed(cfg, docs)

        call_count = 0
        real_score = platform_search.score_bm25f

        def _counting_score(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            return real_score(*args, **kwargs)

        with patch("app.services.platform_search.score_bm25f", side_effect=_counting_score):
            res = platform_search.search_category(
                query="find a quantum sensor in and for the west",
                category_id="generic_items",
            )
            self.assertEqual(res["data"][0]["id"], "target-1")
            # Only the single doc matching 'quantum'/'sensor'/'west' should be scored, NOT all 41 docs!
            self.assertEqual(call_count, 1)

            call_count = 0
            zero = platform_search.search_category(
                query="zzznonexistentword",
                category_id="generic_items",
            )
            self.assertEqual(zero["total_count"], 0)
            self.assertEqual(call_count, 0)

            # Synthetic field labels (e.g. "Topic", "Region", "Summary") must NEVER pollute
            # inverted_index and trigger unnecessary BM25F scoring on docs whose values omit them.
            call_count = 0
            label_probe = platform_search.search_category(
                query="summary",
                category_id="generic_items",
            )
            self.assertEqual(label_probe["total_count"], 0)
            self.assertEqual(call_count, 0)

    def test_p0_discrete_matcher_honors_query_filter_mode_none_and_blocks_zero_evidence_hints(
        self,
    ) -> None:
        cfg = _generic_catalog_config()
        docs = [
            {
                "document_id": "d1",
                "title": "Solar Inverter",
                "fields": {
                    "title": "Solar Inverter",
                    "topic": "Clean Energy",
                    "kind": "Direct",
                    "region": "New York",
                    "record_class": "catalog_entry",
                    "price": 250,
                    "summary": "High efficiency inverter",
                },
            },
            {
                "document_id": "d2",
                "title": "Ceramic Tile",
                "fields": {
                    "title": "Ceramic Tile",
                    "topic": "Flooring",
                    "kind": "Direct",
                    "region": "New York",
                    "record_class": "catalog_entry",
                    "price": 120,
                    "summary": "Glazed floor tile",
                },
            },
        ]
        self._seed(cfg, docs)

        # Verify supports_discrete_field_values excludes title, description, number, and query_filter_mode="none"
        fields_by_key = {f.key: f for f in cfg.fields}
        self.assertFalse(query_understanding.supports_discrete_field_values(fields_by_key["title"]))
        self.assertFalse(query_understanding.supports_discrete_field_values(fields_by_key["summary"]))
        self.assertFalse(query_understanding.supports_discrete_field_values(fields_by_key["price"]))
        self.assertFalse(query_understanding.supports_discrete_field_values(fields_by_key["record_class"]))
        self.assertTrue(query_understanding.supports_discrete_field_values(fields_by_key["region"]))
        self.assertTrue(query_understanding.supports_discrete_field_values(fields_by_key["topic"]))

        # Query containing record_class value ("catalog_entry") with query_filter_mode="none":
        # must emit ZERO constraints and return ZERO documents (not admit all catalog_entry docs!)
        res = platform_search.search_category(
            query="unmatchedterm catalog_entry",
            category_id="generic_items",
        )
        self.assertEqual(res["total_count"], 0)
        self.assertNotIn("record_class", res["query_understanding"]["matched_values"])
        self.assertEqual(res["query_understanding"]["constraints"], [])

        # Explicit API filter on record_class (filterable=True, query_filter_mode="none") STILL works
        filtered = platform_search.search_category(
            query="solar",
            category_id="generic_items",
            filters=[{"field": "record_class", "operator": "eq", "value": "catalog_entry"}],
        )
        self.assertEqual([d["id"] for d in filtered["data"]], ["d1"])

        # Pre-compiled matcher recognizes multi-word preferred facet "New York" in O(1) lookup,
        # and preferred hints NEVER admit zero-score docs (e.g. if region were non-searchable).
        ny = platform_search.search_category(
            query="clean energy in new york",
            category_id="generic_items",
        )
        self.assertEqual(ny["query_understanding"]["matched_values"].get("region"), ["New York"])
        self.assertEqual(ny["query_understanding"]["matched_values"].get("topic"), ["Clean Energy"])
        self.assertEqual(ny["data"][0]["id"], "d1")

        # Toggling record_class query_filter_mode="preferred" on warm index works without FAISS rebuild
        cached_before = platform_search._INDEXES["generic_items"]
        cfg_v2 = cfg.model_copy(deep=True)
        for f in cfg_v2.fields:
            if f.key == "record_class":
                f.query_filter_mode = "preferred"
        upd = category_store.update_category(cfg_v2, expected_version=1, updated_by="tester")
        self.assertFalse(upd["index_rebuild_required"])
        platform_search.sync_cached_config_version(
            "generic_items",
            config_version=upd["config_version"],
            index_version=upd["index_version"],
        )
        toggled = platform_search.search_category(
            query="solar catalog_entry",
            category_id="generic_items",
        )
        self.assertIs(platform_search._INDEXES["generic_items"], cached_before)
        self.assertEqual(
            toggled["query_understanding"]["matched_values"].get("record_class"),
            ["catalog_entry"],
        )
        # Even with record_class="preferred", d2 (no lexical/semantic match to "solar") must NOT be admitted!
        self.assertEqual([d["id"] for d in toggled["data"]], ["d1"])

    def test_p0_pretokenized_bm25f_matches_uncached_without_retokenizing_doc_fields(self) -> None:
        cfg = _generic_catalog_config()
        docs = [
            {
                "document_id": "d1",
                "title": "Optical Sensors Array",
                "fields": {
                    "title": "Optical Sensors Array",
                    "topic": "Photonics",
                    "kind": "Hardware",
                    "region": "Austin",
                    "record_class": "alpha",
                    "price": 100,
                    "summary": "Industrial precision sensors for automation",
                },
            },
            {
                "document_id": "d2",
                "title": "Thermal Relay",
                "fields": {
                    "title": "Thermal Relay",
                    "topic": "Electrical",
                    "kind": "Hardware",
                    "region": "Austin",
                    "record_class": "alpha",
                    "price": 50,
                    "summary": "Compact relay unit",
                },
            },
        ]
        stats = ranking_v2.build_corpus_statistics(cfg, docs)
        self.assertEqual(len(stats["doc_field_cache"]), 2)

        # Singular query "sensor" matches plural "Sensors" symmetrically
        cached_score, cached_fields, cached_details = ranking_v2.score_bm25f(
            "optical sensor", cfg, docs[0], stats, doc_position=0
        )
        uncached_stats = {k: v for k, v in stats.items() if k != "doc_field_cache"}
        uncached_score, uncached_fields, uncached_details = ranking_v2.score_bm25f(
            "optical sensor", cfg, docs[0], uncached_stats
        )
        self.assertAlmostEqual(cached_score, uncached_score, places=4)
        self.assertEqual(cached_fields, uncached_fields)
        self.assertEqual(cached_details["matched_terms"], ["optical", "sensor"])
        self.assertTrue(cached_details["primary_field_match"])

        # Verify cached path does NOT re-tokenize document fields (only query tokens are tokenized)
        orig_tokens = ranking_v2.platform_tokens
        tokenized_inputs: list[str] = []

        def _spy_tokens(val):
            tokenized_inputs.append(str(val))
            return orig_tokens(val)

        with patch("app.services.ranking_v2.platform_tokens", side_effect=_spy_tokens):
            ranking_v2.score_bm25f("optical sensor", cfg, docs[0], stats, doc_position=0)
        self.assertTrue(all("Array" not in inp and "automation" not in inp for inp in tokenized_inputs))

    def test_p1_generic_category_rules_cutoffs_core_field_gate_and_fallback_mode(self) -> None:
        # Schema validation bounds
        with self.assertRaises(ValidationError):
            CategoryRules(min_score_cutoff=150.0)
        with self.assertRaises(ValidationError):
            CategoryRules(min_query_term_coverage=1.5)
        with self.assertRaises(ValidationError):
            CategoryRules(relative_score_floor=-0.1)

        cfg = _generic_catalog_config(
            rules={
                "lexical_enabled": True,
                "semantic_enabled": True,
                "semantic_min_score": 40.0,
                "semantic_high_confidence_score": 65.0,
                "semantic_candidate_limit": 20,
                "lexical_weight": 0.75,
                "semantic_weight": 0.25,
                "min_score_cutoff": 5.0,
                "relative_score_floor": 0.45,
                "min_query_term_coverage": 0.5,
                "require_core_field_match": True,
                "semantic_trigger_mode": "fallback",
                "lexical_result_threshold": 2,
            }
        )
        docs = [
            {
                "document_id": "core-match",
                "title": "Modern Wood Table",
                "fields": {
                    "title": "Modern Wood Table",
                    "topic": "Timber Furniture",
                    "kind": "Maker",
                    "region": "Boston",
                    "record_class": "alpha",
                    "price": 300,
                    "summary": "Handcrafted dining table",
                },
            },
            {
                "document_id": "metadata-only",
                "title": "Polymer Extrusions Inc",
                "fields": {
                    "title": "Polymer Extrusions Inc",
                    "topic": "Plastics",
                    "kind": "Maker",
                    "region": "Chicago",
                    "record_class": "alpha",
                    "price": 200,
                    "summary": "Industrial resin moldings",
                },
            },
            {
                "document_id": "desc-only",
                "title": "Generic Widget",
                "fields": {
                    "title": "Generic Widget",
                    "topic": "Hardware",
                    "kind": "Direct",
                    "region": "Denver",
                    "record_class": "alpha",
                    "price": 40,
                    "summary": "Used alongside furniture workshops",
                },
            },
            {
                "document_id": "core-match-2",
                "title": "Oak Furniture Cabinet",
                "fields": {
                    "title": "Oak Furniture Cabinet",
                    "topic": "Timber Furniture",
                    "kind": "Maker",
                    "region": "Seattle",
                    "record_class": "alpha",
                    "price": 450,
                    "summary": "Solid oak storage",
                },
            },
        ]
        self._seed(cfg, docs)

        # 1. Core-field gate blocks metadata-only ("Maker" + "Chicago") and description-only hits
        res = platform_search.search_category(
            query="furniture maker chicago",
            category_id="generic_items",
        )
        returned_ids = [d["id"] for d in res["data"]]
        self.assertIn("core-match", returned_ids)
        self.assertIn("core-match-2", returned_ids)
        self.assertNotIn("metadata-only", returned_ids)
        self.assertNotIn("desc-only", returned_ids)

        # 2. Exact all-concept facet query ("maker chicago") STILL passes via all_concepts_matched
        facet_res = platform_search.search_category(
            query="maker chicago",
            category_id="generic_items",
        )
        self.assertEqual([d["id"] for d in facet_res["data"]], ["metadata-only"])

        # 3. Low-coverage multi-term query (only 1 of 5 concepts matches) rejected by min_query_term_coverage=0.5
        low_cov = platform_search.search_category(
            query="tax audit legal payroll hardware",
            category_id="generic_items",
        )
        self.assertEqual(low_cov["total_count"], 0)

        # 4. High min_score_cutoff prunes weak matches while preserving exact document ID lookup
        strict_cfg = cfg.model_copy(deep=True)
        strict_cfg.rules.min_score_cutoff = 90.0
        category_store.update_category(strict_cfg, expected_version=1, updated_by="tester")
        pruned = platform_search.search_category(
            query="furniture maker chicago",
            category_id="generic_items",
        )
        self.assertEqual(pruned["total_count"], 0)
        exact_id = platform_search.search_category(
            query="core-match",
            category_id="generic_items",
        )
        self.assertEqual([d["id"] for d in exact_id["data"]], ["core-match"])
        self.assertTrue(exact_id["data"][0]["exact_identifier_match"])

        # Restore cutoff for fallback trigger check
        category_store.update_category(cfg, expected_version=2, updated_by="tester")

        # 5. semantic_trigger_mode="fallback": skipped when lexical_order >= threshold (2)
        calls_before = self.fake_model.encode_calls
        fallback_skip = platform_search.search_category(
            query="furniture",
            category_id="generic_items",
        )
        self.assertFalse(fallback_skip["query_plan"]["semantic_triggered"])
        self.assertEqual(self.fake_model.encode_calls, calls_before)

        # Runs semantic when lexical_order < threshold (only 1 lexical hit for "cabinet")
        fallback_run = platform_search.search_category(
            query="cabinet",
            category_id="generic_items",
        )
        self.assertTrue(fallback_run["query_plan"]["semantic_triggered"])
        self.assertEqual(self.fake_model.encode_calls, calls_before + 1)

    def test_p1_semantic_acceptance_removes_90_percent_cliff_and_guards_location_only_overlap(
        self,
    ) -> None:
        cfg = _generic_catalog_config(
            rules={
                "lexical_enabled": True,
                "semantic_enabled": True,
                "semantic_min_score": 40.0,
                "semantic_high_confidence_score": 65.0,
                "semantic_candidate_limit": 20,
                "lexical_weight": 0.7,
                "semantic_weight": 0.3,
            }
        )
        doc_valve = {
            "document_id": "v1",
            "title": "Remote Control Valve",
            "fields": {
                "title": "Remote Control Valve",
                "topic": "Industrial Valves",
                "kind": "Direct",
                "region": "Kolkata",
                "record_class": "alpha",
                "price": 100,
                "summary": "Heavy duty valve",
            },
        }
        doc_city_only = {
            "document_id": "c1",
            "title": "Plastic Bucket",
            "fields": {
                "title": "Plastic Bucket",
                "topic": "Containers",
                "kind": "Direct",
                "region": "Indore",
                "record_class": "alpha",
                "price": 20,
                "summary": "Household bucket",
            },
        }

        # 1. Zero-overlap high-confidence semantic hit (>= 65.0) now PASSES (no 90% cliff!)
        self.assertTrue(
            platform_search._semantic_candidate_is_acceptable(
                68.0, "fluid regulator", cfg, doc_valve
            )
        )
        # 2. Below semantic_min_score (40.0) always REJECTED
        self.assertFalse(
            platform_search._semantic_candidate_is_acceptable(
                38.0, "hydraulic valves", cfg, doc_valve
            )
        )
        # 3. Multi-term partial-vocabulary query ("hydraulic valves"): 1-of-2 content overlap
        # passes when score >= max(40, 65 - 20) = 45.0
        self.assertTrue(
            platform_search._semantic_candidate_is_acceptable(
                48.0, "hydraulic valves", cfg, doc_valve
            )
        )
        # 4. Weak 1-of-2 overlap below 45.0 is still rejected
        self.assertFalse(
            platform_search._semantic_candidate_is_acceptable(
                42.0, "hydraulic valves", cfg, doc_valve
            )
        )
        # 5. Pure location-only overlap ("Indore") on multi-concept query does NOT validate
        # medium-confidence semantic hit for unrelated document
        self.assertFalse(
            platform_search._semantic_candidate_is_acceptable(
                52.0, "wooden bed indore", cfg, doc_city_only
            )
        )


if __name__ == "__main__":
    unittest.main()

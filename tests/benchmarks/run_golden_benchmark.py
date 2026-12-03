"""Generic HTTP golden-query benchmark and privacy visibility verifier.

Engine-agnostic: reads any JSON golden suite (category_id -> queries & privacy rules)
and evaluates the live BONC General Search Platform API without hardcoding any
category names, field names, or domain terms.
"""
from __future__ import annotations

import argparse
import base64
import json
import math
import statistics
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def make_local_superadmin_token(user_row_id: str) -> str:
    header = base64.urlsafe_b64encode(
        json.dumps({"alg": "HS256", "typ": "JWT"}).encode()
    ).decode().rstrip("=")
    payload = base64.urlsafe_b64encode(
        json.dumps({"UserRowId": user_row_id}).encode()
    ).decode().rstrip("=")
    return f"{header}.{payload}.sig"


def http_json(
    method: str,
    url: str,
    *,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 120,
) -> tuple[int, dict[str, Any] | list[Any], float]:
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}, elapsed_ms
    except urllib.error.HTTPError as exc:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = {"raw": raw}
        return exc.code, parsed, elapsed_ms


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = (pct / 100.0) * (len(ordered) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (rank - lo)


def evaluate_suite(
    base_url: str,
    suite: dict[str, Any],
    *,
    auth_token: str,
    warmup: bool = True,
) -> dict[str, Any]:
    admin_headers = {"Authorization": f"Bearer {auth_token}"}
    status, cats_payload, _ = http_json(
        "GET", f"{base_url}/api/admin/platform/categories", headers=admin_headers
    )
    if status != 200:
        raise RuntimeError(f"Failed to fetch categories: HTTP {status} {cats_payload}")
    cats_list = (
        cats_payload.get("items") or cats_payload.get("categories") or []
        if isinstance(cats_payload, dict)
        else cats_payload
    )
    configs_by_id = {c["config"]["category_id"]: c for c in cats_list}

    report: dict[str, Any] = {
        "suite_name": suite.get("suite_name"),
        "base_url": base_url,
        "engines": {},
    }

    session_counter = 0
    for category_id, spec in suite.get("engines", {}).items():
        meta_entry = configs_by_id.get(category_id)
        if not meta_entry:
            raise RuntimeError(f"Category '{category_id}' not found on server")
        cfg = meta_entry["config"]
        public_enabled = bool(cfg.get("public_search_enabled"))
        requested_mode = spec.get("search_mode", "public")
        use_public = requested_mode == "public" and public_enabled

        # Privacy check on configured fields
        public_visible_fields = [
            f["key"] for f in cfg.get("fields", []) if f.get("public_visible")
        ]
        hidden_fields = [
            f["key"] for f in cfg.get("fields", []) if not f.get("public_visible")
        ]
        forbidden = set(spec.get("sensitive_or_internal_fields_forbidden_public", []))
        exposed_forbidden = sorted(set(public_visible_fields) & forbidden)

        # Warmup search so cold index builds are excluded from warm latency metrics
        endpoint = (
            f"{base_url}/api/platform/search"
            if use_public
            else f"{base_url}/api/admin/platform/search"
        )
        if warmup:
            session_counter += 1
            warm_headers = (
                {"Cookie": f"search_session_id=golden_warm_{category_id}_{session_counter}"}
                if use_public
                else admin_headers
            )
            http_json(
                "POST",
                endpoint,
                body={"category": category_id, "query": "test", "page": 1, "page_size": 5},
                headers=warm_headers,
            )

        # Verify hidden-field public filter rejection when public search is enabled
        hidden_filter_checks: list[dict[str, Any]] = []
        if use_public:
            for hidden_key in hidden_fields:
                session_counter += 1
                code, resp, _ = http_json(
                    "POST",
                    f"{base_url}/api/platform/search",
                    body={
                        "category": category_id,
                        "query": "test",
                        "page": 1,
                        "page_size": 5,
                        "filters": [{"field": hidden_key, "operator": "not_null"}],
                    },
                    headers={"Cookie": f"search_session_id=golden_priv_{session_counter}"},
                )
                hidden_filter_checks.append(
                    {"field": hidden_key, "http_status": code, "blocked": code == 400}
                )

        # Execute golden queries
        query_results: list[dict[str, Any]] = []
        latencies_ms: list[float] = []
        observed_public_field_keys: set[str] = set()

        bucket_totals = {
            "exact_title_name": 0,
            "topic_skill_role_location": 0,
            "typo_synonym": 0,
            "negative_ood": 0,
        }
        bucket_passes = dict(bucket_totals)

        for idx, qspec in enumerate(spec.get("queries", []), 1):
            # Rotate public session cookie every 20 queries to stay well below per-session rate limits
            if use_public:
                if (idx - 1) % 20 == 0:
                    session_counter += 1
                req_headers = {
                    "Cookie": f"search_session_id=golden_run_{category_id}_{session_counter}"
                }
            else:
                req_headers = admin_headers

            code, payload, elapsed_ms = http_json(
                "POST",
                endpoint,
                body={
                    "category": category_id,
                    "query": qspec["query"],
                    "page": 1,
                    "page_size": 10,
                },
                headers=req_headers,
            )
            if code != 200:
                raise RuntimeError(
                    f"Query {qspec['id']} ({qspec['query']!r}) failed: HTTP {code} {payload}"
                )

            latencies_ms.append(elapsed_ms)
            items = payload.get("data") or payload.get("results") or []
            total_count = int(payload.get("total_count", len(items)))
            if use_public:
                for it in items:
                    observed_public_field_keys.update((it.get("fields") or {}).keys())

            returned_ids = [str(it.get("id") or it.get("document_id")) for it in items]
            top_preview = [
                {
                    "id": str(it.get("id") or it.get("document_id")),
                    "title": it.get("title"),
                    "score": it.get("score"),
                    "lexical_score": it.get("lexical_score"),
                    "semantic_score": it.get("semantic_score"),
                    "matched_fields": it.get("matched_fields"),
                }
                for it in items[:5]
            ]

            bucket = qspec["bucket"]
            bucket_totals[bucket] = bucket_totals.get(bucket, 0) + 1
            passed = False
            detail = ""

            if bucket == "exact_title_name":
                expected = qspec["expected_top1_id"]
                passed = bool(returned_ids) and returned_ids[0] == expected
                rank = (returned_ids.index(expected) + 1) if expected in returned_ids else None
                detail = f"expected_top1={expected[:8]} rank={rank}"
            elif bucket in {"topic_skill_role_location", "typo_synonym"}:
                expected_set = set(qspec.get("expected_any_ids", []))
                top_k = int(qspec.get("top_k", 5))
                hits_in_topk = [doc_id for doc_id in returned_ids[:top_k] if doc_id in expected_set]
                passed = len(hits_in_topk) > 0
                detail = f"hits_in_top{top_k}={len(hits_in_topk)} total={total_count}"
            elif bucket == "negative_ood":
                passed = total_count == 0
                detail = f"total_count={total_count}"

            if passed:
                bucket_passes[bucket] = bucket_passes.get(bucket, 0) + 1

            query_results.append(
                {
                    "id": qspec["id"],
                    "bucket": bucket,
                    "query": qspec["query"],
                    "passed": passed,
                    "total_count": total_count,
                    "latency_ms": round(elapsed_ms, 2),
                    "detail": detail,
                    "corrected_query": payload.get("corrected_query"),
                    "lexical_candidates": (payload.get("query_plan") or {}).get("lexical_candidates"),
                    "semantic_candidates_kept": (payload.get("query_plan") or {}).get("semantic_candidates_kept"),
                    "top5": top_preview,
                }
            )

        leaked_in_live_payload = sorted(observed_public_field_keys & (forbidden | set(hidden_fields)))

        report["engines"][category_id] = {
            "config_version": meta_entry.get("config_version"),
            "index_version": meta_entry.get("index_version"),
            "document_count": meta_entry.get("document_count"),
            "public_search_enabled": public_enabled,
            "endpoint_used": endpoint,
            "privacy": {
                "public_visible_fields": public_visible_fields,
                "hidden_fields": hidden_fields,
                "exposed_forbidden_fields": exposed_forbidden,
                "observed_public_payload_fields": sorted(observed_public_field_keys),
                "leaked_in_live_payload": leaked_in_live_payload,
                "hidden_filter_checks": hidden_filter_checks,
                "passed": (
                    len(exposed_forbidden) == 0
                    and len(leaked_in_live_payload) == 0
                    and all(c["blocked"] for c in hidden_filter_checks)
                ),
            },
            "metrics": {
                "exact_top1_hits": bucket_passes["exact_title_name"],
                "exact_top1_total": bucket_totals["exact_title_name"],
                "topic_hits": bucket_passes["topic_skill_role_location"],
                "topic_total": bucket_totals["topic_skill_role_location"],
                "typo_hits": bucket_passes["typo_synonym"],
                "typo_total": bucket_totals["typo_synonym"],
                "topic_plus_typo_hits": (
                    bucket_passes["topic_skill_role_location"] + bucket_passes["typo_synonym"]
                ),
                "topic_plus_typo_total": (
                    bucket_totals["topic_skill_role_location"] + bucket_totals["typo_synonym"]
                ),
                "negative_rejected": bucket_passes["negative_ood"],
                "negative_total": bucket_totals["negative_ood"],
                "latency_p50_ms": round(statistics.median(latencies_ms), 2) if latencies_ms else 0.0,
                "latency_p95_ms": round(percentile(latencies_ms, 95), 2) if latencies_ms else 0.0,
                "latency_max_ms": round(max(latencies_ms), 2) if latencies_ms else 0.0,
            },
            "failures": [r for r in query_results if not r["passed"]],
            "queries": query_results,
        }

    return report


def print_summary(report: dict[str, Any]) -> None:
    print(f"=== GOLDEN BENCHMARK SUMMARY ({report['suite_name']}) ===")
    header = (
        f"{'Engine':12s} {'Cfg/Idx':8s} {'Exact#1':9s} {'Topic+Typo':12s} "
        f"{'NegRej':8s} {'p50(ms)':8s} {'p95(ms)':8s} {'Privacy':8s}"
    )
    print(header)
    print("-" * len(header))
    for cid, er in report["engines"].items():
        m = er["metrics"]
        ver = f"v{er['config_version']}/i{er['index_version']}"
        ex = f"{m['exact_top1_hits']}/{m['exact_top1_total']}"
        tt = f"{m['topic_plus_typo_hits']}/{m['topic_plus_typo_total']} ({m['topic_hits']}/{m['topic_total']}+{m['typo_hits']}/{m['typo_total']})"
        ng = f"{m['negative_rejected']}/{m['negative_total']}"
        priv = "PASS" if er["privacy"]["passed"] else f"FAIL({len(er['privacy']['exposed_forbidden_fields'])})"
        print(
            f"{cid:12s} {ver:8s} {ex:9s} {tt:12s} {ng:8s} "
            f"{m['latency_p50_ms']:8.2f} {m['latency_p95_ms']:8.2f} {priv:8s}"
        )
        if er["privacy"]["exposed_forbidden_fields"]:
            print(f"  [PRIVACY FAIL] {cid} exposes forbidden public_visible fields: {er['privacy']['exposed_forbidden_fields']}")
        if er["failures"]:
            print(f"  [FAILURES] {cid} ({len(er['failures'])}):")
            for fl in er["failures"]:
                top1 = fl["top5"][0] if fl["top5"] else None
                top1_s = (
                    f"{top1['id'][:8]} {str(top1['title'])[:42]!r} "
                    f"(score={top1['score']}, lex={top1['lexical_score']}, sem={top1['semantic_score']}, mf={top1['matched_fields']})"
                    if top1
                    else "NONE"
                )
                print(f"    - {fl['id']} [{fl['bucket']}] q={fl['query']!r} -> {fl['detail']} | corr={fl.get('corrected_query')!r} | top1={top1_s}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run BONC golden query benchmark.")
    parser.add_argument(
        "--suite",
        default=str(Path(__file__).with_name("compact_engines_golden_queries.json")),
        help="Path to golden query JSON suite",
    )
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="API base URL")
    parser.add_argument(
        "--user-row-id",
        default="22222222-aaaa-4bbb-8ccc-000000000002",
        help="Local auth stub SuperAdmin UserRowId",
    )
    parser.add_argument("--output", default=None, help="Optional JSON report output path")
    parser.add_argument("--no-warmup", action="store_true", help="Skip warmup search")
    args = parser.parse_args()

    suite = json.loads(Path(args.suite).read_text(encoding="utf-8"))
    token = make_local_superadmin_token(args.user_row_id)
    report = evaluate_suite(args.base_url.rstrip("/"), suite, auth_token=token, warmup=not args.no_warmup)
    print_summary(report)
    if args.output:
        Path(args.output).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nSaved full JSON report to {args.output}")


if __name__ == "__main__":
    main()

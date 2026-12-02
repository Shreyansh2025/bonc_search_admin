"""Lightweight, thread-safe in-process sliding-window rate limiter for public search.

Designed for single-worker (``WEB_CONCURRENCY=1``) deployments without external
dependencies. Caps tracked keys to keep memory bounded under high-cardinality
client floods.
"""
from __future__ import annotations

import math
import threading
import time
from collections import deque
from typing import Any

from app.config import should_trust_proxy_rate_limit_headers

MAX_TRACKED_RATE_LIMIT_KEYS = 10000


class SlidingWindowRateLimiter:
    """Thread-safe sliding-window rate limiter keyed by client identity."""

    def __init__(self, *, max_keys: int = MAX_TRACKED_RATE_LIMIT_KEYS) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}
        self._max_keys = max(100, int(max_keys))

    def _evict_stale_locked(self, cutoff: float) -> None:
        stale_keys = [
            key
            for key, timestamps in self._buckets.items()
            if not timestamps or timestamps[-1] <= cutoff
        ]
        for key in stale_keys:
            self._buckets.pop(key, None)

        if len(self._buckets) >= self._max_keys:
            oldest_keys = sorted(
                self._buckets.keys(),
                key=lambda k: self._buckets[k][-1] if self._buckets[k] else 0.0,
            )
            overflow = len(self._buckets) - self._max_keys + 1
            for key in oldest_keys[:overflow]:
                self._buckets.pop(key, None)

    def check(
        self,
        key: str,
        *,
        max_requests: int,
        window_seconds: int,
        now: float | None = None,
    ) -> tuple[bool, int]:
        """Record a request if within limit. Returns ``(allowed, retry_after_seconds)``."""
        limit = max(1, int(max_requests))
        window = max(1, int(window_seconds))
        current = time.monotonic() if now is None else float(now)
        cutoff = current - window

        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                if len(self._buckets) >= self._max_keys:
                    self._evict_stale_locked(cutoff)
                bucket = deque()
                self._buckets[key] = bucket

            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= limit:
                retry_after = max(1, int(math.ceil(bucket[0] + window - current)))
                return False, retry_after

            bucket.append(current)
            return True, 0

    def reset(self) -> None:
        """Clear all tracked rate-limit buckets (useful for tests)."""
        with self._lock:
            self._buckets.clear()


public_search_rate_limiter = SlidingWindowRateLimiter()


def reset_public_search_rate_limiter() -> None:
    """Clear the singleton public search rate limiter state."""
    public_search_rate_limiter.reset()


def resolve_public_rate_limit_key(
    request: Any | None,
    *,
    authenticated_user_id: str | None = None,
    session_id_hash: str | None = None,
) -> str:
    """Derive a stable per-client key preferring verified user -> session hash -> IP."""
    if authenticated_user_id:
        return f"user:{authenticated_user_id}"
    if session_id_hash:
        return f"session:{session_id_hash}"

    client_ip = ""
    if request is not None:
        if should_trust_proxy_rate_limit_headers():
            headers = getattr(request, "headers", None)
            if headers is not None:
                forwarded_for = headers.get("x-forwarded-for") or ""
                if forwarded_for.strip():
                    client_ip = forwarded_for.split(",")[0].strip()
                else:
                    real_ip = headers.get("x-real-ip") or ""
                    if real_ip.strip():
                        client_ip = real_ip.strip()
        if not client_ip:
            client = getattr(request, "client", None)
            host = getattr(client, "host", None)
            if isinstance(host, str) and host.strip():
                client_ip = host.strip()

    return f"ip:{client_ip or 'unknown'}"

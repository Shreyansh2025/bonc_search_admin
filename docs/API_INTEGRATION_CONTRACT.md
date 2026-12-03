# BONC General Search Platform & Search Admin — API Integration Contract

Base URL (local default): `http://127.0.0.1:8000` (proxied from frontend via `/admin-api`).

## 1. Health Probes (Unauthenticated)

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health/live` | Process liveness (`{"status": "ok", "service": "search-admin-platform"}`) |
| `GET` | `/health/ready` | Checks `authProvider` (BONC config), `platformDatabase` (`SELECT 1`), `embeddingModel` state, and reports optional `productionObservability` (`disabled`/`enabled`; never blocks readiness) |

## 2. Admin Authentication (`/api/admin/auth/*`)

BONC JWT verification via `GET /api/userService/getUserDetail` is the sole supported Search Admin user authentication method. Local login (`/login`) and local logout (`/logout`) endpoints do not exist.

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/api/admin/auth/session` | `Authorization: Bearer <BONC AuthToken>` | Verifies the caller's BONC token against BONC `.NET` `getUserDetail`, enforces `Admin`/`SuperAdmin` roles, and returns verified `user_id`, `actor`, `username`, `roles`, and `permissions` (`Cache-Control: no-store`) |

## 3. Public General Search Platform Routes (`/api/platform/*`)

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/api/platform/categories` | Public | Lists active categories with `public_search_enabled=true` |
| `POST` | `/api/platform/search` | Public | Executes hybrid BM25F + FAISS search on active public categories (403 on private categories); filters returned item `fields` (and query-understanding/plan matched values/constraints) to mapped fields with `public_visible=true`; enforces per-client sliding-window rate limiting (`HTTP 429` with `Retry-After` header); persists `searchai.SearchLogs` (`surface="public"`, including rate-limited `429` attempts as `outcome="client_error"`) |

Public search safety controls:
- **Public field allow-list (`SearchFieldConfig.public_visible`)**: Optional boolean defaulting to `true` for backwards compatibility. Setting `public_visible=false` hides that field on `POST /api/platform/search` while keeping it visible on `POST /api/admin/platform/search` and `POST /api/admin/platform/categories/{category_id}/preview-search`. Toggling `public_visible` is a query-time config update and does not rebuild the FAISS index.
- **Rate limiting (`POST /api/platform/search`)**: Thread-safe in-process sliding-window limiter keyed by trusted user ID, session hash, or client IP. Configurable via `PUBLIC_SEARCH_RATE_LIMIT_ENABLED` (default `true`), `PUBLIC_SEARCH_RATE_LIMIT_REQUESTS` (default `60`), `PUBLIC_SEARCH_RATE_LIMIT_WINDOW_SECONDS` (default `60`), and `PUBLIC_SEARCH_TRUST_PROXY_HEADERS` (default `false`). Exceeded requests return HTTP `429` with `Retry-After` and are still logged to `searchai.SearchLogs` (`search_surface="public"`, `outcome="client_error"`, `error_code="http_429_rate_limited"`).

## 4. Admin General Search Platform Routes (`/api/admin/platform/*`)

All endpoints enforce BONC Admin Bearer token authentication (`Authorization: Bearer <AuthToken>`) and explicit capability checks via `app.services.admin_auth`.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/admin/platform/search` | Admin-authenticated Generic Search Engine Testing & offline evaluation (supports private categories; persists `surface="admin"` in `SearchLogs`) |
| `GET` | `/api/admin/platform/sources` | Lists configured `SEARCH_SOURCE_*` profile IDs (zero secrets returned) |
| `GET` | `/api/admin/platform/sources/{profile_id}/schema` | Discovers SQL Server schemas, tables, views, PKs, and FKs |
| `GET` | `/api/admin/platform/sources/{profile_id}/mapping-suggestions` | Suggests field/ID mappings while excluding sensitive/PII columns |
| `POST` | `/api/admin/platform/sources/{profile_id}/join-view-preview` | Generates reviewable many-to-one SQL view script (`execution_performed: false`) |
| `POST` | `/api/admin/platform/sources/{profile_id}/validate` | Checks row counts, NULL/blank/duplicate document IDs, and `max_records` |
| `GET` | `/api/admin/platform/categories` | Lists all categories with document counts & version metadata |
| `POST` | `/api/admin/platform/categories` | Creates category and v1 history row (HTTP 201; 409 on duplicate) |
| `PUT` | `/api/admin/platform/categories/{category_id}` | Updates category with optimistic `expected_version` check; bumps `IndexVersion` and invalidates cache only when index-affecting source/field schema changes |
| `POST` | `/api/admin/platform/categories/{category_id}/rollback` | Atomically restores historical version as a new version with `RolledBackFromVersion` provenance; invalidates cache only if index structure differs |
| `POST` | `/api/admin/platform/categories/{category_id}/preview-search` | Dry-run search against an unsaved `draft_config` using existing indexed documents (`admin:search:execute`; never mutates live config, versions, `_INDEXES`, or KPIs) |
| `GET` | `/api/admin/platform/categories/{category_id}/history` | Lists immutable configuration version history |
| `POST` | `/api/admin/platform/categories/{category_id}/ingest` | Push-ingests validated documents (upsert or `replace_all`) and invalidates cache |
| `POST` | `/api/admin/platform/categories/{category_id}/sync` | Runs server-side ID preflight, syncs SQL Server source, and invalidates cache |
| `GET` | `/api/admin/platform/categories/{category_id}/feedback` | Read-only historical relevance judgments for one category (`searchai.SearchFeedback`) |
| `POST` | `/api/admin/platform/categories/{category_id}/test-feedback` | Upserts an admin/tester relevance rating and note for one engine test result (`admin:search:execute`; stored in `searchai.SearchTestFeedback`, isolated from KPIs and does not mutate versions or index cache) |
| `GET` | `/api/admin/platform/categories/{category_id}/test-feedback` | Lists saved admin/tester relevance ratings, notes, and summary counts for one category (`admin:analytics:read`) |

## 5. Admin Observability & Analytics Routes (`/api/admin/platform/*`)

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/admin/platform/system-health` | Live API, platform DB, embedding model, category index cache, 24h 5xx telemetry, and optional read-only production snapshot |
| `GET` | `/api/admin/platform/search-logs` | Filtered, paginated persistent `SearchLogs` + summary aggregates |
| `GET` | `/api/admin/platform/search-logs/users` | Per-authenticated-user search attempt breakdown |
| `GET` | `/api/admin/platform/metrics/kpis` | Search KPIs, API 4xx/5xx failure monitoring, and feedback summary. Excludes `surface="admin"` test searches from Search KPIs by default (`surface="public"`); pass `include_admin=true` or `surface=public\|admin\|all` to change scope. `searchai.SearchTestFeedback` is excluded from both KPI and relevance metrics |
| `GET` | `/api/admin/platform/metrics/api-failures` | API request volume, 4xx vs 5xx separation, failure-prone endpoints |
| `GET` | `/api/admin/platform/metrics/relevance` | Read-only feedback-derived relevance & negative-feedback metrics |

## 6. Optional Read-Only Production Observability (`/api/admin/production/*`)

Disabled by default (`PRODUCTION_OBSERVABILITY_ENABLED=false`). Strictly GET-only; uses separate `PRODUCTION_SEARCH_*` backend credentials; never executes writes; unconditionally strips BrochureIQ `localProducts`.

| Method | Path | Upstream Target (`origin/main`) |
|---|---|---|
| `GET` | `/api/admin/production/health` | `GET /api/healthz` |
| `GET` | `/api/admin/production/index-status` | `GET /api/debug/index-status` (filtered to `b2bCompanies`, `b2bProducts`) |

## 7. Explicitly Removed / Excluded Endpoints

- `POST /api/admin/auth/login`, `POST /api/admin/auth/logout` — Retired (BONC JWT is the sole auth mechanism).
- `GET/PUT /api/admin/search-settings`, `GET /api/admin/search-settings/history` — Retired (Decision #1).
- `POST /api/admin/platform/categories/{category_id}/feedback` — Removed (Decision #2).
- `POST /api/search` — Legacy B2B Product & Company Search remains owned by original production (`origin/main`).

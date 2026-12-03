# BONC Search Admin & General Search Platform — Technical Context (`CONTEXT.md`)

Last updated: 2026-12-02  
Repository: `D:\Study\Internships\Costipro\Project\BONC_Search_Admin`  
Active branch: `feat/bonc-only-auth`  
Status: **Independent FastAPI backend + React/Vite Admin Console ready; `products_and_companies` configured and synced locally (`2,914` documents)**

---

## 1. Purpose & Service Boundary

`BONC_Search_Admin` (`bonc_search_admin`) is the standalone FastAPI backend and React/Vite Admin Console owning the **General Search Platform** engine, engine configuration & version history/rollback, SQL source discovery/sync, push document ingestion, search observability/KPIs, engine testing, and public search endpoints for BONC Network.

**Strict scope boundary:**
- **Independent General Search Platform.** Zero runtime dependency on the legacy split Search AI microservice (`bonc-search-ai`, port `8002`) and zero BrochureIQ code or dependencies (`PyMuPDF`, `pytesseract`, `Pillow`, `rembg`, `onnxruntime`, `openpyxl`, `python-multipart`).
- **Dedicated Platform SQL Schema Ownership.** `backend/app/db/platform_db.py` exclusively owns the **seven `searchai.*` tables** defined in `backend/sql/general_search_platform_schema.sql`:
  1. `searchai.SearchCategories` (engine configs, `ConfigVersion`, `IndexVersion`, active/public state)
  2. `searchai.SearchCategoryHistory` (immutable version history + `RolledBackFromVersion` provenance)
  3. `searchai.SearchDocuments` (normalized searchable documents for SQL-synced and push categories)
  4. `searchai.SearchFeedback` (read-only historical relevance analytics)
  5. `searchai.SearchLogs` (persistent `public` and `admin` search execution logs)
  6. `searchai.ApiRequestLogs` (API latency and HTTP 4xx/5xx failure telemetry)
  7. `searchai.SearchTestFeedback` (admin/tester engine-testing ratings & notes, isolated from KPIs and versions)
- **BONC JWT Authentication Only.** All Admin routes authenticate statelessly via BONC's `.NET` `GET /api/userService/getUserDetail` (`BONC_AUTH_VERIFY_URL`), verifying matching `UserRowId`, active status, and `BONC_AUTH_ADMIN_ROLES` (`Admin,SuperAdmin`). Fails closed (`503`) if unconfigured; zero local user accounts, cookies, CSRF flows, or static auth bypasses.
- **Public Search Safety Controls.** Public endpoints (`/api/platform/*`) enforce `public_search_enabled=true` per category, filter returned document fields and query-plan metadata strictly to `public_visible=true` fields (blocking explicit filters on `public_visible=false` fields with HTTP `400`), and apply per-client in-process sliding-window rate limiting (HTTP `429` with `Retry-After`).
- **Optional Read-Only Production Observability.** `ProductionSearchClient` (`PRODUCTION_OBSERVABILITY_ENABLED=false` by default) is strictly `GET`-only with separate credentials and unconditionally strips BrochureIQ `localProducts`.
- **Stage 2 Exclusions.** Legacy Catalog Thresholds (`searchai.SearchAISettings`), legacy `POST /api/search`, and inline production feedback writes (`POST /api/admin/platform/categories/{id}/feedback`) are excluded.

---

## 2. Key Modules & Runtime Architecture

### Backend (`backend/`, Python 3.11+, FastAPI)

| Path | Role |
|---|---|
| `backend/app/main.py` | ASGI entrypoint (`app.main:app`). Lifespan validates BONC auth config, initializes the `searchai.*` SQLAlchemy engine, warms `SentenceTransformer("all-MiniLM-L6-v2")` (when enabled), configures strict CORS, request-ID & API telemetry middleware, and mounts health, auth, public, admin, and observability routers. |
| `backend/gunicorn.conf.py` | Production Gunicorn config (`UvicornWorker`, `WEB_CONCURRENCY=1`, `GUNICORN_TIMEOUT=120`) so per-category in-memory FAISS caches remain consistent. |
| `backend/app/config.py` | Loads `backend/.env` (`override=False`) and resolves `APP_ENV`, `PORT` (default `8000`), CORS origins, `BONC_AUTH_*`, `SEARCH_PLATFORM_SQL_*`, public rate-limit settings, and optional `PRODUCTION_*` settings. |
| `backend/app/schemas/platform.py` | Strict Pydantic v2 (`extra="forbid"`) schemas: `CategoryConfig` (up to 30 `SearchFieldConfig`, 100 disjoint `SearchSynonymGroup`, 50 `SearchTermBoostRule`), `SQLServerSourceConfig` / `PushSourceConfig`, `SearchDocument`, `IngestRequest` (up to 5,000 docs/batch), `PlatformSearchRequest`, `PlatformDraftPreviewRequest`, `SearchQueryFilter`, and `TestFeedback*`. |
| `backend/app/services/platform_search.py` | Per-category versioned hybrid retrieval: weighted multi-field FAISS `IndexFlatIP` (`all-MiniLM-L6-v2`, 384-d) + BM25F + Reciprocal Rank Fusion (`ranking_v2.py`), query understanding & synonym expansion (`query_understanding.py`), deterministic term boosts, public field allow-list enforcement (`public_visible`), and non-mutating draft preview search. |
| `backend/app/services/ranking_v2.py` | Schema-driven BM25F (`k1=1.2`, `b=0.75`) with role multipliers (`title: 2.6`, `skill: 2.2`, `category: 1.45`, `location: 1.25`, `description: 1.0`, `general: 1.0`) and quality-modulated RRF (`k=60`). |
| `backend/app/services/query_understanding.py` | Category-local field alias detection (strips matched aliases from `lexical_query`), discrete value extraction (`preferred` ranking hints vs `required` hard filters), and synonym expansion. |
| `backend/app/services/platform_common.py` | HTML tag/entity stripping, technical token preservation (`C`, `C++`, `C#`), conservative plural variants, inverted index, and English-dictionary-protected spell correction (`pyspellchecker`). |
| `backend/app/services/source_sync.py` | Server-side `SEARCH_SOURCE_*` profile listing, SQL Server schema/FK discovery, sensitive-column filtering, mapping suggestions, non-executing join-view SQL preview, document-ID preflight validation, and full SQL table/view sync. |
| `backend/app/services/bonc_auth.py` / `bonc_auth_adapter.py` / `admin_auth.py` | Strict Bearer extraction, untrusted `UserRowId` decode, authoritative `.NET` `getUserDetail` verification, SHA-256 success-only TTL cache (`BONC_AUTH_CACHE_SECONDS`), and fine-grained Admin RBAC permissions. |
| `backend/app/repositories/category_store.py` / `observability_store.py` | T-SQL (`mssql`) and SQLite (`sqlite` for unit tests) persistence for `searchai.*` tables, optimistic concurrency (`expected_version`), selective `IndexVersion` bumping, atomic rollback, and search/API telemetry. |
| `backend/app/routes/admin/platform.py` / `observability.py` / `production.py` | Admin-protected management, sync/ingest, preview, testing, rollback, test-feedback, system-health, logs, and KPI routes. |
| `backend/app/routes/engines/public.py` | Public category listing and rate-limited, `public_visible`-filtered search endpoints. |

### Frontend (`frontend/`, React 19.1, Vite 7.3, TypeScript 5.9)
- In-memory BONC Bearer AuthToken gate (`frontend/src/lib/bonc-auth.ts` — never stored in `localStorage`, `sessionStorage`, or cookies).
- Panels: **System Health & Analytics** (`system-health-panel.tsx`), **Search Logs & Per-User Activity** (`search-logs-panel.tsx`), **Data Sources & Engine Configuration / Generic Search Engine Testing / Draft Preview / Version Diff & Rollback / Tester Feedback** (`platform-panel.tsx`, `platform-search-results.tsx`).
- Dev server runs on `http://127.0.0.1:5175/` (preview `4175`), proxying `/admin-api` -> `http://127.0.0.1:8000` (configured in `frontend/.env.local`). Production bundle serves under `/search-admin/`.

---

## 3. Exposed API Routes

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/health/live` | Public | Liveness probe (`{"status": "ok", "service": "search-admin-platform"}`). |
| `GET` | `/health/ready` | Public | Readiness probe (BONC auth config, platform SQL DB `SELECT 1`, embedding model). |
| `GET` | `/api/admin/auth/session` | BONC Admin Bearer | Verifies token via `getUserDetail` and returns `user_id`, `actor`, `roles`, `permissions`. |
| `GET` | `/api/platform/categories` | Public | Active categories with `public_search_enabled=true`. |
| `POST` | `/api/platform/search` | Public (rate-limited) | Public hybrid search; strips `public_visible=false` fields and blocks filters on them (`400`). |
| `GET` / `POST` | `/api/admin/platform/categories` | BONC Admin Bearer | List categories (with document counts) / create engine (`201`, records v1 history). |
| `PUT` | `/api/admin/platform/categories/{id}` | BONC Admin Bearer | Optimistic-concurrency update (`expected_version`); selective cache invalidation. |
| `GET` / `POST` | `/api/admin/platform/categories/{id}/history`, `.../rollback` | BONC Admin Bearer | Immutable config history and atomic rollback to historical version. |
| `POST` | `/api/admin/platform/categories/{id}/ingest` | BONC Admin Bearer | Push-ingest up to 5,000 validated `SearchDocument`s (`replace_all` or upsert), bumps `IndexVersion`, invalidates index cache. |
| `POST` | `/api/admin/platform/categories/{id}/sync` | BONC Admin Bearer | Preflight-validate and sync a single SQL Server table/view via `SEARCH_SOURCE_*`. |
| `POST` | `/api/admin/platform/search` | BONC Admin Bearer | Admin engine testing across public or private engines (shows all fields, logs `surface="admin"`). |
| `POST` | `/api/admin/platform/categories/{id}/preview-search` | BONC Admin Bearer | Non-mutating dry-run search against unsaved `draft_config`. |
| `GET` / `POST` | `/api/admin/platform/categories/{id}/test-feedback` | BONC Admin Bearer | List / upsert admin tester relevance ratings & notes (`searchai.SearchTestFeedback`). |
| `GET` | `/api/admin/platform/sources*` | BONC Admin Bearer | List `SEARCH_SOURCE_*` profiles, discover schemas/FKs, suggest mappings, preview join views, validate IDs. |
| `GET` | `/api/admin/platform/system-health`, `search-logs*`, `metrics/*` | BONC Admin Bearer | System health, persistent search logs, KPIs (`surface="public"` by default), API 4xx/5xx telemetry, and read-only relevance feedback. |

---

## 4. Local Runtime Setup & Environment Variables

### Local Development Topology

| Component | Local URL / Target | Notes |
|---|---|---|
| **Backend API** | `http://127.0.0.1:8000` *(target VPS port: `127.0.0.1:8004`)* | `uvicorn app.main:app --host 127.0.0.1 --port 8000` (loaded from `backend/.env`). |
| **Admin UI (Vite)** | `http://127.0.0.1:5175/` *(preview `4175`)* | Proxies `/admin-api` -> `http://127.0.0.1:8000` (`frontend/.env.local`). |
| **Local BONC Auth Stub** | `http://127.0.0.1:8099/api/userService/getUserDetail` | Local dev verification stub accepting SuperAdmin JWT (`UserRowId: "22222222-aaaa-4bbb-8ccc-000000000002"`). |
| **Local SQL Server DB** | `localhost\SQLEXPRESS` -> `BONC_Search_Platform_Dev` | Cloned local dev database containing both legacy `dbo.*` BONC tables and the seven `searchai.*` tables (`ODBC Driver 17 for SQL Server`, Windows Trusted Connection). |

### Environment Variables (`backend/.env`, names only)

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `APP_ENV` | Yes | `local` | `local` (enables Swagger `/docs` & local CORS), `staging`, or `production`. |
| `PORT` | No | `8000` | Backend loopback port (`8000` locally; `8004` on shared VPS). |
| `ALLOWED_ORIGINS` | Staging/Prod | Local `5175`/`4175` | Explicit comma-separated CORS origins (wildcards rejected). |
| `BONC_AUTH_VERIFY_URL` | Yes | *(unset -> `503`)* | BONC `.NET` `getUserDetail` URL (HTTPS required outside localhost). |
| `BONC_AUTH_ADMIN_ROLES` | No | `Admin,SuperAdmin` | Comma-separated authorized BONC admin role names. |
| `BONC_AUTH_CACHE_SECONDS` | No | `60` (`0` locally) | SHA-256 success-only token cache TTL (`0` checks every request). |
| `BONC_AUTH_TIMEOUT` | No | `5` | HTTP timeout (seconds) for `getUserDetail` calls. |
| `SEARCH_PLATFORM_SQL_ODBC_CONNECT_<ENV>` | Yes | — | ODBC connection string for `searchai.*` platform tables (fallback: `SEARCH_PLATFORM_SQL_CONNECTION_STRING_<ENV>`). |
| `SEARCH_PLATFORM_WARMUP_EMBEDDING_MODEL` | No | `true` | Background warmup of `all-MiniLM-L6-v2` on startup. |
| `SEARCH_SOURCE_<PROFILE>` | Optional | — | Read-only SQL Server source profiles for `/api/admin/platform/sources*` and `/sync`. *(None configured in local `backend/.env` currently.)* |
| `PUBLIC_SEARCH_RATE_LIMIT_*` | No | `true` / `60` req / `60`s | In-process sliding-window rate limiter on `POST /api/platform/search`. |
| `PRODUCTION_OBSERVABILITY_ENABLED` | No | `false` | Enables optional read-only `/api/admin/production/*` client (`PRODUCTION_SEARCH_*`). |

---

## 5. Configured Engine: `products_and_companies`

Mirrors the production Products & Companies hybrid search pipeline extracted (read-only) from `bonc-search-ai` (`b2b_search.py`, `b2b_product_search.py`, `search_common.py`, `settings.py`, and `routes/search.py`).

### Engine Status & Initial Sync (Local `BONC_Search_Platform_Dev`)

| Property | Value |
|---|---|
| `category_id` | `products_and_companies` |
| `display_name` | `Products & Companies` |
| `status` / `active` / `public_search_enabled` | `active` / `true` / `true` |
| `config_version` / `index_version` | `1` / `1` |
| `updated_by` | `22222222-aaaa-4bbb-8ccc-000000000002` (local SuperAdmin) |
| `source` | `{"type": "push"}` (ingested via `POST /api/admin/platform/categories/products_and_companies/ingest` with `replace_all: true`) |
| **Synced Documents (`searchai.SearchDocuments`)** | **`2,914` total** (**`314`** Verified Companies + **`2,600`** Published Products from Verified Companies) |
| Document ID Format | `company:<BusinessId>` and `product:<ProductsAndServicesId>` (guaranteed collision-free across entities) |

> **Why `source: {"type": "push"}` + `/ingest`:** `SQLServerSourceConfig` syncs a single SQL table or view via a server-side `SEARCH_SOURCE_*` profile. Because `products_and_companies` unifies two distinct entity tables (`dbo.Company` + `dbo.ProductsAndServices`) across 8 joined lookup/media tables with no pre-existing unified SQL view — and no `SEARCH_SOURCE_*` profile is configured on the local FastAPI server — documents were extracted read-only using the exact `bonc-search-ai` SQL queries and ingested atomically through the Admin API. (If a unified `searchai.vw_Search_ProductsAndCompanies` view and `SEARCH_SOURCE_*` profile are provisioned later, the engine can switch to `type: "sqlserver"` cleanly.)

### Source SQL Tables, Joins & Filters (Extracted from `bonc-search-ai`)

1. **Verified Companies (`dbo.Company c`, PK `BusinessId` — `314` rows locally):**
   - Filter: `ISNULL(c.IsDeleted, 0) = 0 AND c.Status = 'Verified'`
   - Joins:
     - `LEFT JOIN dbo.Industry i ON i.IndustryId = c.IndustryId AND i.IsActive = 1 AND ISNULL(i.IsDeleted, 0) = 0`
     - `LEFT JOIN dbo.Category cat ON cat.CategoryId = c.CategoryId AND cat.IsActive = 1 AND ISNULL(cat.IsDeleted, 0) = 0`
     - `LEFT JOIN dbo.SubCategory sub ON sub.SubCategoryId = c.SubCategoryId AND sub.IsActive = 1 AND ISNULL(sub.IsDeleted, 0) = 0`
     - `LEFT JOIN dbo.BusinessType bt ON bt.BusinessTypeId = c.BusinessTypeId`
     - `LEFT JOIN dbo.AddressDetails addr ON addr.EntityTypeId = c.BusinessId AND addr.EntityType = 'Company'`
     - `LEFT JOIN dbo.BoncUser u ON u.UserRowId = c.UserRowId AND ISNULL(u.IsDeleted, 0) = 0`
   - Combined prose (`description`): HTML-stripped, deduplicated concatenation of `BusinessDescription`, `AboutBrief`, `Description`, `Vision`, and `WhyChooseUs`.
2. **Published B2B Products (`dbo.ProductsAndServices p`, PK `ProductsAndServicesId` — `2,600` rows locally):**
   - Filter: `ISNULL(p.IsDeleted, 0) = 0 AND p.Status = 'Publish' AND c.Status = 'Verified' AND ISNULL(c.IsDeleted, 0) = 0`
   - Joins: Same `Industry`, `Category`, `SubCategory`, `Company c (ON c.BusinessId = p.BusinessId)`, `BusinessType`, `AddressDetails (via p.BusinessId)`, `BoncUser`, plus `RankedMedia` CTE over `dbo.Media` (`WHERE MediaType = 'image'`, `ROW_NUMBER() OVER (PARTITION BY EntityTypeId ORDER BY CreatedOn ASC) = 1`).
3. **Excluded Empty/Legacy Tables:** `dbo.Products` (optional BrochureIQ local products), `dbo.B2BCompanies`, and `dbo.B2BProducts` all contain `0` rows locally and are excluded.

### Field Schema, Boost Weights, Filters & `public_visible` Rules (`30` Fields)

#### User-Facing Fields (`public_visible: true` — `24` fields)

| Key | Source Column | Role | Weight | Searchable | Semantic | Filterable | Query Filter Mode | Data Type |
|---|---|---|---:|---|---|---|---|---|
| `name` | `DisplayName` (`BusinessName` / `ProductsAndServicesName`) | `title` | `5.0` | `true` | `true` | `false` | `none` | `text` |
| `brand_name` | `BrandName` | `skill` | `4.2` | `true` | `true` | `true` | `preferred` | `keyword` |
| `category_name` | `CategoryName` | `category` | `4.5` | `true` | `true` | `true` | `preferred` | `keyword` |
| `industry_name` | `IndustryName` | `category` | `4.5` | `true` | `true` | `true` | `preferred` | `keyword` |
| `sub_category_name` | `SubCategoryName` | `category` | `3.5` | `true` | `true` | `true` | `preferred` | `keyword` |
| `keywords` | `KeyWords` | `skill` | `3.5` | `true` | `true` | `true` | `preferred` | `text` |
| `business_name` | `BusinessName` | `general` | `3.5` | `true` | `true` | `true` | `preferred` | `keyword` |
| `city` | `City` | `location` | `3.5` | `true` | `false` | `true` | `preferred` | `keyword` |
| `business_type` | `BusinessTypeName` | `category` | `3.0` | `true` | `false` | `true` | `preferred` | `keyword` |
| `state` | `State` | `location` | `2.5` | `true` | `false` | `true` | `preferred` | `keyword` |
| `manufacturer_name` | `ManufacturerName` | `general` | `2.5` | `true` | `true` | `true` | `none` | `keyword` |
| `product_type` | `ProductType` | `category` | `2.5` | `true` | `true` | `true` | `preferred` | `keyword` |
| `tagline` | `Tagline` | `description` | `2.5` | `true` | `true` | `false` | `none` | `text` |
| `description` | `Description` | `description` | `2.0` | `true` | `true` | `false` | `none` | `text` |
| `entity_type` | `EntityType` (`business` \| `product`) | `category` | `1.5` | `true` | `false` | `true` | `preferred` | `keyword` |
| `item_type` | `ItemType` (`Product` \| `Service`) | `category` | `1.5` | `true` | `false` | `true` | `preferred` | `keyword` |
| `country` | `Country` | `location` | `1.5` | `true` | `false` | `true` | `preferred` | `keyword` |
| `slug` | `Slug` (`BusinessSlug` / `Slug`) | `general` | `1.5` | `true` | `false` | `false` | `none` | `keyword` |
| `pincode` | `Pincode` | `location` | `1.2` | `true` | `false` | `true` | `preferred` | `keyword` |
| `export_capabilities` | `ExportCapabilities` | `category` | `0.5` | `true` | `false` | `true` | `none` | `keyword` |
| `min_price` | `MinPrice` | `general` | `0.0` | `false` | `false` | `true` | `none` | `number` |
| `max_price` | `MaxPrice` | `general` | `0.0` | `false` | `false` | `true` | `none` | `number` |
| `ships_globally` | `ShipsGlobally` | `general` | `0.0` | `false` | `false` | `true` | `none` | `keyword` |
| `customization_availability` | `CustomizationAvailability` | `general` | `0.0` | `false` | `false` | `true` | `none` | `keyword` |

#### Internal / Non-Public Fields (`public_visible: false` — `6` fields)

| Key | Source Column | Data Type | Searchable / Semantic / Filterable | Purpose |
|---|---|---|---|---|
| `business_id` | `BusinessId` | `keyword` | `false` / `false` / `true` | Internal SQL Server GUID (`Company.BusinessId`) |
| `entity_unique_id` | `EntityUniqueId` | `keyword` | `false` / `false` / `true` | Internal BONC code (`CompanyUniqueId` / `ProductsAndServicesUniqueId`) |
| `status` | `Status` | `keyword` | `false` / `false` / `true` | Internal workflow state (`Verified` / `Publish`) |
| `is_allow_rfq_rfi` | `IsAllowRfqRfiFromBusiness` | `boolean` | `false` / `false` / `true` | Internal business RFQ/RFI toggle flag |
| `user_slug` | `UserSlug` | `keyword` | `false` / `false` / `true` | Owner account slug (`BoncUser.Slug`) |
| `source_table` | `SourceTable` | `keyword` | `false` / `false` / `true` | System provenance (`dbo.Company` \| `dbo.ProductsAndServices`) |

- **Public-Only Document `metadata`:** Stores safe UI display attributes only (`image_path`, `website_url`, `country_of_origin`, `minimum_order_quantity`, `average_delivery_time`, `processing_time`) so no internal identifiers or flags leak via unfiltered `metadata`.
- **Note on `semantic: false` for location/code fields:** `city`, `state`, `country`, `pincode`, `business_type`, `entity_type`, and `slug` are kept lexical + filterable (`semantic: false`) to avoid geographic embedding drift across unrelated products while maintaining strong BM25F and preferred-constraint ranking.

### Hybrid Ranking Rules & Synonym Groups

- **Rules:** `lexical_enabled: true`, `semantic_enabled: true`, `lexical_weight: 0.7`, `semantic_weight: 0.3`, `semantic_min_score: 35.0`, `semantic_high_confidence_score: 65.0`, `semantic_candidate_limit: 50`.
- **18 Disjoint Synonym Groups:**
  - Business roles (from `BUSINESS_TYPE_SYNONYMS`): `supplier / distributor / dealer / trader / reseller / wholesaler / vendor`, `manufacturer / producer / processor / oem / maker`, `exporter / export / international supplier`, `importer / import`
  - Entity types: `business / company / enterprise / firm`, `product / goods / merchandise`
  - B2B & catalog domains: `b2b / business to business`, `air conditioner / airconditioner / ac`, `water heater / waterheater / geyser`, `pharmaceutical / pharma / medicine`, `ayurvedic / herbal / ayurveda`, `electronics / electronic / electrical`
  - Indian city aliases: `bangalore / bengaluru`, `gurgaon / gurugram`, `kolkata / calcutta`, `mumbai / bombay`, `chennai / madras`, `delhi / new delhi`

*(Other locally configured categories in `BONC_Search_Platform_Dev`: `articles` [49 docs], `jobs` [26 docs], `people` [121 docs], and `general_test` [5 docs].)*

---

## 6. Local Testing & Verification Notes

### Running Locally
```powershell
# 1. Backend (port 8000; requires local BONC stub on :8099 and local SQL Server)
cd D:\Study\Internships\Costipro\Project\BONC_Search_Admin\backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# 2. Frontend Admin Console (http://127.0.0.1:5175/)
cd D:\Study\Internships\Costipro\Project\BONC_Search_Admin\frontend
npm run dev
```

### Verified Local Smoke Checks (2026-12-02)
- **Authentication:** Signed in against `http://127.0.0.1:8000/api/admin/auth/session` with a local SuperAdmin JWT (`UserRowId: "22222222-aaaa-4bbb-8ccc-000000000002"`) verified by `http://127.0.0.1:8099/api/userService/getUserDetail` (`roles: ["SuperAdmin"]`).
- **Admin Search (`POST /api/admin/platform/search`):**
  - `"primer paint kolkata"` -> `2,097` matches (`#1 Berger Red Oxide Primer Paint`, score `100.0`).
  - `"supplier kolkata"` -> verified dual synonym expansion (`supplier -> distributor/dealer/trader/reseller/wholesaler/vendor`, `kolkata -> calcutta`; `#1 CALCUTTA BEARING COMPANY`, score `100.0`).
  - `"welding helmet"` -> `119` matches (`#1 Welding Helmet`, `#2 SAVAGE A40 Air`).
  - `"electronics"` + filter `entity_type eq "business"` -> `62` company-only matches (`#1 RANA ELECTRONICS`, `#2 UNIQUE ELECTRONICS`, `#3 YOGESH ELECTRONICS`).
  - Confirmed all 6 internal fields are visible to admins for testing/debugging.
- **Public Search Visibility (`POST /api/platform/search`):**
  - Verified all 6 `public_visible: false` fields are stripped from public responses (`0` leaked fields; only the 24 `public_visible: true` fields returned).
  - Verified explicit public filtering on internal field `status` returns HTTP `400` (`"Field 'status' is not available for public search filtering"`).
- **Cold Index Warmup Note:** On CPU, the first search query after an `IndexVersion` bump encodes per-field semantic vectors across all `2,914` documents (~3 minutes cold build), after which the in-memory `CategoryIndex` cache serves subsequent admin/public queries in milliseconds.

### Automated Test Suites
```powershell
# Backend unit & integration tests (isolated SQLite + fake loopback getUserDetail)
cd D:\Study\Internships\Costipro\Project\BONC_Search_Admin
.\backend\.venv\Scripts\python.exe -m unittest discover -s tests/backend -p "test_*.py" -v

# Frontend typecheck, unit/contract tests, and production build
cd D:\Study\Internships\Costipro\Project\BONC_Search_Admin\frontend
npm run typecheck
npm run test
npm run build
```

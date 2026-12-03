/**
 * Engine-agnostic public storefront search client, federated multi-engine
 * runner, and schema-adaptive public-safe result card extractor.
 *
 * Calls only unauthenticated public General Search Platform endpoints
 * (`GET /api/platform/categories`, `POST /api/platform/search`) with
 * `credentials: "omit"`, never attaches Admin Bearer tokens, and never
 * renders or forwards internal/admin fields.
 */

export const DEFAULT_STOREFRONT_API_BASE_URL = "http://127.0.0.1:8000";

export type StorefrontFilterOperator =
  | "eq"
  | "ne"
  | "in"
  | "contains"
  | "gte"
  | "lte"
  | "between"
  | "is_null"
  | "not_null";

export interface StorefrontSearchFilter {
  field: string;
  operator: StorefrontFilterOperator;
  value?: string | number | boolean | null;
  values?: Array<string | number | boolean>;
}

export interface StorefrontEngineOption {
  category_id: string;
  display_name: string;
  description?: string | null;
  public_search_enabled?: boolean;
  document_count?: number;
  source: "public-api" | "admin-public" | "custom";
}

export interface StorefrontSearchPayload {
  query: string;
  category: string;
  page: number;
  page_size: number;
  filters: StorefrontSearchFilter[];
}

export type StorefrontFieldValue =
  | string
  | number
  | boolean
  | string[]
  | null
  | undefined;

export interface StorefrontRawResultItem {
  id: string;
  title: string;
  fields: Record<string, StorefrontFieldValue>;
  metadata?: Record<string, StorefrontFieldValue>;
  score?: number;
  category?: string;
}

export interface StorefrontSearchResponse {
  query: string;
  category: string;
  corrected_query?: string;
  data: StorefrontRawResultItem[];
  total_count: number;
  page: number;
  page_size: number;
  config_version?: number;
  index_version?: number;
}

export interface StorefrontSearchExecutionResult {
  payload: StorefrontSearchPayload;
  response: StorefrontSearchResponse;
  latencyMs: number;
  endpointUrl: string;
}

export interface StorefrontEngineSearchOutcome {
  categorySlug: string;
  status: "fulfilled" | "rejected";
  payload: StorefrontSearchPayload;
  response?: StorefrontSearchResponse;
  latencyMs: number;
  error?: string;
  errorStatus?: number;
}

export interface StorefrontFederatedResultItem {
  item: StorefrontRawResultItem;
  sourceEngine: string;
  engineRank: number;
  score: number | null;
}

export interface StorefrontFederatedSearchResult {
  query: string;
  categorySlugs: string[];
  page: number;
  pageSize: number;
  endpointUrl: string;
  totalLatencyMs: number;
  totalCount: number;
  outcomes: StorefrontEngineSearchOutcome[];
  mergedItems: StorefrontFederatedResultItem[];
}

export interface SafeStorefrontCard {
  key: string;
  sourceEngine: string;
  sourceEngineLabel: string;
  title: string;
  typeBadge: string | null;
  subtitle: string | null;
  author: string | null;
  publishedDate: string | null;
  readTime: string | null;
  location: string | null;
  businessType: string | null;
  priceLabel: string | null;
  tags: string[];
  description: string | null;
  imageUrl: string | null;
  url: string | null;
  slug: string | null;
  attributes: Array<{ label: string; value: string }>;
  publicDetails: Array<{ label: string; value: string }>;
}

/**
 * Strict denylist of internal/admin/system keys that must NEVER be rendered
 * in storefront cards or sent in storefront filters.
 */
export const INTERNAL_FIELD_DENYLIST = new Set<string>([
  "id",
  "document_id",
  "doc_id",
  "business_id",
  "entity_unique_id",
  "status",
  "is_allow_rfq_rfi",
  "user_slug",
  "source_table",
  "user_id",
  "owner_id",
  "author_id",
  "tenant_id",
  "org_id",
  "internal_id",
  "created_by",
  "updated_by",
  "deleted_by",
  "is_deleted",
  "deleted_at",
  "password",
  "password_hash",
  "token",
  "access_token",
  "refresh_token",
  "api_key",
  "secret",
  "private_key",
]);

const RESERVED_CARD_KEYS = new Set<string>([
  "title",
  "headline",
  "name",
  "full_name",
  "job_title",
  "subject",
  "label",
  "entity_type",
  "article_type",
  "content_type",
  "post_type",
  "employment_type",
  "listing_type",
  "item_type",
  "job_type",
  "type",
  "author",
  "author_name",
  "byline",
  "writer",
  "creator",
  "published_by",
  "publisher",
  "published_at",
  "published_date",
  "publish_date",
  "pub_date",
  "date_published",
  "posted_at",
  "posted_date",
  "created_at",
  "updated_at",
  "date",
  "read_time",
  "reading_time",
  "read_time_minutes",
  "business_name",
  "business_type",
  "brand_name",
  "manufacturer_name",
  "company",
  "company_name",
  "organization",
  "designation",
  "current_role",
  "subtitle",
  "sub_title",
  "city",
  "state",
  "country",
  "pincode",
  "location",
  "category_name",
  "sub_category_name",
  "category",
  "categories",
  "tags",
  "tag",
  "topic",
  "topics",
  "section",
  "industry_name",
  "department",
  "skills",
  "keywords",
  "summary",
  "excerpt",
  "description",
  "abstract",
  "tagline",
  "bio",
  "snippet",
  "body",
  "content",
  "slug",
  "url",
  "article_url",
  "link",
  "canonical_url",
  "website",
  "image",
  "image_url",
  "image_path",
  "cover_image",
  "cover_image_url",
  "featured_image",
  "thumbnail",
  "thumbnail_url",
  "banner_image",
  "price",
  "min_price",
  "max_price",
  "salary",
  "min_salary",
  "max_salary",
  "currency",
]);

const ACRONYMS = new Set(["ai", "api", "b2b", "b2c", "faq", "hr", "it", "ml", "moq", "sql", "url"]);

export function isInternalFieldKey(rawKey: string): boolean {
  const lower = rawKey.trim().toLowerCase();
  if (!lower) return true;
  if (INTERNAL_FIELD_DENYLIST.has(lower)) return true;
  if (lower.startsWith("_") || lower.startsWith("internal_") || lower.startsWith("private_")) {
    return true;
  }
  if (/(password|secret|token|api_key|private_key)/.test(lower)) return true;
  return false;
}

export function normalizeApiBaseUrl(raw?: string | null): string {
  const trimmed = (raw || "").trim().replace(/\/+$/, "");
  return trimmed || DEFAULT_STOREFRONT_API_BASE_URL;
}

export function normalizeCategorySlugs(slugs: string[]): string[] {
  const seen = new Set<string>();
  const normalized: string[] = [];
  for (const raw of slugs) {
    const cleaned = (raw || "").trim().toLowerCase();
    if (cleaned && !seen.has(cleaned)) {
      seen.add(cleaned);
      normalized.push(cleaned);
    }
  }
  return normalized;
}

export function formatEngineLabel(
  slug: string,
  engineLabels?: Record<string, string>,
): string {
  const cleaned = slug.trim().toLowerCase();
  if (!cleaned) return "";
  const explicit = engineLabels?.[cleaned]?.trim();
  if (explicit) return explicit;

  return cleaned
    .replace(/[_-]+and[_-]+/gi, " & ")
    .replace(/[_-]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .split(" ")
    .map((word) => {
      if (word === "&") return "&";
      const lower = word.toLowerCase();
      if (ACRONYMS.has(lower)) return lower.toUpperCase();
      return lower.charAt(0).toUpperCase() + lower.slice(1);
    })
    .join(" ");
}

export function sanitizeStorefrontFilters(
  filters?: StorefrontSearchFilter[],
): StorefrontSearchFilter[] {
  if (!filters || filters.length === 0) return [];
  const sanitized: StorefrontSearchFilter[] = [];
  for (const item of filters) {
    const field = (item.field || "").trim();
    if (!field || isInternalFieldKey(field)) continue;

    if (item.operator === "is_null" || item.operator === "not_null") {
      sanitized.push({ field, operator: item.operator });
      continue;
    }

    if (item.operator === "in" || item.operator === "between") {
      const values = (item.values ?? []).filter(
        (val) => val !== undefined && val !== null && String(val).trim() !== "",
      );
      if (values.length === 0) continue;
      sanitized.push({ field, operator: item.operator, values });
      continue;
    }

    if (item.value === undefined || item.value === null) continue;
    if (typeof item.value === "string") {
      const trimmed = item.value.trim();
      if (!trimmed) continue;
      sanitized.push({ field, operator: item.operator, value: trimmed });
    } else {
      sanitized.push({ field, operator: item.operator, value: item.value });
    }
  }
  return sanitized;
}

export class StorefrontApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "StorefrontApiError";
    this.status = status;
  }
}

export async function fetchPublicStorefrontEngines(
  apiBaseUrl?: string,
  options?: { signal?: AbortSignal },
): Promise<StorefrontEngineOption[]> {
  const base = normalizeApiBaseUrl(apiBaseUrl);
  let response: Response;
  try {
    response = await fetch(`${base}/api/platform/categories`, {
      method: "GET",
      headers: { Accept: "application/json" },
      credentials: "omit",
      ...(options?.signal ? { signal: options.signal } : {}),
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    throw new StorefrontApiError(
      `Could not reach ${base}/api/platform/categories. Ensure the search API is running and reachable.`,
      0,
    );
  }

  const text = await response.text();
  let parsed: unknown = [];
  try {
    parsed = text ? JSON.parse(text) : [];
  } catch {
    throw new StorefrontApiError(
      `Invalid response while loading public engines (HTTP ${response.status}).`,
      response.status,
    );
  }

  if (!response.ok) {
    const detail =
      parsed && typeof parsed === "object" && "detail" in parsed && typeof parsed.detail === "string"
        ? parsed.detail
        : `Failed to fetch public engines (HTTP ${response.status}).`;
    throw new StorefrontApiError(detail, response.status);
  }

  if (!Array.isArray(parsed)) return [];
  return parsed
    .filter(
      (item): item is { category_id: string; display_name?: string; description?: string | null } =>
        Boolean(item && typeof item === "object" && typeof item.category_id === "string"),
    )
    .map((item) => {
      const id = item.category_id.trim().toLowerCase();
      return {
        category_id: id,
        display_name: item.display_name?.trim() || formatEngineLabel(id),
        description: item.description ?? null,
        public_search_enabled: true,
        source: "public-api" as const,
      };
    });
}

export async function executePublicStorefrontSearch(input: {
  apiBaseUrl?: string;
  categorySlug: string;
  query: string;
  page?: number;
  pageSize?: number;
  filters?: StorefrontSearchFilter[];
  signal?: AbortSignal;
}): Promise<StorefrontSearchExecutionResult> {
  const base = normalizeApiBaseUrl(input.apiBaseUrl);
  const endpointUrl = `${base}/api/platform/search`;
  const cleanedSlug = input.categorySlug.trim().toLowerCase();
  const cleanedQuery = input.query.trim();

  if (!cleanedSlug) {
    throw new StorefrontApiError("Select or enter at least one engine slug before searching.", 400);
  }
  if (!cleanedQuery) {
    throw new StorefrontApiError("Enter a search query.", 400);
  }

  const payload: StorefrontSearchPayload = {
    query: cleanedQuery,
    category: cleanedSlug,
    page: Math.max(1, input.page ?? 1),
    page_size: Math.min(100, Math.max(1, input.pageSize ?? 12)),
    filters: sanitizeStorefrontFilters(input.filters),
  };

  const startedAt = typeof performance !== "undefined" ? performance.now() : Date.now();
  let response: Response;
  try {
    response = await fetch(endpointUrl, {
      method: "POST",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
      credentials: "omit",
      ...(input.signal ? { signal: input.signal } : {}),
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    throw new StorefrontApiError(
      `Could not reach ${endpointUrl}. Ensure the BONC Search API server is running and allows CORS from this origin.`,
      0,
    );
  }

  const endedAt = typeof performance !== "undefined" ? performance.now() : Date.now();
  const latencyMs = Math.round((endedAt - startedAt) * 100) / 100;

  const rawText = await response.text();
  let body: unknown = {};
  try {
    body = rawText ? JSON.parse(rawText) : {};
  } catch {
    throw new StorefrontApiError(
      `Search API returned a non-JSON response (HTTP ${response.status}).`,
      response.status,
    );
  }

  if (!response.ok) {
    const detail =
      body && typeof body === "object" && "detail" in body && typeof body.detail === "string"
        ? body.detail
        : null;

    if (response.status === 403) {
      throw new StorefrontApiError(
        detail ||
          `Engine "${cleanedSlug}" is private (public_search_enabled=false) and cannot be queried on /api/platform/search.`,
        403,
      );
    }
    if (response.status === 404) {
      throw new StorefrontApiError(
        detail || `Engine "${cleanedSlug}" was not found or is currently inactive.`,
        404,
      );
    }
    if (response.status === 429) {
      throw new StorefrontApiError(
        detail || "Public search rate limit exceeded. Wait a few seconds and retry.",
        429,
      );
    }
    throw new StorefrontApiError(
      detail || `Search failed with HTTP ${response.status}.`,
      response.status,
    );
  }

  return {
    payload,
    response: body as StorefrontSearchResponse,
    latencyMs,
    endpointUrl,
  };
}

/**
 * Executes `POST /api/platform/search` in parallel across every selected engine
 * using `Promise.allSettled`, returning per-engine telemetry alongside cleanly
 * merged results.
 */
export async function executeFederatedStorefrontSearch(input: {
  apiBaseUrl?: string;
  categorySlugs: string[];
  query: string;
  page?: number;
  pageSize?: number;
  filters?: StorefrontSearchFilter[];
  signal?: AbortSignal;
}): Promise<StorefrontFederatedSearchResult> {
  const base = normalizeApiBaseUrl(input.apiBaseUrl);
  const endpointUrl = `${base}/api/platform/search`;
  const slugs = normalizeCategorySlugs(input.categorySlugs);
  const cleanedQuery = input.query.trim();
  const page = Math.max(1, input.page ?? 1);
  const pageSize = Math.min(100, Math.max(1, input.pageSize ?? 12));
  const filters = sanitizeStorefrontFilters(input.filters);

  if (slugs.length === 0) {
    throw new StorefrontApiError("Select at least one search engine before searching.", 400);
  }
  if (!cleanedQuery) {
    throw new StorefrontApiError("Enter a search query.", 400);
  }

  const batchStartedAt = typeof performance !== "undefined" ? performance.now() : Date.now();

  const settled = await Promise.allSettled(
    slugs.map(async (slug): Promise<StorefrontEngineSearchOutcome> => {
      const payload: StorefrontSearchPayload = {
        query: cleanedQuery,
        category: slug,
        page,
        page_size: pageSize,
        filters,
      };
      const startedAt = typeof performance !== "undefined" ? performance.now() : Date.now();
      try {
        const res = await executePublicStorefrontSearch({
          apiBaseUrl: base,
          categorySlug: slug,
          query: cleanedQuery,
          page,
          pageSize,
          filters,
          signal: input.signal,
        });
        return {
          categorySlug: slug,
          status: "fulfilled",
          payload: res.payload,
          response: res.response,
          latencyMs: res.latencyMs,
        };
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          throw err;
        }
        const endedAt = typeof performance !== "undefined" ? performance.now() : Date.now();
        const latencyMs = Math.round((endedAt - startedAt) * 100) / 100;
        const errorMessage =
          err instanceof StorefrontApiError
            ? err.message
            : err instanceof Error
              ? err.message
              : "Search request failed.";
        return {
          categorySlug: slug,
          status: "rejected",
          payload,
          latencyMs,
          error: errorMessage,
          errorStatus: err instanceof StorefrontApiError ? err.status : undefined,
        };
      }
    }),
  );

  if (
    input.signal?.aborted ||
    settled.some(
      (entry) =>
        entry.status === "rejected" &&
        entry.reason instanceof DOMException &&
        entry.reason.name === "AbortError",
    )
  ) {
    throw new DOMException("The operation was aborted.", "AbortError");
  }

  const batchEndedAt = typeof performance !== "undefined" ? performance.now() : Date.now();
  const totalLatencyMs = Math.round((batchEndedAt - batchStartedAt) * 100) / 100;

  const outcomes: StorefrontEngineSearchOutcome[] = settled.map((entry, idx) => {
    if (entry.status === "fulfilled") {
      return entry.value;
    }
    const slug = slugs[idx];
    const message =
      entry.reason instanceof Error ? entry.reason.message : "Search request failed.";
    return {
      categorySlug: slug,
      status: "rejected",
      payload: {
        query: cleanedQuery,
        category: slug,
        page,
        page_size: pageSize,
        filters,
      },
      latencyMs: totalLatencyMs,
      error: message,
    };
  });

  let totalCount = 0;
  const taggedItems: Array<StorefrontFederatedResultItem & { engineOrder: number }> = [];
  let enginesWithResults = 0;

  outcomes.forEach((outcome, engineOrder) => {
    if (outcome.status !== "fulfilled" || !outcome.response) return;
    totalCount += outcome.response.total_count ?? 0;
    const rows = outcome.response.data ?? [];
    if (rows.length > 0) {
      enginesWithResults += 1;
    }
    rows.forEach((item, engineRank) => {
      const numericScore =
        typeof item.score === "number" && Number.isFinite(item.score) ? item.score : null;
      taggedItems.push({
        item,
        sourceEngine: outcome.categorySlug,
        engineRank,
        score: numericScore,
        engineOrder,
      });
    });
  });

  if (enginesWithResults > 1) {
    const allHaveScores = taggedItems.every((entry) => entry.score !== null);
    taggedItems.sort((a, b) => {
      if (allHaveScores) {
        const diff = (b.score ?? 0) - (a.score ?? 0);
        if (Math.abs(diff) > 1e-6) return diff;
        if (a.engineRank !== b.engineRank) return a.engineRank - b.engineRank;
        return a.engineOrder - b.engineOrder;
      }
      if (a.engineRank !== b.engineRank) return a.engineRank - b.engineRank;
      const diff = (b.score ?? -Infinity) - (a.score ?? -Infinity);
      if (Number.isFinite(diff) && Math.abs(diff) > 1e-6) return diff;
      return a.engineOrder - b.engineOrder;
    });
  }

  const mergedItems: StorefrontFederatedResultItem[] = taggedItems.map(
    ({ item, sourceEngine, engineRank, score }) => ({
      item,
      sourceEngine,
      engineRank,
      score,
    }),
  );

  return {
    query: cleanedQuery,
    categorySlugs: slugs,
    page,
    pageSize,
    endpointUrl,
    totalLatencyMs,
    totalCount,
    outcomes,
    mergedItems,
  };
}

function asCleanString(value: unknown): string | null {
  if (value === null || value === undefined) return null;
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (Array.isArray(value)) {
    const joined = value
      .map((entry) => asCleanString(entry))
      .filter((entry): entry is string => Boolean(entry))
      .join(", ");
    return joined || null;
  }
  const text = String(value)
    .replace(/<[^>]+>/g, " ")
    .replace(/&nbsp;/gi, " ")
    .replace(/&amp;/gi, "&")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;/gi, "'")
    .replace(/\s+/g, " ")
    .trim();
  return text || null;
}

function asPositiveNumber(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value) && value > 0) return value;
  if (typeof value === "string") {
    const num = Number(value.trim());
    if (Number.isFinite(num) && num > 0) return num;
  }
  return null;
}

function formatFieldLabel(key: string): string {
  return key
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .replace(/[_-]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .split(" ")
    .map((word) => {
      const lower = word.toLowerCase();
      if (ACRONYMS.has(lower)) return lower.toUpperCase();
      return lower.charAt(0).toUpperCase() + lower.slice(1);
    })
    .join(" ");
}

function formatHumanType(raw: string): string {
  const cleaned = raw.replace(/[_-]+/g, " ").replace(/\s+/g, " ").trim();
  if (!cleaned) return "";
  if (cleaned === cleaned.toLowerCase() || cleaned === cleaned.toUpperCase()) {
    return cleaned
      .toLowerCase()
      .replace(/\b([a-z])/g, (m) => m.toUpperCase());
  }
  return cleaned;
}

function titleCaseLocation(raw: string): string {
  const cleaned = raw.replace(/,+\s*$/, "").trim();
  if (!cleaned) return "";
  if (cleaned === cleaned.toUpperCase() && cleaned.length > 2) {
    return cleaned
      .toLowerCase()
      .replace(/\b([a-z])/g, (m) => m.toUpperCase());
  }
  return cleaned;
}

function formatDisplayDate(raw: unknown): string | null {
  const text = asCleanString(raw);
  if (!text) return null;
  // Only parse strings that resemble actual dates (ISO, slash/hyphen dates, or month names)
  const looksLikeDate =
    /^\d{4}-\d{2}-\d{2}/.test(text) ||
    /^\d{1,2}[/-]\d{1,2}[/-]\d{2,4}/.test(text) ||
    /\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\b/i.test(text);
  if (!looksLikeDate) return text.length <= 32 ? text : null;

  const parsed = new Date(text);
  if (Number.isNaN(parsed.getTime())) return text.length <= 32 ? text : null;
  const year = parsed.getUTCFullYear();
  if (year < 1970 || year > 2100) return text.length <= 32 ? text : null;

  try {
    return new Intl.DateTimeFormat("en-US", {
      month: "short",
      day: "numeric",
      year: "numeric",
    }).format(parsed);
  } catch {
    return text.slice(0, 10);
  }
}

function resolvePublicImageUrl(
  rawPath: string | null,
  imageBaseUrl?: string,
): string | null {
  if (!rawPath) return null;
  const trimmed = rawPath.trim();
  if (!trimmed) return null;
  if (/^https?:\/\//i.test(trimmed)) return trimmed;
  if (trimmed.startsWith("//")) return `https:${trimmed}`;
  if (trimmed.startsWith("/")) {
    const base = (imageBaseUrl || "").trim().replace(/\/+$/, "");
    if (!base) return null;
    return `${base}${trimmed}`;
  }
  return null;
}

function resolveSafeHttpUrl(raw: string | null): string | null {
  if (!raw) return null;
  const trimmed = raw.trim();
  if (/^https?:\/\//i.test(trimmed)) return trimmed;
  return null;
}

function formatCurrencyAmount(amount: number, currencyCode?: string | null): string {
  const code =
    currencyCode && /^[A-Z]{3}$/i.test(currencyCode.trim())
      ? currencyCode.trim().toUpperCase()
      : "INR";
  try {
    return new Intl.NumberFormat(code === "INR" ? "en-IN" : "en-US", {
      style: "currency",
      currency: code,
      maximumFractionDigits: 0,
    }).format(amount);
  } catch {
    return `${code} ${Math.round(amount).toLocaleString()}`;
  }
}

function extractTagsFromValue(value: StorefrontFieldValue, splitCommas: boolean): string[] {
  if (value === null || value === undefined) return [];
  if (Array.isArray(value)) {
    return value
      .map((entry) => asCleanString(entry))
      .filter((entry): entry is string => Boolean(entry));
  }
  const clean = asCleanString(value);
  if (!clean) return [];
  if (splitCommas && clean.includes(",")) {
    return clean
      .split(",")
      .map((part) => part.trim())
      .filter(Boolean);
  }
  return [clean];
}

/**
 * Maps any public search result into a clean, schema-adaptive, public-safe card model.
 * Works equally well across articles, products, companies, jobs, people, or any custom
 * public engine without assuming a specific domain or exposing internal fields.
 */
export function extractSafeStorefrontCard(
  item: StorefrontRawResultItem,
  options?: {
    sourceEngine?: string;
    engineLabels?: Record<string, string>;
    imageBaseUrl?: string;
    index?: number;
  },
): SafeStorefrontCard {
  const sourceEngine = (options?.sourceEngine || item.category || "search").trim().toLowerCase();
  const sourceEngineLabel = formatEngineLabel(sourceEngine, options?.engineLabels);

  const safeFields: Record<string, StorefrontFieldValue> = {};
  for (const [k, v] of Object.entries(item.fields || {})) {
    const lower = k.toLowerCase();
    if (!isInternalFieldKey(lower)) {
      safeFields[lower] = v;
    }
  }

  const safeMeta: Record<string, StorefrontFieldValue> = {};
  for (const [k, v] of Object.entries(item.metadata || {})) {
    const lower = k.toLowerCase();
    if (!isInternalFieldKey(lower)) {
      safeMeta[lower] = v;
    }
  }

  const title =
    asCleanString(safeFields.title) ||
    asCleanString(safeFields.headline) ||
    asCleanString(safeFields.name) ||
    asCleanString(item.title) ||
    asCleanString(safeFields.full_name) ||
    asCleanString(safeFields.job_title) ||
    asCleanString(safeFields.subject) ||
    asCleanString(safeFields.label) ||
    "Untitled";

  const rawType =
    asCleanString(safeFields.entity_type) ||
    asCleanString(safeFields.article_type) ||
    asCleanString(safeFields.content_type) ||
    asCleanString(safeFields.post_type) ||
    asCleanString(safeFields.employment_type) ||
    asCleanString(safeFields.listing_type) ||
    asCleanString(safeFields.item_type) ||
    asCleanString(safeFields.job_type) ||
    asCleanString(safeFields.type);
  const typeBadge = rawType ? formatHumanType(rawType) : null;

  const author =
    asCleanString(safeFields.author) ||
    asCleanString(safeFields.author_name) ||
    asCleanString(safeFields.byline) ||
    asCleanString(safeFields.writer) ||
    asCleanString(safeFields.creator) ||
    asCleanString(safeFields.published_by) ||
    asCleanString(safeFields.publisher) ||
    asCleanString(safeMeta.author);

  const publishedDate =
    formatDisplayDate(safeFields.published_at) ||
    formatDisplayDate(safeFields.published_date) ||
    formatDisplayDate(safeFields.publish_date) ||
    formatDisplayDate(safeFields.pub_date) ||
    formatDisplayDate(safeFields.date_published) ||
    formatDisplayDate(safeFields.posted_at) ||
    formatDisplayDate(safeFields.posted_date) ||
    formatDisplayDate(safeFields.created_at) ||
    formatDisplayDate(safeFields.date) ||
    formatDisplayDate(safeMeta.published_at) ||
    formatDisplayDate(safeMeta.published_date);

  const rawReadTime =
    asCleanString(safeFields.read_time) ||
    asCleanString(safeFields.reading_time) ||
    (asPositiveNumber(safeFields.read_time_minutes)
      ? `${asPositiveNumber(safeFields.read_time_minutes)} min read`
      : null);
  const readTime = rawReadTime;

  const businessType = asCleanString(safeFields.business_type);

  // Adaptive subtitle: brand / business / organization / company / role — only when distinct from title & author
  const brandName = asCleanString(safeFields.brand_name);
  const businessName = asCleanString(safeFields.business_name);
  const manufacturerName = asCleanString(safeFields.manufacturer_name);
  const orgCandidates = [
    brandName && brandName.toLowerCase() !== title.toLowerCase() ? brandName : null,
    businessName && businessName.toLowerCase() !== title.toLowerCase() ? businessName : null,
    !businessName && manufacturerName && manufacturerName.toLowerCase() !== title.toLowerCase()
      ? manufacturerName
      : null,
  ].filter((v): v is string => Boolean(v));

  let subtitle: string | null = null;
  if (orgCandidates.length > 0) {
    const dedupedOrg = Array.from(new Set(orgCandidates));
    subtitle = dedupedOrg.join(" · ");
  } else {
    const fallbackSubtitle =
      asCleanString(safeFields.company) ||
      asCleanString(safeFields.company_name) ||
      asCleanString(safeFields.organization) ||
      asCleanString(safeFields.designation) ||
      asCleanString(safeFields.current_role) ||
      asCleanString(safeFields.subtitle) ||
      asCleanString(safeFields.sub_title);
    if (
      fallbackSubtitle &&
      fallbackSubtitle.toLowerCase() !== title.toLowerCase() &&
      fallbackSubtitle.toLowerCase() !== (author || "").toLowerCase()
    ) {
      subtitle = fallbackSubtitle;
    }
  }

  // Location (only when present)
  const city = asCleanString(safeFields.city);
  const state = asCleanString(safeFields.state);
  const country = asCleanString(safeFields.country);
  const genericLocation = asCleanString(safeFields.location);

  let location: string | null = null;
  if (city || state) {
    location = [city ? titleCaseLocation(city) : null, state ? titleCaseLocation(state) : null]
      .filter(Boolean)
      .join(", ");
  } else if (genericLocation) {
    location = titleCaseLocation(genericLocation);
  } else if (country) {
    location = titleCaseLocation(country);
  }

  // Price or compensation (only when present)
  const currency = asCleanString(safeFields.currency);
  const minPrice = asPositiveNumber(safeFields.min_price);
  const maxPrice = asPositiveNumber(safeFields.max_price);
  const singlePriceNum = asPositiveNumber(safeFields.price);
  const singlePriceStr = asCleanString(safeFields.price);
  const salaryStr = asCleanString(safeFields.salary);
  const minSalary = asPositiveNumber(safeFields.min_salary);
  const maxSalary = asPositiveNumber(safeFields.max_salary);

  let priceLabel: string | null = null;
  if (minPrice && maxPrice && maxPrice > minPrice) {
    priceLabel = `${formatCurrencyAmount(minPrice, currency)} – ${formatCurrencyAmount(maxPrice, currency)}`;
  } else if (minPrice) {
    priceLabel = formatCurrencyAmount(minPrice, currency);
  } else if (maxPrice) {
    priceLabel = `Up to ${formatCurrencyAmount(maxPrice, currency)}`;
  } else if (singlePriceNum) {
    priceLabel = formatCurrencyAmount(singlePriceNum, currency);
  } else if (singlePriceStr && singlePriceStr !== "0") {
    priceLabel = singlePriceStr;
  } else if (minSalary && maxSalary && maxSalary > minSalary) {
    priceLabel = `${formatCurrencyAmount(minSalary, currency)} – ${formatCurrencyAmount(maxSalary, currency)}`;
  } else if (salaryStr) {
    priceLabel = salaryStr;
  }

  // Categories, topics & tags (deduplicated, capped at 4)
  const rawTags: string[] = [
    ...extractTagsFromValue(safeFields.category_name, false),
    ...extractTagsFromValue(safeFields.sub_category_name, false),
    ...extractTagsFromValue(safeFields.category, false),
    ...extractTagsFromValue(safeFields.categories, true),
    ...extractTagsFromValue(safeFields.section, false),
    ...extractTagsFromValue(safeFields.topic, true),
    ...extractTagsFromValue(safeFields.topics, true),
    ...extractTagsFromValue(safeFields.tags, true),
    ...extractTagsFromValue(safeFields.tag, true),
    ...(!safeFields.category_name ? extractTagsFromValue(safeFields.industry_name, false) : []),
    ...extractTagsFromValue(safeFields.department, false),
    ...extractTagsFromValue(safeFields.skills, true),
  ];

  const seenTags = new Set<string>();
  const tags: string[] = [];
  for (const tag of rawTags) {
    const norm = tag.toLowerCase();
    if (!seenTags.has(norm) && norm !== title.toLowerCase() && norm !== (typeBadge || "").toLowerCase()) {
      seenTags.add(norm);
      tags.push(tag);
    }
    if (tags.length >= 4) break;
  }

  // Summary / excerpt / description (only when present and distinct from title/subtitle)
  const descriptionCandidates = [
    asCleanString(safeFields.summary),
    asCleanString(safeFields.excerpt),
    asCleanString(safeFields.description),
    asCleanString(safeFields.abstract),
    asCleanString(safeFields.tagline),
    asCleanString(safeFields.bio),
    asCleanString(safeFields.snippet),
    asCleanString(safeFields.body),
    asCleanString(safeFields.content),
  ];
  const rawDesc =
    descriptionCandidates.find(
      (cand) =>
        cand &&
        cand.toLowerCase() !== title.toLowerCase() &&
        cand.toLowerCase() !== (subtitle || "").toLowerCase(),
    ) || null;

  const description =
    rawDesc && rawDesc.length > 220 ? `${rawDesc.slice(0, 217).trimEnd()}…` : rawDesc;

  // Image URL (only when actually present and safe)
  const rawImage =
    asCleanString(safeFields.cover_image_url) ||
    asCleanString(safeFields.cover_image) ||
    asCleanString(safeFields.featured_image) ||
    asCleanString(safeFields.image_url) ||
    asCleanString(safeFields.image) ||
    asCleanString(safeFields.thumbnail_url) ||
    asCleanString(safeFields.thumbnail) ||
    asCleanString(safeFields.banner_image) ||
    asCleanString(safeMeta.image_path) ||
    asCleanString(safeMeta.image_url) ||
    asCleanString(safeMeta.thumbnail);
  const imageUrl = resolvePublicImageUrl(rawImage, options?.imageBaseUrl);

  const url =
    resolveSafeHttpUrl(asCleanString(safeFields.url)) ||
    resolveSafeHttpUrl(asCleanString(safeFields.article_url)) ||
    resolveSafeHttpUrl(asCleanString(safeFields.canonical_url)) ||
    resolveSafeHttpUrl(asCleanString(safeFields.link)) ||
    resolveSafeHttpUrl(asCleanString(safeMeta.url));

  const slug = asCleanString(safeFields.slug) || asCleanString(safeMeta.slug);

  // Additional concise public attributes not covered by primary slots
  const attributes: Array<{ label: string; value: string }> = [];
  for (const [k, v] of Object.entries(safeFields)) {
    if (RESERVED_CARD_KEYS.has(k)) continue;
    const val = asCleanString(v);
    if (!val || val.length > 60) continue;
    attributes.push({ label: formatFieldLabel(k), value: val });
    if (attributes.length >= 3) break;
  }

  // Full sanitized public details for optional Quick View modal
  const publicDetails: Array<{ label: string; value: string }> = [];
  const seenDetailLabels = new Set<string>();
  const addDetail = (label: string, value: string | null) => {
    if (!value) return;
    const norm = label.toLowerCase();
    if (seenDetailLabels.has(norm)) return;
    seenDetailLabels.add(norm);
    publicDetails.push({ label, value });
  };

  addDetail("Source Engine", sourceEngineLabel);
  addDetail("Type", typeBadge);
  addDetail("Author", author);
  addDetail("Published", publishedDate);
  addDetail("Read Time", readTime);
  addDetail("Business Type", businessType);
  addDetail("Location", location);
  addDetail("Price", priceLabel);
  if (tags.length > 0) addDetail("Categories / Tags", tags.join(" · "));
  if (slug) addDetail("Slug", `/${slug.replace(/^\/+/, "")}`);

  for (const [k, v] of Object.entries(safeFields)) {
    if (RESERVED_CARD_KEYS.has(k)) continue;
    const val = asCleanString(v);
    if (!val) continue;
    const trimmedVal = val.length > 260 ? `${val.slice(0, 257).trimEnd()}…` : val;
    addDetail(formatFieldLabel(k), trimmedVal);
  }

  const stableId = slug || `${options?.index ?? 0}-${title.slice(0, 40)}`;
  const key = `${sourceEngine}:${stableId}:${options?.index ?? 0}`;

  return {
    key,
    sourceEngine,
    sourceEngineLabel,
    title,
    typeBadge,
    subtitle,
    author,
    publishedDate,
    readTime,
    location,
    businessType,
    priceLabel,
    tags,
    description,
    imageUrl,
    url,
    slug,
    attributes,
    publicDetails,
  };
}

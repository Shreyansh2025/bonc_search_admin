import type {
  PlatformCategoryRecord,
  PlatformSearchFilter,
  PlatformSearchResponse,
  PlatformTestFeedbackItem,
  PlatformTestFeedbackListResponse,
} from "./search-api.ts";

export interface ResultTestFeedbackDraft {
  isRelevant: boolean | null;
  note: string;
}

export type ResultTestFeedbackStatus = "idle" | "saving" | "saved" | "error";

export type TestingSearchMode = "live" | "draft";

export interface EngineTestingContextState {
  selectedCategory: string;
  searchMode: TestingSearchMode;
  searchFilters: PlatformSearchFilter[];
  searchResult: PlatformSearchResponse | null;
  searchDurationMs: number | null;
  searching: boolean;
  testPage: number;
  showQueryPlanJson: boolean;
  expandedDocRawIds: Record<string, boolean>;
  testFeedbackDrafts: Record<string, ResultTestFeedbackDraft>;
  testFeedbackSubmitting: Record<string, boolean>;
  testFeedbackStatus: Record<string, ResultTestFeedbackStatus>;
  testFeedbackErrors: Record<string, string>;
}

export function createInitialTestingContext(
  initialCategoryId = "",
): EngineTestingContextState {
  return {
    selectedCategory: initialCategoryId,
    searchMode: "live",
    searchFilters: [],
    searchResult: null,
    searchDurationMs: null,
    searching: false,
    testPage: 1,
    showQueryPlanJson: false,
    expandedDocRawIds: {},
    testFeedbackDrafts: {},
    testFeedbackSubmitting: {},
    testFeedbackStatus: {},
    testFeedbackErrors: {},
  };
}

/**
 * Normalize a search query identically to backend SearchTestFeedback.NormalizedQuery
 * (trimmed, collapsed internal whitespace, lowercased, bounded to 500 chars).
 */
export function normalizeTestFeedbackQuery(query: string): string {
  return query.trim().slice(0, 500).replace(/\s+/g, " ").toLowerCase().slice(0, 500);
}

/**
 * Deterministic per-result key scoped by (normalized query, document_id, config_version, index_version).
 */
export function buildTestFeedbackKey(params: {
  query: string;
  documentId: string;
  configVersion: number;
  indexVersion: number;
}): string {
  return [
    normalizeTestFeedbackQuery(params.query),
    params.documentId.trim(),
    `cfg:${params.configVersion}`,
    `idx:${params.indexVersion}`,
  ].join("|");
}

/**
 * Guard that guarantees a saved tester feedback item strictly belongs to the active engine.
 */
export function isTestFeedbackForActiveEngine(
  item: PlatformTestFeedbackItem | null | undefined,
  activeCategoryId: string,
): item is PlatformTestFeedbackItem {
  if (!item || !activeCategoryId) return false;
  return (
    item.category_id.trim().toLowerCase() === activeCategoryId.trim().toLowerCase()
  );
}

/**
 * Find an existing saved tester evaluation matching (category, normalized query, document, versions).
 */
export function findSavedTestFeedbackForResult(
  items: PlatformTestFeedbackItem[] | null | undefined,
  params: {
    categoryId: string;
    query: string;
    documentId: string;
    configVersion: number;
    indexVersion: number;
  },
): PlatformTestFeedbackItem | null {
  if (!items || items.length === 0 || !params.categoryId) return null;
  const targetCategory = params.categoryId.trim().toLowerCase();
  const targetQuery = normalizeTestFeedbackQuery(params.query);
  const targetDoc = params.documentId.trim();
  return (
    items.find((item) => {
      const itemNormQuery =
        item.normalized_query !== undefined
          ? item.normalized_query
          : normalizeTestFeedbackQuery(item.query);
      return (
        item.category_id.trim().toLowerCase() === targetCategory &&
        itemNormQuery === targetQuery &&
        item.document_id.trim() === targetDoc &&
        item.config_version === params.configVersion &&
        item.index_version === params.indexVersion
      );
    }) ?? null
  );
}

/**
 * Merge an upserted tester feedback record into the loaded list and recalculate summary counts.
 */
export function upsertTestFeedbackInList(
  current: PlatformTestFeedbackListResponse | null,
  saved: PlatformTestFeedbackItem,
): PlatformTestFeedbackListResponse {
  if (!current) {
    return {
      total_count: 1,
      relevant_count: saved.is_relevant ? 1 : 0,
      not_relevant_count: saved.is_relevant ? 0 : 1,
      items: [saved],
    };
  }

  const existingIndex = current.items.findIndex(
    (item) => item.test_feedback_id === saved.test_feedback_id,
  );
  if (existingIndex === -1) {
    return {
      total_count: current.total_count + 1,
      relevant_count: current.relevant_count + (saved.is_relevant ? 1 : 0),
      not_relevant_count: current.not_relevant_count + (saved.is_relevant ? 0 : 1),
      items: [saved, ...current.items],
    };
  }

  const previous = current.items[existingIndex];
  let relevantCount = current.relevant_count;
  let notRelevantCount = current.not_relevant_count;
  if (previous.is_relevant !== saved.is_relevant) {
    relevantCount = Math.max(0, relevantCount + (saved.is_relevant ? 1 : -1));
    notRelevantCount = Math.max(0, notRelevantCount + (saved.is_relevant ? -1 : 1));
  }

  const remaining = current.items.filter((_, idx) => idx !== existingIndex);
  return {
    total_count: current.total_count,
    relevant_count: relevantCount,
    not_relevant_count: notRelevantCount,
    items: [saved, ...remaining],
  };
}

/**
 * Produce a clean engine-testing context when switching to another search engine.
 * Clears previous engine-specific filters, results, latency, pagination, and raw-JSON
 * inspection state so no data from the previous engine leaks into the newly selected engine.
 */
export function transitionTestingEngine(
  _previous: EngineTestingContextState,
  nextCategoryId: string,
): EngineTestingContextState {
  return createInitialTestingContext(nextCategoryId);
}

/**
 * Look up the active engine's full configuration record from the loaded category registry.
 */
export function resolveSelectedEngineRecord(
  categories: PlatformCategoryRecord[],
  selectedCategoryId: string,
): PlatformCategoryRecord | null {
  if (!selectedCategoryId) return null;
  return (
    categories.find((item) => item.config.category_id === selectedCategoryId) ?? null
  );
}

/**
 * Determine which engine should remain selected after loading or refreshing the registry.
 * An existing valid selection always takes precedence over `initialCategoryId` so
 * background/manual refreshes cannot snap the dropdown back to an older initial engine.
 */
export function resolveCategoryAfterRefresh(params: {
  categories: PlatformCategoryRecord[];
  currentSelectedCategory: string;
  initialCategoryId?: string;
  userClearedSelection?: boolean;
}): string {
  const hasCategory = (id: string | undefined): id is string =>
    Boolean(id && params.categories.some((item) => item.config.category_id === id));

  if (hasCategory(params.currentSelectedCategory)) {
    return params.currentSelectedCategory;
  }
  if (params.userClearedSelection && params.currentSelectedCategory === "") {
    return "";
  }
  if (hasCategory(params.initialCategoryId)) {
    return params.initialCategoryId;
  }
  return params.categories[0]?.config.category_id || "";
}

/**
 * Guard that guarantees rendered search results strictly belong to the active engine.
 */
export function isSearchResultForActiveEngine(
  searchResult: PlatformSearchResponse | null,
  activeCategoryId: string,
): searchResult is PlatformSearchResponse {
  if (!searchResult || !activeCategoryId) return false;
  return (
    searchResult.category.trim().toLowerCase() ===
    activeCategoryId.trim().toLowerCase()
  );
}

export function isAbortError(error: unknown): boolean {
  return (
    (typeof DOMException !== "undefined" &&
      error instanceof DOMException &&
      error.name === "AbortError") ||
    (error instanceof Error && error.name === "AbortError")
  );
}

export interface ScopedRequestToken {
  readonly requestId: number;
  readonly categoryId: string;
  readonly signal: AbortSignal;
}

/**
 * Coordinates engine-scoped async requests (search, history, feedback), aborting
 * superseded in-flight requests and rejecting stale responses or errors from a
 * previously selected engine even if a transport resolves late.
 */
export class EngineRequestCoordinator {
  private seq = 0;
  private activeCategoryId: string;
  private activeController: AbortController | null = null;

  constructor(initialCategoryId = "") {
    this.activeCategoryId = initialCategoryId;
  }

  getActiveCategory(): string {
    return this.activeCategoryId;
  }

  setActiveCategory(categoryId: string): void {
    if (categoryId !== this.activeCategoryId) {
      this.invalidate();
      this.activeCategoryId = categoryId;
    }
  }

  invalidate(): void {
    this.seq += 1;
    if (this.activeController) {
      this.activeController.abort();
      this.activeController = null;
    }
  }

  begin(categoryId: string): ScopedRequestToken {
    this.invalidate();
    this.activeCategoryId = categoryId;
    const controller = new AbortController();
    this.activeController = controller;
    return {
      requestId: this.seq,
      categoryId,
      signal: controller.signal,
    };
  }

  isCurrent(token: ScopedRequestToken): boolean {
    return (
      token.requestId === this.seq &&
      !token.signal.aborted &&
      token.categoryId === this.activeCategoryId
    );
  }
}

export interface KeyedScopedRequestToken extends ScopedRequestToken {
  readonly epoch: number;
  readonly key: string;
}

/**
 * Coordinates concurrent per-result async mutations (such as tester feedback upserts)
 * within an active engine:
 * - Multiple distinct result keys on the same engine can save concurrently.
 * - Re-saving the same result key aborts only the superseded request for that key.
 * - Switching engines (`setActiveCategory` / `invalidate`) aborts ALL in-flight
 *   requests and increments the engine epoch so late responses/errors from a
 *   previous engine are always rejected.
 */
export class EngineKeyedRequestCoordinator {
  private epoch = 0;
  private activeCategoryId: string;
  private controllers = new Map<string, AbortController>();
  private keySeq = new Map<string, number>();

  constructor(initialCategoryId = "") {
    this.activeCategoryId = initialCategoryId;
  }

  getActiveCategory(): string {
    return this.activeCategoryId;
  }

  setActiveCategory(categoryId: string): void {
    if (categoryId !== this.activeCategoryId) {
      this.invalidate();
      this.activeCategoryId = categoryId;
    }
  }

  invalidate(): void {
    this.epoch += 1;
    for (const controller of this.controllers.values()) {
      controller.abort();
    }
    this.controllers.clear();
    this.keySeq.clear();
  }

  begin(categoryId: string, key: string): KeyedScopedRequestToken {
    if (categoryId !== this.activeCategoryId) {
      this.invalidate();
      this.activeCategoryId = categoryId;
    }
    const existing = this.controllers.get(key);
    if (existing) {
      existing.abort();
    }
    const nextSeq = (this.keySeq.get(key) ?? 0) + 1;
    this.keySeq.set(key, nextSeq);
    const controller = new AbortController();
    this.controllers.set(key, controller);
    return {
      epoch: this.epoch,
      requestId: nextSeq,
      categoryId,
      key,
      signal: controller.signal,
    };
  }

  isCurrent(token: KeyedScopedRequestToken): boolean {
    return (
      token.epoch === this.epoch &&
      token.categoryId === this.activeCategoryId &&
      !token.signal.aborted &&
      this.keySeq.get(token.key) === token.requestId
    );
  }

  finish(token: KeyedScopedRequestToken): void {
    if (this.isCurrent(token)) {
      this.controllers.delete(token.key);
    }
  }
}

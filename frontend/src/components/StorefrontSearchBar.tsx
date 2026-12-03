import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import {
  DEFAULT_STOREFRONT_API_BASE_URL,
  executeFederatedStorefrontSearch,
  extractSafeStorefrontCard,
  formatEngineLabel,
  isInternalFieldKey,
  normalizeApiBaseUrl,
  normalizeCategorySlugs,
  sanitizeStorefrontFilters,
  StorefrontApiError,
  type SafeStorefrontCard,
  type StorefrontFederatedSearchResult,
  type StorefrontFilterOperator,
  type StorefrontSearchFilter,
} from "../lib/storefront-search";
import "../styles/storefront-search.css";

export interface StorefrontSearchBarStateSnapshot {
  query: string;
  activeQuery: string;
  categorySlugs: string[];
  filters: StorefrontSearchFilter[];
  apiBaseUrl: string;
  page: number;
  pageSize: number;
}

export interface StorefrontSearchBarProps {
  /** One or more engine slugs queried in parallel via POST /api/platform/search. */
  categorySlugs: string[];
  /** Optional map of engine slug -> human-readable display name. */
  engineLabels?: Record<string, string>;
  /** Optional initial generic filters applied to every search request. */
  initialFilters?: StorefrontSearchFilter[];
  /** Base URL for the BONC Search API (defaults to http://127.0.0.1:8000). */
  apiBaseUrl?: string;
  /** Optional base URL used to resolve relative /Uploads/... image paths. */
  imageBaseUrl?: string;
  /** Optional initial query text. */
  initialQuery?: string;
  /** Optional custom search input placeholder. */
  placeholder?: string;
  /** Visual variant matching boncnetwork.com hero, header, or compact embeds. */
  variant?: "hero" | "header" | "compact";
  /** Show an optional collapsible generic filter builder (default true). */
  showFilterBuilder?: boolean;
  /** Results per page per engine (default 12). */
  pageSize?: number;
  /** Optional hero header rendered inside the hero container above the search pill. */
  heroHeader?: ReactNode;
  /** Optional callback fired on every completed federated search batch. */
  onSearchComplete?: (result: StorefrontFederatedSearchResult) => void;
  /** Optional callback fired when all selected engine requests fail. */
  onSearchError?: (errorMessage: string) => void;
  /** Optional callback fired whenever active query, engines, or filters change. */
  onStateChange?: (snapshot: StorefrontSearchBarStateSnapshot) => void;
}

const FILTER_OPERATOR_OPTIONS: Array<{ value: StorefrontFilterOperator; label: string }> = [
  { value: "contains", label: "contains" },
  { value: "eq", label: "equals" },
  { value: "ne", label: "not equals" },
  { value: "in", label: "in (comma list)" },
  { value: "gte", label: ">=" },
  { value: "lte", label: "<=" },
  { value: "not_null", label: "is present" },
  { value: "is_null", label: "is empty" },
];

function SearchIcon({ size = 18 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.1"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <circle cx="11" cy="11" r="7.5" />
      <line x1="20" y1="20" x2="16.65" y2="16.65" />
    </svg>
  );
}

function FilterSlidersIcon() {
  return (
    <svg
      width="14"
      height="14"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <line x1="4" y1="6" x2="20" y2="6" />
      <line x1="7" y1="12" x2="17" y2="12" />
      <line x1="10" y1="18" x2="14" y2="18" />
    </svg>
  );
}

function LocationPinIcon() {
  return (
    <svg
      width="13"
      height="13"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M12 22s-7-5.5-7-12a7 7 0 1 1 14 0c0 6.5-7 12-7 12z" />
      <circle cx="12" cy="10" r="2.5" />
    </svg>
  );
}

function UserIcon() {
  return (
    <svg
      width="13"
      height="13"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2" />
      <circle cx="12" cy="7" r="4" />
    </svg>
  );
}

function CalendarIcon() {
  return (
    <svg
      width="13"
      height="13"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <rect x="3" y="4" width="18" height="18" rx="2" ry="2" />
      <line x1="16" y1="2" x2="16" y2="6" />
      <line x1="8" y1="2" x2="8" y2="6" />
      <line x1="3" y1="10" x2="21" y2="10" />
    </svg>
  );
}

function formatFilterChipText(filter: StorefrontSearchFilter): string {
  if (filter.operator === "is_null") return `${filter.field} is empty`;
  if (filter.operator === "not_null") return `${filter.field} is present`;
  if (filter.operator === "in" || filter.operator === "between") {
    return `${filter.field} ${filter.operator} [${(filter.values ?? []).join(", ")}]`;
  }
  return `${filter.field} ${filter.operator} ${String(filter.value ?? "")}`;
}

function getEngineToneIndex(slug: string, allSlugs: string[]): number {
  const idx = allSlugs.indexOf(slug);
  if (idx >= 0) return idx % 5;
  let hash = 0;
  for (let i = 0; i < slug.length; i += 1) {
    hash = (hash * 31 + slug.charCodeAt(i)) % 5;
  }
  return Math.abs(hash) % 5;
}

export default function StorefrontSearchBar({
  categorySlugs,
  engineLabels,
  initialFilters,
  apiBaseUrl = DEFAULT_STOREFRONT_API_BASE_URL,
  imageBaseUrl,
  initialQuery = "",
  placeholder,
  variant = "hero",
  showFilterBuilder = true,
  pageSize = 12,
  heroHeader,
  onSearchComplete,
  onSearchError,
  onStateChange,
}: StorefrontSearchBarProps) {
  const normalizedBaseUrl = normalizeApiBaseUrl(apiBaseUrl);
  const normalizedSlugs = useMemo(
    () => normalizeCategorySlugs(categorySlugs),
    [categorySlugs],
  );
  const slugsKey = normalizedSlugs.join("|");

  const [queryInput, setQueryInput] = useState(initialQuery);
  const [activeQuery, setActiveQuery] = useState(initialQuery.trim());
  const [filters, setFilters] = useState<StorefrontSearchFilter[]>(() =>
    sanitizeStorefrontFilters(initialFilters),
  );
  const [filterDrawerOpen, setFilterDrawerOpen] = useState(false);
  const [draftField, setDraftField] = useState("");
  const [draftOperator, setDraftOperator] = useState<StorefrontFilterOperator>("contains");
  const [draftValue, setDraftValue] = useState("");
  const [draftError, setDraftError] = useState("");

  const [page, setPage] = useState(1);
  const [activeEngineTab, setActiveEngineTab] = useState<string>("all");
  const [viewMode, setViewMode] = useState<"grid" | "list">("grid");
  const [searching, setSearching] = useState(false);
  const [errorMessage, setErrorMessage] = useState("");
  const [federatedResult, setFederatedResult] =
    useState<StorefrontFederatedSearchResult | null>(null);
  const [failedImages, setFailedImages] = useState<Record<string, boolean>>({});
  const [inspectedCard, setInspectedCard] = useState<SafeStorefrontCard | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const isFirstMountRef = useRef(true);
  const onSearchCompleteRef = useRef(onSearchComplete);
  const onSearchErrorRef = useRef(onSearchError);
  const onStateChangeRef = useRef(onStateChange);

  useEffect(() => {
    onSearchCompleteRef.current = onSearchComplete;
  }, [onSearchComplete]);

  useEffect(() => {
    onSearchErrorRef.current = onSearchError;
  }, [onSearchError]);

  useEffect(() => {
    onStateChangeRef.current = onStateChange;
  }, [onStateChange]);

  // Notify parent whenever active state changes
  useEffect(() => {
    onStateChangeRef.current?.({
      query: queryInput,
      activeQuery,
      categorySlugs: normalizedSlugs,
      filters,
      apiBaseUrl: normalizedBaseUrl,
      page,
      pageSize,
    });
  }, [queryInput, activeQuery, normalizedSlugs, filters, normalizedBaseUrl, page, pageSize]);

  const runSearch = useCallback(
    async (params: {
      query: string;
      slugs: string[];
      nextFilters: StorefrontSearchFilter[];
      nextPage: number;
      baseUrl: string;
    }) => {
      const cleanedQuery = params.query.trim();
      const targetSlugs = normalizeCategorySlugs(params.slugs);
      if (!cleanedQuery) {
        setErrorMessage("");
        return;
      }
      if (targetSlugs.length === 0) {
        abortRef.current?.abort();
        setFederatedResult(null);
        setSearching(false);
        setErrorMessage("Select at least one engine to run a search.");
        return;
      }

      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;

      setSearching(true);
      setErrorMessage("");
      setActiveQuery(cleanedQuery);
      setPage(params.nextPage);

      try {
        const result = await executeFederatedStorefrontSearch({
          apiBaseUrl: params.baseUrl,
          categorySlugs: targetSlugs,
          query: cleanedQuery,
          page: params.nextPage,
          pageSize,
          filters: params.nextFilters,
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;

        const fulfilledCount = result.outcomes.filter((o) => o.status === "fulfilled").length;
        setFederatedResult(result);
        setFailedImages({});
        onSearchCompleteRef.current?.(result);

        if (fulfilledCount === 0) {
          const summary = result.outcomes
            .map((o) => `${o.categorySlug}: ${o.error || "Search failed"}`)
            .join(" · ");
          setErrorMessage(summary || "Search request failed.");
          onSearchErrorRef.current?.(summary || "Search request failed.");
        }
      } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        const message =
          err instanceof StorefrontApiError
            ? err.message
            : err instanceof Error
              ? err.message
              : "Search request failed.";
        setErrorMessage(message);
        setFederatedResult(null);
        onSearchErrorRef.current?.(message);
      } finally {
        if (!controller.signal.aborted) {
          setSearching(false);
        }
      }
    },
    [pageSize],
  );

  // Abort in-flight requests on unmount
  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  // Re-run active query when selected engines or API base URL change
  useEffect(() => {
    if (activeEngineTab !== "all" && !normalizedSlugs.includes(activeEngineTab)) {
      setActiveEngineTab("all");
    }

    if (isFirstMountRef.current) {
      isFirstMountRef.current = false;
      if (initialQuery.trim() && normalizedSlugs.length > 0) {
        void runSearch({
          query: initialQuery.trim(),
          slugs: normalizedSlugs,
          nextFilters: filters,
          nextPage: 1,
          baseUrl: normalizedBaseUrl,
        });
      }
      return;
    }

    if (normalizedSlugs.length === 0) {
      abortRef.current?.abort();
      setFederatedResult(null);
      setSearching(false);
      setErrorMessage("");
      return;
    }

    if (!activeQuery.trim()) return;
    void runSearch({
      query: activeQuery,
      slugs: normalizedSlugs,
      nextFilters: filters,
      nextPage: 1,
      baseUrl: normalizedBaseUrl,
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [slugsKey, normalizedBaseUrl]);

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const cleaned = queryInput.trim();
    if (!cleaned || normalizedSlugs.length === 0) return;
    setActiveEngineTab("all");
    void runSearch({
      query: cleaned,
      slugs: normalizedSlugs,
      nextFilters: filters,
      nextPage: 1,
      baseUrl: normalizedBaseUrl,
    });
  };

  const handleClearSearch = () => {
    abortRef.current?.abort();
    setQueryInput("");
    setActiveQuery("");
    setFederatedResult(null);
    setErrorMessage("");
    setPage(1);
    setActiveEngineTab("all");
    setSearching(false);
  };

  const handleAddFilter = () => {
    const field = draftField.trim();
    if (!field) {
      setDraftError("Enter a public field name.");
      return;
    }
    if (isInternalFieldKey(field)) {
      setDraftError(`"${field}" is an internal field and cannot be filtered publicly.`);
      return;
    }

    let nextFilter: StorefrontSearchFilter;
    if (draftOperator === "is_null" || draftOperator === "not_null") {
      nextFilter = { field, operator: draftOperator };
    } else if (draftOperator === "in") {
      const values = draftValue
        .split(",")
        .map((v) => v.trim())
        .filter(Boolean);
      if (values.length === 0) {
        setDraftError("Enter one or more comma-separated values.");
        return;
      }
      nextFilter = { field, operator: "in", values };
    } else {
      const cleanedVal = draftValue.trim();
      if (!cleanedVal) {
        setDraftError("Enter a filter value.");
        return;
      }
      nextFilter = { field, operator: draftOperator, value: cleanedVal };
    }

    const nextFilters = [...filters, nextFilter];
    setFilters(nextFilters);
    setDraftField("");
    setDraftValue("");
    setDraftError("");

    if (activeQuery.trim() && normalizedSlugs.length > 0) {
      void runSearch({
        query: activeQuery,
        slugs: normalizedSlugs,
        nextFilters,
        nextPage: 1,
        baseUrl: normalizedBaseUrl,
      });
    }
  };

  const handleRemoveFilter = (index: number) => {
    const nextFilters = filters.filter((_, idx) => idx !== index);
    setFilters(nextFilters);
    if (activeQuery.trim() && normalizedSlugs.length > 0) {
      void runSearch({
        query: activeQuery,
        slugs: normalizedSlugs,
        nextFilters,
        nextPage: 1,
        baseUrl: normalizedBaseUrl,
      });
    }
  };

  const handleClearFilters = () => {
    setFilters([]);
    if (activeQuery.trim() && normalizedSlugs.length > 0) {
      void runSearch({
        query: activeQuery,
        slugs: normalizedSlugs,
        nextFilters: [],
        nextPage: 1,
        baseUrl: normalizedBaseUrl,
      });
    }
  };

  const handlePageChange = (nextPage: number) => {
    if (!activeQuery.trim() || normalizedSlugs.length === 0) return;
    void runSearch({
      query: activeQuery,
      slugs: normalizedSlugs,
      nextFilters: filters,
      nextPage,
      baseUrl: normalizedBaseUrl,
    });
  };

  const handleSelectEngineTab = (nextTab: string) => {
    setActiveEngineTab(nextTab);
    if (nextTab !== "all" && federatedResult && page > 1) {
      const outcome = federatedResult.outcomes.find((o) => o.categorySlug === nextTab);
      const tabTotal = outcome?.response?.total_count ?? 0;
      if (tabTotal > 0 && (page - 1) * pageSize >= tabTotal) {
        void runSearch({
          query: activeQuery,
          slugs: normalizedSlugs,
          nextFilters: filters,
          nextPage: 1,
          baseUrl: normalizedBaseUrl,
        });
      }
    }
  };

  const allCards = useMemo<SafeStorefrontCard[]>(() => {
    if (!federatedResult?.mergedItems) return [];
    return federatedResult.mergedItems.map((entry, idx) =>
      extractSafeStorefrontCard(entry.item, {
        sourceEngine: entry.sourceEngine,
        engineLabels,
        imageBaseUrl,
        index: idx,
      }),
    );
  }, [federatedResult, engineLabels, imageBaseUrl]);

  const visibleCards = useMemo(() => {
    if (activeEngineTab === "all") return allCards;
    return allCards.filter((card) => card.sourceEngine === activeEngineTab);
  }, [allCards, activeEngineTab]);

  const failedOutcomes = useMemo(
    () => (federatedResult?.outcomes ?? []).filter((o) => o.status === "rejected"),
    [federatedResult],
  );

  const fulfilledOutcomes = useMemo(
    () => (federatedResult?.outcomes ?? []).filter((o) => o.status === "fulfilled"),
    [federatedResult],
  );

  const activeTabTotalCount = useMemo(() => {
    if (!federatedResult) return 0;
    if (activeEngineTab === "all") return federatedResult.totalCount;
    const match = federatedResult.outcomes.find((o) => o.categorySlug === activeEngineTab);
    return match?.response?.total_count ?? 0;
  }, [federatedResult, activeEngineTab]);

  const totalPages = useMemo(() => {
    if (!federatedResult) return 1;
    if (activeEngineTab === "all") {
      const maxPages = federatedResult.outcomes.reduce((acc, o) => {
        if (o.status !== "fulfilled" || !o.response) return acc;
        const pages = Math.ceil(o.response.total_count / Math.max(1, o.response.page_size));
        return Math.max(acc, pages);
      }, 1);
      return Math.max(1, maxPages);
    }
    const match = federatedResult.outcomes.find((o) => o.categorySlug === activeEngineTab);
    if (!match?.response) return 1;
    return Math.max(
      1,
      Math.ceil(match.response.total_count / Math.max(1, match.response.page_size)),
    );
  }, [federatedResult, activeEngineTab]);

  const resolvedPlaceholder = useMemo(() => {
    if (placeholder) return placeholder;
    if (normalizedSlugs.length === 0) return "Select an engine above to search…";
    if (normalizedSlugs.length === 1) {
      return `Search ${formatEngineLabel(normalizedSlugs[0], engineLabels)}…`;
    }
    return `Search across ${normalizedSlugs.length} engines…`;
  }, [placeholder, normalizedSlugs, engineLabels]);

  const operatorNeedsValue = draftOperator !== "is_null" && draftOperator !== "not_null";

  const searchBarSurface = (
    <div className="sf-bar-surface">
      <form
        className="sf-search-pill"
        role="search"
        aria-label="Storefront search"
        onSubmit={handleSubmit}
      >
        <span className="sf-search-icon">
          <SearchIcon size={18} />
        </span>

        <input
          type="search"
          className="sf-search-input"
          value={queryInput}
          onChange={(e) => setQueryInput(e.target.value)}
          placeholder={resolvedPlaceholder}
          aria-label="Search query"
        />

        {queryInput && (
          <button
            type="button"
            className="sf-clear-btn"
            onClick={handleClearSearch}
            aria-label="Clear search query"
            title="Clear search"
          >
            ×
          </button>
        )}

        {showFilterBuilder && (
          <button
            type="button"
            className={`sf-filter-toggle ${filterDrawerOpen || filters.length > 0 ? "active" : ""}`}
            aria-expanded={filterDrawerOpen}
            onClick={() => setFilterDrawerOpen((open) => !open)}
            title="Add optional field filters"
          >
            <FilterSlidersIcon />
            <span>Filters</span>
            {filters.length > 0 && <span className="sf-filter-count">{filters.length}</span>}
          </button>
        )}

        <button
          type="submit"
          className="sf-submit-btn"
          disabled={searching || !queryInput.trim() || normalizedSlugs.length === 0}
        >
          {searching ? (
            <>
              <span className="spinner" />
              Searching…
            </>
          ) : (
            "Search"
          )}
        </button>
      </form>

      {showFilterBuilder && filterDrawerOpen && (
        <div className="sf-filter-builder" role="region" aria-label="Generic field filter builder">
          <div className="sf-filter-builder-row">
            <input
              type="text"
              className="sf-filter-input"
              value={draftField}
              onChange={(e) => {
                setDraftField(e.target.value);
                if (draftError) setDraftError("");
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  handleAddFilter();
                }
              }}
              placeholder="Field key (e.g. category, author)"
              aria-label="Filter field key"
              spellCheck={false}
            />

            <select
              className="sf-filter-select"
              value={draftOperator}
              onChange={(e) => setDraftOperator(e.target.value as StorefrontFilterOperator)}
              aria-label="Filter operator"
            >
              {FILTER_OPERATOR_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>

            {operatorNeedsValue && (
              <input
                type="text"
                className="sf-filter-input sf-filter-value"
                value={draftValue}
                onChange={(e) => {
                  setDraftValue(e.target.value);
                  if (draftError) setDraftError("");
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    handleAddFilter();
                  }
                }}
                placeholder={draftOperator === "in" ? "val1, val2" : "Value"}
                aria-label="Filter value"
              />
            )}

            <button
              type="button"
              className="sf-filter-add-btn"
              onClick={handleAddFilter}
              disabled={!draftField.trim() || (operatorNeedsValue && !draftValue.trim())}
            >
              Add Filter
            </button>
          </div>

          {draftError && <p className="sf-filter-error">{draftError}</p>}
        </div>
      )}
    </div>
  );

  const resultsSection = (
    <div className="sf-results-region">
      {filters.length > 0 && (
        <div className="sf-active-filter-strip" aria-label="Active search filters">
          {filters.map((filter, idx) => (
            <span
              className="sf-active-filter-chip"
              key={`${filter.field}-${filter.operator}-${idx}`}
            >
              <span>{formatFilterChipText(filter)}</span>
              <button
                type="button"
                aria-label={`Remove filter ${filter.field}`}
                onClick={() => handleRemoveFilter(idx)}
              >
                ×
              </button>
            </span>
          ))}
          {filters.length > 1 && (
            <button
              type="button"
              className="sf-clear-filters-btn"
              onClick={handleClearFilters}
            >
              Clear all
            </button>
          )}
        </div>
      )}

      {errorMessage && (
        <div className="inline-error" role="alert">
          <strong>Search Error</strong>
          <span>{errorMessage}</span>
        </div>
      )}

      {!searching &&
        federatedResult &&
        fulfilledOutcomes.length > 0 &&
        failedOutcomes.length > 0 && (
          <div className="sf-partial-warning" role="status">
            <strong>Partial results:</strong>{" "}
            {failedOutcomes
              .map(
                (o) =>
                  `${formatEngineLabel(o.categorySlug, engineLabels)} (${o.error || "unavailable"})`,
              )
              .join(" · ")}
          </div>
        )}

      {searching && (
        <div className="sf-card-grid" aria-busy="true" aria-label="Loading search results">
          {[1, 2, 3, 4, 5, 6].map((idx) => (
            <div className="sf-skeleton-card" key={idx} />
          ))}
        </div>
      )}

      {!searching && federatedResult && fulfilledOutcomes.length > 0 && (
        <>
          {/* Dynamic Engine Filter Tabs + Layout Controls */}
          <div className="sf-results-toolbar">
            <div className="sf-results-toolbar-main">
              <div className="sf-engine-tabs" role="tablist" aria-label="Filter results by engine">
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeEngineTab === "all"}
                  className={`sf-engine-tab ${activeEngineTab === "all" ? "active" : ""}`}
                  onClick={() => handleSelectEngineTab("all")}
                >
                  <span>All</span>
                  <span className="sf-engine-tab-count">
                    {federatedResult.totalCount.toLocaleString()}
                  </span>
                </button>

                {federatedResult.outcomes.map((outcome) => {
                  const label = formatEngineLabel(outcome.categorySlug, engineLabels);
                  const isError = outcome.status === "rejected";
                  const count = outcome.response?.total_count ?? 0;
                  return (
                    <button
                      key={outcome.categorySlug}
                      type="button"
                      role="tab"
                      aria-selected={activeEngineTab === outcome.categorySlug}
                      className={`sf-engine-tab ${
                        activeEngineTab === outcome.categorySlug ? "active" : ""
                      } ${isError ? "has-error" : ""}`}
                      onClick={() => handleSelectEngineTab(outcome.categorySlug)}
                      title={isError ? outcome.error : `${label} (${outcome.latencyMs.toFixed(0)} ms)`}
                    >
                      <span>{label}</span>
                      <span className="sf-engine-tab-count">
                        {isError ? "!" : count.toLocaleString()}
                      </span>
                    </button>
                  );
                })}
              </div>

              <div className="sf-results-meta-inline">
                <span>
                  &ldquo;{federatedResult.query}&rdquo; ·{" "}
                  {federatedResult.totalLatencyMs.toFixed(0)} ms
                </span>
              </div>
            </div>

            <div className="sf-view-toggle" role="group" aria-label="Result card layout">
              <button
                type="button"
                className={`sf-view-btn ${viewMode === "grid" ? "active" : ""}`}
                onClick={() => setViewMode("grid")}
              >
                Grid
              </button>
              <button
                type="button"
                className={`sf-view-btn ${viewMode === "list" ? "active" : ""}`}
                onClick={() => setViewMode("list")}
              >
                List
              </button>
            </div>
          </div>

          {visibleCards.length > 0 ? (
            <>
              <div
                className={viewMode === "grid" ? "sf-card-grid" : "sf-card-list"}
                role="list"
                aria-label="Search results"
              >
                {visibleCards.map((card) => {
                  const canShowImg = Boolean(card.imageUrl && !failedImages[card.key]);
                  const engineTone = getEngineToneIndex(card.sourceEngine, normalizedSlugs);
                  const hasMetaLine = Boolean(
                    card.author || card.publishedDate || card.readTime || card.location,
                  );

                  return (
                    <article
                      key={card.key}
                      role="listitem"
                      className={`sf-card ${viewMode === "list" ? "sf-card-row" : ""}`}
                    >
                      {canShowImg && card.imageUrl && (
                        <div className="sf-card-media">
                          <img
                            src={card.imageUrl}
                            alt={card.title}
                            loading="lazy"
                            className="sf-card-img"
                            onError={() =>
                              setFailedImages((prev) => ({ ...prev, [card.key]: true }))
                            }
                          />
                        </div>
                      )}

                      <div className="sf-card-body">
                        <div className="sf-card-badges">
                          <span className={`sf-source-badge tone-${engineTone}`}>
                            {card.sourceEngineLabel}
                          </span>
                          {card.typeBadge && (
                            <span className="sf-type-badge">{card.typeBadge}</span>
                          )}
                          {card.businessType && (
                            <span className="sf-type-badge">{card.businessType}</span>
                          )}
                        </div>

                        <div className="sf-card-head">
                          <h3 className="sf-card-title">
                            {card.url ? (
                              <a
                                href={card.url}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="sf-card-title-link"
                              >
                                {card.title}
                              </a>
                            ) : (
                              card.title
                            )}
                          </h3>
                          {card.priceLabel && (
                            <span className="sf-card-price">{card.priceLabel}</span>
                          )}
                        </div>

                        {card.subtitle && <p className="sf-card-subtitle">{card.subtitle}</p>}

                        {hasMetaLine && (
                          <div className="sf-card-meta-row">
                            {card.author && (
                              <span className="sf-meta-item">
                                <UserIcon />
                                <span>{card.author}</span>
                              </span>
                            )}
                            {card.publishedDate && (
                              <span className="sf-meta-item">
                                <CalendarIcon />
                                <span>{card.publishedDate}</span>
                              </span>
                            )}
                            {card.readTime && (
                              <span className="sf-meta-item">{card.readTime}</span>
                            )}
                            {card.location && (
                              <span className="sf-meta-item">
                                <LocationPinIcon />
                                <span>{card.location}</span>
                              </span>
                            )}
                          </div>
                        )}

                        {card.description && (
                          <p className="sf-card-desc">{card.description}</p>
                        )}

                        {card.tags.length > 0 && (
                          <div className="sf-card-tags">
                            {card.tags.map((tag, tagIdx) => (
                              <span
                                key={`${card.key}-tag-${tagIdx}`}
                                className={`sf-tag-chip ${tagIdx > 0 ? "secondary" : ""}`}
                                title={tag}
                              >
                                {tag}
                              </span>
                            ))}
                          </div>
                        )}

                        {card.attributes.length > 0 && (
                          <div className="sf-card-attrs">
                            {card.attributes.map((attr) => (
                              <span
                                className="sf-attr-pill"
                                key={`${card.key}-attr-${attr.label}`}
                              >
                                <span className="sf-attr-key">{attr.label}:</span> {attr.value}
                              </span>
                            ))}
                          </div>
                        )}

                        <div className="sf-card-footer">
                          <span
                            className="sf-slug-tag"
                            title={card.slug ? `/${card.slug.replace(/^\/+/, "")}` : card.sourceEngine}
                          >
                            {card.slug ? `/${card.slug.replace(/^\/+/, "")}` : card.sourceEngine}
                          </span>
                          <button
                            type="button"
                            className="sf-card-cta"
                            onClick={() => setInspectedCard(card)}
                          >
                            Details
                          </button>
                        </div>
                      </div>
                    </article>
                  );
                })}
              </div>

              {totalPages > 1 && (
                <div className="results-footer">
                  <span>
                    Page <strong>{page}</strong> of <strong>{totalPages}</strong> (
                    {activeTabTotalCount.toLocaleString()} matches)
                  </span>
                  <div className="pagination-controls">
                    <button
                      type="button"
                      className="secondary-button"
                      disabled={page <= 1 || searching}
                      onClick={() => handlePageChange(page - 1)}
                    >
                      Previous
                    </button>
                    <button
                      type="button"
                      className="secondary-button"
                      disabled={page >= totalPages || searching}
                      onClick={() => handlePageChange(page + 1)}
                    >
                      Next
                    </button>
                  </div>
                </div>
              )}
            </>
          ) : (
            <div className="empty-state">
              <div className="empty-icon">
                <SearchIcon size={20} />
              </div>
              <h3>No matching results</h3>
              <p>
                No public results matched &ldquo;{federatedResult.query}&rdquo;
                {activeEngineTab !== "all"
                  ? ` in ${formatEngineLabel(activeEngineTab, engineLabels)}`
                  : ""}
                {filters.length > 0
                  ? " with the current filters. Try removing a filter or broadening your query."
                  : ". Try a different query or select additional engines."}
              </p>
            </div>
          )}
        </>
      )}

      {!searching && !federatedResult && !errorMessage && (
        <div className="empty-state sf-idle-state">
          <div className="empty-icon">
            <SearchIcon size={20} />
          </div>
          <h3>
            {normalizedSlugs.length > 0
              ? "Ready to search"
              : "Select an engine to start"}
          </h3>
          <p>
            {normalizedSlugs.length > 0
              ? `Enter a query above to search ${normalizedSlugs
                  .map((slug) => formatEngineLabel(slug, engineLabels))
                  .join(", ")}.`
              : "Toggle one or more public search engines above, then enter a query."}
          </p>
        </div>
      )}

      {inspectedCard && (
        <div
          className="sf-modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label={`Details for ${inspectedCard.title}`}
          onClick={() => setInspectedCard(null)}
        >
          <div className="sf-modal-card" onClick={(e) => e.stopPropagation()}>
            <div className="sf-modal-head">
              <div>
                <span className="section-kicker">{inspectedCard.sourceEngineLabel}</span>
                <h2 style={{ marginTop: 4 }}>{inspectedCard.title}</h2>
                {inspectedCard.subtitle && (
                  <p style={{ margin: "4px 0 0", fontSize: 13, color: "var(--muted)" }}>
                    {inspectedCard.subtitle}
                  </p>
                )}
              </div>
              <button
                type="button"
                className="secondary-button"
                onClick={() => setInspectedCard(null)}
              >
                Close
              </button>
            </div>

            {inspectedCard.description && (
              <p style={{ fontSize: 13.5, lineHeight: 1.6, color: "#334155", marginBottom: 12 }}>
                {inspectedCard.description}
              </p>
            )}

            {inspectedCard.url && (
              <p style={{ marginBottom: 12 }}>
                <a
                  href={inspectedCard.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="sf-modal-link"
                >
                  Open public link ↗
                </a>
              </p>
            )}

            {inspectedCard.publicDetails.length > 0 && (
              <dl className="sf-modal-dl">
                {inspectedCard.publicDetails.map((detail) => (
                  <div key={`modal-detail-${detail.label}`}>
                    <dt>{detail.label}</dt>
                    <dd>{detail.value}</dd>
                  </div>
                ))}
              </dl>
            )}
          </div>
        </div>
      )}
    </div>
  );

  if (variant === "hero") {
    return (
      <div className="sf-bar-root sf-bar-variant-hero">
        <div className="sf-bonc-hero">
          <div className="sf-bonc-hero-inner">
            {heroHeader}
            {searchBarSurface}
          </div>
        </div>
        <div className="sf-bonc-body">{resultsSection}</div>
      </div>
    );
  }

  return (
    <div className={`sf-bar-root sf-bar-variant-${variant}`}>
      {searchBarSurface}
      {resultsSection}
    </div>
  );
}

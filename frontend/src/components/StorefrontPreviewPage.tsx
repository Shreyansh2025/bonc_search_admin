import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import type { PlatformCategoryRecord } from "../lib/search-api";
import {
  DEFAULT_STOREFRONT_API_BASE_URL,
  fetchPublicStorefrontEngines,
  formatEngineLabel,
  normalizeApiBaseUrl,
  type StorefrontEngineOption,
  type StorefrontFederatedSearchResult,
} from "../lib/storefront-search";
import StorefrontSearchBar, {
  type StorefrontSearchBarStateSnapshot,
} from "./StorefrontSearchBar";
import "../styles/storefront-search.css";

export interface StorefrontPreviewPageProps {
  /** Optional admin-loaded engine list when viewing from an authenticated Admin session. */
  adminCategories?: PlatformCategoryRecord[];
}

function mergeAvailableEngines(
  publicEngines: StorefrontEngineOption[],
  adminCategories: PlatformCategoryRecord[] | undefined,
  customSlugs: string[],
): StorefrontEngineOption[] {
  const byId = new Map<string, StorefrontEngineOption>();

  for (const engine of publicEngines) {
    byId.set(engine.category_id, engine);
  }

  if (adminCategories && adminCategories.length > 0) {
    for (const record of adminCategories) {
      const id = record.config.category_id.trim().toLowerCase();
      const existing = byId.get(id);
      if (existing) {
        byId.set(id, {
          ...existing,
          display_name: record.config.display_name || existing.display_name,
          description: record.config.description ?? existing.description,
          document_count: record.document_count,
        });
      } else if (
        publicEngines.length === 0 &&
        record.config.public_search_enabled &&
        record.status === "active"
      ) {
        byId.set(id, {
          category_id: id,
          display_name: record.config.display_name || formatEngineLabel(id),
          description: record.config.description ?? null,
          public_search_enabled: true,
          document_count: record.document_count,
          source: "admin-public",
        });
      }
    }
  }

  for (const rawSlug of customSlugs) {
    const slug = rawSlug.trim().toLowerCase();
    if (slug && !byId.has(slug)) {
      byId.set(slug, {
        category_id: slug,
        display_name: formatEngineLabel(slug),
        description: "Custom engine slug",
        source: "custom",
      });
    }
  }

  return Array.from(byId.values());
}

export default function StorefrontPreviewPage({
  adminCategories,
}: StorefrontPreviewPageProps) {
  const [apiBaseInput, setApiBaseInput] = useState(DEFAULT_STOREFRONT_API_BASE_URL);
  const [activeApiBase, setActiveApiBase] = useState(DEFAULT_STOREFRONT_API_BASE_URL);

  const [publicEngines, setPublicEngines] = useState<StorefrontEngineOption[]>([]);
  const [enginesLoading, setEnginesLoading] = useState(false);
  const [enginesStatus, setEnginesStatus] = useState<"idle" | "connected" | "error">("idle");
  const [enginesError, setEnginesError] = useState("");

  const [selectedSlugs, setSelectedSlugs] = useState<string[]>([]);
  const [customSlugs, setCustomSlugs] = useState<string[]>([]);
  const [customSlugInput, setCustomSlugInput] = useState("");
  const [showCustomSlugForm, setShowCustomSlugForm] = useState(false);

  const [lastResult, setLastResult] = useState<StorefrontFederatedSearchResult | null>(null);
  const [barSnapshot, setBarSnapshot] = useState<StorefrontSearchBarStateSnapshot | null>(null);
  const [inspectorOpen, setInspectorOpen] = useState(false);
  const [copiedSnippet, setCopiedSnippet] = useState(false);

  const userModifiedSelectionRef = useRef(false);

  const engineOptions = useMemo(
    () => mergeAvailableEngines(publicEngines, adminCategories, customSlugs),
    [publicEngines, adminCategories, customSlugs],
  );

  const engineLabelMap = useMemo(() => {
    const map: Record<string, string> = {};
    for (const engine of engineOptions) {
      map[engine.category_id] = engine.display_name;
    }
    return map;
  }, [engineOptions]);

  const loadPublicEngines = useCallback(async (baseUrl: string) => {
    setEnginesLoading(true);
    setEnginesError("");
    try {
      const discovered = await fetchPublicStorefrontEngines(baseUrl);
      setPublicEngines(discovered);
      setEnginesStatus("connected");
      if (discovered.length > 0 && !userModifiedSelectionRef.current) {
        setSelectedSlugs(discovered.map((e) => e.category_id));
      }
    } catch (err) {
      setPublicEngines([]);
      setEnginesStatus("error");
      setEnginesError(
        err instanceof Error
          ? err.message
          : "Unable to load live public engines from /api/platform/categories.",
      );
    } finally {
      setEnginesLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadPublicEngines(activeApiBase);
  }, [activeApiBase, loadPublicEngines]);

  // If public discovery returned nothing yet but admin public engines exist, seed initial selection once
  useEffect(() => {
    if (
      !userModifiedSelectionRef.current &&
      selectedSlugs.length === 0 &&
      engineOptions.length > 0
    ) {
      setSelectedSlugs(engineOptions.map((e) => e.category_id));
    }
  }, [engineOptions, selectedSlugs.length]);

  const handleToggleEngine = (slug: string) => {
    userModifiedSelectionRef.current = true;
    setSelectedSlugs((prev) => {
      if (prev.includes(slug)) {
        return prev.filter((item) => item !== slug);
      }
      const nextSet = new Set([...prev, slug]);
      // Preserve visual ordering of engineOptions
      return engineOptions
        .map((e) => e.category_id)
        .filter((id) => nextSet.has(id));
    });
  };

  const handleSelectAllEngines = () => {
    userModifiedSelectionRef.current = true;
    setSelectedSlugs(engineOptions.map((e) => e.category_id));
  };

  const handleClearEngines = () => {
    userModifiedSelectionRef.current = true;
    setSelectedSlugs([]);
  };

  const handleAddCustomSlug = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const cleaned = customSlugInput.trim().toLowerCase();
    if (!cleaned) return;
    userModifiedSelectionRef.current = true;
    setCustomSlugs((prev) => (prev.includes(cleaned) ? prev : [...prev, cleaned]));
    setSelectedSlugs((prev) => (prev.includes(cleaned) ? prev : [...prev, cleaned]));
    setCustomSlugInput("");
    setShowCustomSlugForm(false);
  };

  const handleRemoveCustomSlug = (slug: string) => {
    userModifiedSelectionRef.current = true;
    setCustomSlugs((prev) => prev.filter((item) => item !== slug));
    setSelectedSlugs((prev) => prev.filter((item) => item !== slug));
  };

  const handleApplyApiBase = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const next = normalizeApiBaseUrl(apiBaseInput);
    setApiBaseInput(next);
    setActiveApiBase(next);
  };

  const handleSwitchApiPreset = () => {
    const next =
      activeApiBase === DEFAULT_STOREFRONT_API_BASE_URL
        ? "/admin-api"
        : DEFAULT_STOREFRONT_API_BASE_URL;
    setApiBaseInput(next);
    setActiveApiBase(next);
  };

  const handleSearchComplete = useCallback((result: StorefrontFederatedSearchResult) => {
    setLastResult(result);
  }, []);

  const inlineSnippet = useMemo(() => {
    const slugList = JSON.stringify(selectedSlugs);
    return `<StorefrontSearchBar categorySlugs={${slugList}} />`;
  }, [selectedSlugs]);

  const fullSnippet = useMemo(() => {
    const slugList = JSON.stringify(selectedSlugs);
    const activeFilters = barSnapshot?.filters ?? [];
    const lines: string[] = [
      `<StorefrontSearchBar`,
      `  categorySlugs={${slugList}}`,
      `  apiBaseUrl=${JSON.stringify(activeApiBase)}`,
    ];
    if (activeFilters.length > 0) {
      lines.push(`  initialFilters={${JSON.stringify(activeFilters)}}`);
    }
    lines.push(`/>`);
    return lines.join("\n");
  }, [selectedSlugs, activeApiBase, barSnapshot]);

  const handleCopySnippet = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedSnippet(true);
      window.setTimeout(() => setCopiedSnippet(false), 1800);
    } catch {
      // Clipboard API may be unavailable on non-secure origins.
    }
  };

  const outcomeBySlug = useMemo(() => {
    const map = new Map<string, StorefrontFederatedSearchResult["outcomes"][number]>();
    for (const outcome of lastResult?.outcomes ?? []) {
      map.set(outcome.categorySlug, outcome);
    }
    return map;
  }, [lastResult]);

  const allSelected =
    engineOptions.length > 0 && selectedSlugs.length === engineOptions.length;

  return (
    <div className="sf-preview-stack">
      {/* Minimal boncnetwork.com Storefront Preview Canvas */}
      <section className="sf-bonc-canvas" aria-label="BONC Network Storefront Preview">
        <div className="sf-bonc-navbar">
          <div className="sf-bonc-wordmark">
            <span className="logo-word" aria-label="BONC">
              <span className="b">B</span>
              <span className="o">O</span>
              <span className="n">N</span>
              <span className="c">C</span>
            </span>
            <span className="brand-sub">Network · Search</span>
          </div>

          <div className="sf-bonc-nav-right">
            <span
              className={`badge ${
                enginesStatus === "connected"
                  ? "badge-ok"
                  : enginesStatus === "error"
                    ? "badge-warn"
                    : "badge-muted"
              }`}
            >
              {enginesLoading
                ? "Loading engines…"
                : enginesStatus === "connected"
                  ? `${publicEngines.length} public ${publicEngines.length === 1 ? "engine" : "engines"}`
                  : "Discovery unavailable"}
            </span>
            <button
              type="button"
              className="secondary-button sf-nav-refresh"
              disabled={enginesLoading}
              onClick={() => void loadPublicEngines(activeApiBase)}
              title="Refresh live public engines from GET /api/platform/categories"
            >
              {enginesLoading ? "Refreshing…" : "Refresh"}
            </button>
          </div>
        </div>

        <StorefrontSearchBar
          categorySlugs={selectedSlugs}
          engineLabels={engineLabelMap}
          apiBaseUrl={activeApiBase}
          variant="hero"
          showFilterBuilder
          onSearchComplete={handleSearchComplete}
          onStateChange={setBarSnapshot}
          heroHeader={
            <div className="sf-hero-top">
              <h2>Search BONC Network</h2>
              <p>Select one or more public search engines and query them together.</p>

              {/* Multi-Engine Toggle Pills / Checkboxes */}
              <div
                className="sf-engine-selector"
                role="group"
                aria-label="Select search engines"
              >
                {engineOptions.map((engine) => {
                  const checked = selectedSlugs.includes(engine.category_id);
                  return (
                    <label
                      key={engine.category_id}
                      className={`sf-engine-pill ${checked ? "active" : ""}`}
                      title={
                        engine.description
                          ? `${engine.description} (${engine.category_id})`
                          : engine.category_id
                      }
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => handleToggleEngine(engine.category_id)}
                      />
                      <span className="sf-engine-check" aria-hidden="true">
                        {checked ? "✓" : ""}
                      </span>
                      <span className="sf-engine-name">{engine.display_name}</span>
                      {engine.source === "custom" && (
                        <button
                          type="button"
                          className="sf-engine-remove"
                          aria-label={`Remove custom engine ${engine.category_id}`}
                          onClick={(e) => {
                            e.preventDefault();
                            e.stopPropagation();
                            handleRemoveCustomSlug(engine.category_id);
                          }}
                        >
                          ×
                        </button>
                      )}
                    </label>
                  );
                })}

                {engineOptions.length > 1 && (
                  <button
                    type="button"
                    className="sf-engine-action-pill"
                    onClick={allSelected ? handleClearEngines : handleSelectAllEngines}
                  >
                    {allSelected ? "Clear" : "Select all"}
                  </button>
                )}

                {!showCustomSlugForm && (
                  <button
                    type="button"
                    className="sf-engine-action-pill"
                    onClick={() => setShowCustomSlugForm(true)}
                  >
                    + Custom slug
                  </button>
                )}
              </div>

              {(showCustomSlugForm || (engineOptions.length === 0 && !enginesLoading)) && (
                <form className="sf-custom-slug-inline" onSubmit={handleAddCustomSlug}>
                  <input
                    type="text"
                    value={customSlugInput}
                    onChange={(e) => setCustomSlugInput(e.target.value)}
                    placeholder="Enter engine slug…"
                    aria-label="Custom engine slug"
                    spellCheck={false}
                  />
                  <button type="submit" disabled={!customSlugInput.trim()}>
                    Add
                  </button>
                  {engineOptions.length > 0 && (
                    <button
                      type="button"
                      className="sf-custom-slug-cancel"
                      onClick={() => {
                        setShowCustomSlugForm(false);
                        setCustomSlugInput("");
                      }}
                    >
                      Cancel
                    </button>
                  )}
                </form>
              )}

              {enginesError && (
                <div className="sf-hero-notice" role="status">
                  <span>{enginesError}</span>
                  <button type="button" onClick={handleSwitchApiPreset}>
                    Try{" "}
                    {activeApiBase === DEFAULT_STOREFRONT_API_BASE_URL
                      ? "/admin-api"
                      : DEFAULT_STOREFRONT_API_BASE_URL}
                  </button>
                </div>
              )}
            </div>
          }
        />
      </section>

      {/* Lightweight Collapsible Status & Embed Snippet Strip */}
      <section className="panel sf-status-strip" aria-label="Search Status and Embed Snippet">
        <div className="sf-status-summary">
          <div className="sf-status-engines">
            <span className="sf-status-label">Active engines</span>
            {selectedSlugs.length === 0 ? (
              <span className="sf-status-empty">None selected</span>
            ) : (
              selectedSlugs.map((slug) => {
                const outcome = outcomeBySlug.get(slug);
                const label = formatEngineLabel(slug, engineLabelMap);
                const isErr = outcome?.status === "rejected";
                return (
                  <span
                    key={slug}
                    className={`sf-telemetry-pill ${
                      isErr ? "is-error" : outcome ? "is-ok" : ""
                    }`}
                    title={isErr ? outcome?.error : slug}
                  >
                    <strong>{label}</strong>
                    {outcome ? (
                      isErr ? (
                        <span className="sf-telemetry-meta">error</span>
                      ) : (
                        <span className="sf-telemetry-meta">
                          {(outcome.response?.total_count ?? 0).toLocaleString()} ·{" "}
                          {outcome.latencyMs.toFixed(0)} ms
                        </span>
                      )
                    ) : (
                      <span className="sf-telemetry-meta">{slug}</span>
                    )}
                  </span>
                );
              })
            )}
            {lastResult && (
              <span className="sf-telemetry-total">
                Total: {lastResult.totalCount.toLocaleString()} ({lastResult.totalLatencyMs.toFixed(0)}{" "}
                ms)
              </span>
            )}
          </div>

          <div className="sf-status-actions">
            <code className="sf-inline-snippet" title={inlineSnippet}>
              {inlineSnippet}
            </code>
            <button
              type="button"
              className="secondary-button sf-strip-btn"
              onClick={() => void handleCopySnippet(fullSnippet)}
            >
              {copiedSnippet ? "Copied" : "Copy JSX"}
            </button>
            <button
              type="button"
              className="secondary-button sf-strip-btn"
              aria-expanded={inspectorOpen}
              onClick={() => setInspectorOpen((open) => !open)}
            >
              {inspectorOpen ? "Hide Details" : "Details"}
            </button>
          </div>
        </div>

        {inspectorOpen && (
          <div className="sf-status-drawer">
            <div className="sf-status-drawer-col">
              <div className="sf-code-header">
                <span>Drop-in Component Snippet</span>
                <button
                  type="button"
                  className="btn-ghost"
                  style={{ padding: "2px 8px", fontSize: 11 }}
                  onClick={() => void handleCopySnippet(fullSnippet)}
                >
                  {copiedSnippet ? "Copied" : "Copy"}
                </button>
              </div>
              <pre className="sf-code-box">{fullSnippet}</pre>
            </div>

            <div className="sf-status-drawer-col">
              <div className="sf-code-header">
                <span>Public API Endpoint</span>
                <button
                  type="button"
                  className="btn-ghost"
                  style={{ padding: "2px 8px", fontSize: 11 }}
                  onClick={handleSwitchApiPreset}
                >
                  Use{" "}
                  {activeApiBase === DEFAULT_STOREFRONT_API_BASE_URL
                    ? "/admin-api"
                    : "127.0.0.1:8000"}
                </button>
              </div>
              <form className="sf-api-base-row" onSubmit={handleApplyApiBase}>
                <input
                  type="text"
                  value={apiBaseInput}
                  onChange={(e) => setApiBaseInput(e.target.value)}
                  placeholder={DEFAULT_STOREFRONT_API_BASE_URL}
                  aria-label="Search API Base URL"
                  spellCheck={false}
                />
                <button type="submit" className="secondary-button">
                  Apply
                </button>
              </form>
              <div className="sf-endpoint-hint">
                Calls <code>GET {activeApiBase}/api/platform/categories</code> and parallel{" "}
                <code>POST {activeApiBase}/api/platform/search</code> with{" "}
                <code>credentials: &quot;omit&quot;</code>.
              </div>
            </div>
          </div>
        )}
      </section>
    </div>
  );
}

import type {
  PlatformCategoryRecord,
  PlatformSearchResponse,
  PlatformTestFeedbackItem,
  PlatformTestFeedbackUpsertRequest,
} from "../lib/search-api";
import {
  buildTestFeedbackKey,
  findSavedTestFeedbackForResult,
  type ResultTestFeedbackDraft,
  type ResultTestFeedbackStatus,
} from "../lib/engine-testing-state";
import { buildResultFieldEntries } from "../lib/search-result-format";

export interface PlatformSearchResultsProps {
  searchResult: PlatformSearchResponse;
  selectedRecord?: PlatformCategoryRecord | null;
  searchDurationMs: number | null;
  showQueryPlanJson: boolean;
  onToggleQueryPlanJson: () => void;
  expandedDocRawIds: Record<string, boolean>;
  onToggleDocRawJson: (docId: string) => void;
  testPage: number;
  totalTestPages: number;
  searching: boolean;
  onPageChange: (page: number) => void;
  savedTestFeedbackItems?: PlatformTestFeedbackItem[];
  testFeedbackDrafts?: Record<string, ResultTestFeedbackDraft>;
  testFeedbackSubmitting?: Record<string, boolean>;
  testFeedbackStatus?: Record<string, ResultTestFeedbackStatus>;
  testFeedbackErrors?: Record<string, string>;
  onTestFeedbackDraftChange?: (key: string, draft: ResultTestFeedbackDraft) => void;
  onSubmitTestFeedback?: (payload: PlatformTestFeedbackUpsertRequest) => void | Promise<void>;
}

function pretty(value: unknown): string {
  return JSON.stringify(value, null, 2);
}

export default function PlatformSearchResults({
  searchResult,
  selectedRecord,
  searchDurationMs,
  showQueryPlanJson,
  onToggleQueryPlanJson,
  expandedDocRawIds,
  onToggleDocRawJson,
  testPage,
  totalTestPages,
  searching,
  onPageChange,
  savedTestFeedbackItems,
  testFeedbackDrafts,
  testFeedbackSubmitting,
  testFeedbackStatus,
  testFeedbackErrors,
  onTestFeedbackDraftChange,
  onSubmitTestFeedback,
}: PlatformSearchResultsProps) {
  const configuredFields = selectedRecord?.config.fields;
  const isDraftPreview = Boolean(searchResult.is_draft_preview);

  return (
    <div className="platform-results">
      {isDraftPreview && (
        <div className="draft-preview-banner" role="status">
          <span className="badge badge-warn">DRAFT PREVIEW (UNSAVED)</span>
          <span>
            Dry-run results evaluated against your unsaved editor draft — live config,
            versions, cache, and KPIs were not modified
            {searchResult.reused_live_index !== undefined
              ? searchResult.reused_live_index
                ? " (reused warm live index)."
                : " (built ephemeral preview index in memory)."
              : "."}
          </span>
        </div>
      )}
      <div className="platform-result-summary">
        <div className="platform-result-summary-meta">
          <strong>
            {searchResult.total_count.toLocaleString()}{" "}
            {searchResult.total_count === 1 ? "match" : "matches"}
          </strong>
          {isDraftPreview && (
            <span className="badge badge-warn">Unsaved Draft</span>
          )}
          <span className="platform-result-summary-detail">
            in <code className="code-pill">{searchResult.category}</code>
            {selectedRecord ? ` (${selectedRecord.config.display_name})` : ""}
            {" · "}
            {isDraftPreview
              ? `draft over cfg v${searchResult.config_version}`
              : `config v${searchResult.config_version}`}
            {" · "}index v{searchResult.index_version}
            {searchDurationMs !== null ? ` · ${searchDurationMs} ms` : ""}
          </span>
        </div>
        <button
          type="button"
          className="secondary-button"
          aria-expanded={showQueryPlanJson}
          onClick={onToggleQueryPlanJson}
        >
          {showQueryPlanJson ? "Hide Plan JSON" : "Inspect Raw Query Plan"}
        </button>
      </div>

      <div className="query-plan-box">
        <div className="query-plan-header">
          <strong>Query Understanding &amp; Execution Plan</strong>
          <span
            className={`badge ${searchResult.query_plan.query_type === "field_guided" ? "badge-ok" : "badge-info"}`}
          >
            {searchResult.query_plan.query_type}
          </span>
        </div>
        <p className="query-plan-explanation">
          {searchResult.query_plan.explanation}
        </p>
        <div className="query-plan-grid">
          <div className="query-plan-cell">
            <span>Normalised Query</span>
            <code>{searchResult.query_understanding.normalised_query}</code>
          </div>
          <div className="query-plan-cell">
            <span>Lexical Query</span>
            <code>{searchResult.query_plan.lexical_query}</code>
          </div>
          <div className="query-plan-cell">
            <span>Expanded Lexical Query</span>
            <code>{searchResult.query_plan.expanded_lexical_query}</code>
          </div>
          <div className="query-plan-cell">
            <span>Candidates &amp; Eligibility</span>
            <code>
              eligible: {searchResult.query_plan.eligible_document_count ?? "—"} · lex:{" "}
              {searchResult.query_plan.lexical_candidates ?? "—"} · sem kept:{" "}
              {searchResult.query_plan.semantic_candidates_kept ?? "—"} (rejected:{" "}
              {searchResult.query_plan.semantic_candidates_rejected ?? 0})
            </code>
          </div>
        </div>

        {Object.keys(searchResult.query_plan.matched_aliases || {}).length > 0 && (
          <div className="query-plan-tags">
            <span>Matched Aliases:</span>
            {Object.entries(searchResult.query_plan.matched_aliases).map(
              ([field, aliases]) => (
                <span className="badge badge-info" key={field}>
                  {field}: {aliases.join(", ")}
                </span>
              ),
            )}
          </div>
        )}
        {Object.keys(searchResult.query_plan.matched_values || {}).length > 0 && (
          <div className="query-plan-tags">
            <span>Recognized Field Values:</span>
            {Object.entries(searchResult.query_plan.matched_values).map(
              ([field, vals]) => (
                <span className="badge badge-ok" key={field}>
                  {field}: {vals.join(", ")}
                </span>
              ),
            )}
          </div>
        )}
        {(searchResult.query_plan.synonym_expansions || []).length > 0 && (
          <div className="query-plan-tags">
            <span>Synonym Expansions:</span>
            {searchResult.query_plan.synonym_expansions.map((exp) => (
              <span className="badge badge-warn" key={exp.matched_term}>
                {exp.matched_term} → {exp.alternatives.join(", ")}
              </span>
            ))}
          </div>
        )}
        {showQueryPlanJson && (
          <pre className="raw-json">{pretty(searchResult.query_plan)}</pre>
        )}
      </div>

      {searchResult.data.length > 0 ? (
        <div className="platform-result-list" role="list" aria-label="Search Results">
          {searchResult.data.map((item, idx) => {
            const rank = (testPage - 1) * searchResult.page_size + idx + 1;
            const sig = item.ranking_signals;
            const showRawDoc = Boolean(expandedDocRawIds[item.id]);
            const fieldEntries = buildResultFieldEntries(
              item.fields,
              configuredFields,
              item.matched_fields,
            );
            const feedbackKey = buildTestFeedbackKey({
              query: searchResult.query,
              documentId: item.id,
              configVersion: searchResult.config_version,
              indexVersion: searchResult.index_version,
            });
            const savedItem = findSavedTestFeedbackForResult(savedTestFeedbackItems, {
              categoryId: searchResult.category,
              query: searchResult.query,
              documentId: item.id,
              configVersion: searchResult.config_version,
              indexVersion: searchResult.index_version,
            });
            const draft = testFeedbackDrafts?.[feedbackKey];
            const currentVerdict: boolean | null =
              draft !== undefined ? draft.isRelevant : savedItem ? savedItem.is_relevant : null;
            const currentNote: string =
              draft !== undefined ? draft.note : (savedItem?.note ?? "");
            const isSubmitting = Boolean(testFeedbackSubmitting?.[feedbackKey]);
            const status: ResultTestFeedbackStatus =
              testFeedbackStatus?.[feedbackKey] ?? (savedItem ? "saved" : "idle");
            const errorMsg = testFeedbackErrors?.[feedbackKey] ?? "";

            const submitEvaluation = (isRelevant: boolean, noteText: string) => {
              if (!onSubmitTestFeedback) return;
              void onSubmitTestFeedback({
                query: searchResult.query,
                document_id: item.id,
                is_relevant: isRelevant,
                note: noteText.trim() || null,
                result_rank: rank,
                result_score: item.score,
                config_version: searchResult.config_version,
                index_version: searchResult.index_version,
              });
            };

            return (
              <article
                className="platform-result-item"
                key={item.id}
                role="listitem"
              >
                <div className="platform-result-body">
                  <div className="platform-result-top">
                    <div className="platform-result-header">
                      <span className="rank-badge" aria-label={`Rank ${rank}`}>
                        #{rank}
                      </span>
                      <div className="platform-result-title-group">
                        <h3 className="platform-result-title">
                          {item.title || "(Untitled Document)"}
                        </h3>
                        <div className="platform-result-id-row">
                          <span className="doc-id-label">Document ID</span>
                          <code className="doc-id-code">{item.id}</code>
                        </div>
                      </div>
                    </div>

                    <div className="platform-score-col" aria-label={`Final Score ${item.score.toFixed(1)}`}>
                      <strong className="platform-score-value">
                        {item.score.toFixed(1)}
                      </strong>
                      <span className="platform-score-label">Final Score</span>
                    </div>
                  </div>

                  <div className="platform-diagnostics">
                    <div className="signal-pills-row">
                      <span className="badge badge-info">
                        Matched Fields:{" "}
                        {item.exact_identifier_match
                          ? "document_id (Exact ID)"
                          : item.matched_fields.join(", ") || "Semantic Only"}
                      </span>
                      <span className="badge badge-muted">
                        Lexical: {item.lexical_score.toFixed(1)} pts (rank #
                        {sig?.lexical_rank ?? "—"})
                      </span>
                      <span className="badge badge-muted">
                        Semantic: {item.semantic_score.toFixed(1)} pts (rank #
                        {sig?.semantic_rank ?? "—"})
                      </span>
                      {sig && (
                        <>
                          <span className="badge badge-muted">
                            BM25F Raw: {sig.bm25f_raw.toFixed(2)}
                          </span>
                          <span className="badge badge-muted">
                            Coverage: {(sig.query_term_coverage * 100).toFixed(0)}%
                          </span>
                          <span className="badge badge-muted">
                            Fused RRF: {sig.rank_fusion_score.toFixed(1)}
                          </span>
                        </>
                      )}
                      {item.preferred_filter_bonus ? (
                        <span className="badge badge-ok">
                          Constraint Boost: +{item.preferred_filter_bonus.toFixed(1)}
                        </span>
                      ) : null}
                      {sig?.term_boost ? (
                        <span
                          className={`badge ${sig.term_boost > 0 ? "badge-ok" : "badge-danger"}`}
                          title={(sig.matched_term_boosts || [])
                            .map(
                              (m) =>
                                `"${m.term}" (${m.field_key ?? m.matched_fields.join(",")}): ${m.boost >= 0 ? "+" : ""}${m.boost}`,
                            )
                            .join(" · ")}
                        >
                          Term Boost: {sig.term_boost > 0 ? "+" : ""}
                          {sig.term_boost.toFixed(1)}
                        </span>
                      ) : null}
                    </div>

                    {sig &&
                      (sig.matched_terms.length > 0 || sig.missing_terms.length > 0) && (
                        <div className="term-evidence-row">
                          <span className="term-evidence-label">Term Evidence</span>
                          {sig.matched_terms.map((t) => (
                            <span className="badge badge-ok" key={`m-${t}`}>
                              ✓ {t}
                            </span>
                          ))}
                          {sig.missing_terms.map((t) => (
                            <span className="badge badge-warn" key={`x-${t}`}>
                              ✗ missing: {t}
                            </span>
                          ))}
                        </div>
                      )}
                  </div>

                  {fieldEntries.length > 0 ? (
                    <dl className="doc-fields-grid">
                      {fieldEntries.map((entry) => (
                        <div
                          className={`doc-field-cell${entry.isWide ? " doc-field-cell-wide" : ""}${entry.isMatched ? " doc-field-cell-matched" : ""}`}
                          key={entry.key}
                        >
                          <dt className="doc-field-key" title={entry.key}>
                            <span>{entry.label}</span>
                            {entry.isMatched && (
                              <span className="doc-field-match-tag">Matched</span>
                            )}
                          </dt>
                          <dd className="doc-field-val">{entry.value}</dd>
                        </div>
                      ))}
                    </dl>
                  ) : (
                    <div className="doc-fields-empty">
                      No displayable document fields returned for this result.
                    </div>
                  )}

                  <div className="platform-feedback-actions">
                    {isDraftPreview ? (
                      <span className="draft-preview-eval-note">
                        Draft preview — save configuration to record tester evaluations
                        against a persisted version.
                      </span>
                    ) : (
                      <div
                        className="test-eval-bar"
                        role="group"
                        aria-label={`Tester evaluation for result #${rank}`}
                      >
                        <div className="test-eval-verdict-group">
                          <button
                            type="button"
                            className={`test-eval-btn test-eval-relevant${currentVerdict === true ? " active" : ""}`}
                            aria-pressed={currentVerdict === true}
                            disabled={isSubmitting || !onSubmitTestFeedback}
                            onClick={() => submitEvaluation(true, currentNote)}
                          >
                            Relevant
                          </button>
                          <button
                            type="button"
                            className={`test-eval-btn test-eval-not-relevant${currentVerdict === false ? " active" : ""}`}
                            aria-pressed={currentVerdict === false}
                            disabled={isSubmitting || !onSubmitTestFeedback}
                            onClick={() => submitEvaluation(false, currentNote)}
                          >
                            Not Relevant
                          </button>
                        </div>
                        <div className="test-eval-note-group">
                          <input
                            type="text"
                            className="test-eval-note-input"
                            maxLength={1000}
                            aria-label={`Evaluation note for result #${rank}`}
                            placeholder="Optional note on why this result fits or misses..."
                            value={currentNote}
                            disabled={isSubmitting || !onSubmitTestFeedback}
                            onChange={(e) =>
                              onTestFeedbackDraftChange?.(feedbackKey, {
                                isRelevant: currentVerdict,
                                note: e.target.value,
                              })
                            }
                            onKeyDown={(e) => {
                              if (
                                e.key === "Enter" &&
                                currentVerdict !== null &&
                                !isSubmitting
                              ) {
                                e.preventDefault();
                                submitEvaluation(currentVerdict, currentNote);
                              }
                            }}
                          />
                          <button
                            type="button"
                            className="secondary-button test-eval-save-btn"
                            disabled={
                              isSubmitting ||
                              currentVerdict === null ||
                              !onSubmitTestFeedback
                            }
                            title={
                              currentVerdict === null
                                ? "Select Relevant or Not Relevant before saving a note"
                                : "Save evaluation and note"
                            }
                            onClick={() => {
                              if (currentVerdict !== null) {
                                submitEvaluation(currentVerdict, currentNote);
                              }
                            }}
                          >
                            {isSubmitting ? "Saving…" : "Save"}
                          </button>
                        </div>
                        {isSubmitting ? (
                          <span className="test-eval-status saving" role="status">
                            Saving…
                          </span>
                        ) : errorMsg ? (
                          <span className="test-eval-status error" role="alert">
                            {errorMsg}
                          </span>
                        ) : status === "saved" ? (
                          <span className="test-eval-status saved" role="status">
                            Saved
                          </span>
                        ) : null}
                      </div>
                    )}
                    <div className="platform-result-meta-actions">
                      <span className="platform-result-engine-meta">
                        Engine: <code className="code-pill">{item.category}</code>
                      </span>
                      <button
                        type="button"
                        className="secondary-button platform-raw-toggle-btn"
                        aria-expanded={showRawDoc}
                        onClick={() => onToggleDocRawJson(item.id)}
                      >
                        {showRawDoc ? "Hide Raw JSON" : "Raw JSON"}
                      </button>
                    </div>
                  </div>

                  {showRawDoc && <pre className="raw-json">{pretty(item)}</pre>}
                </div>
              </article>
            );
          })}
        </div>
      ) : (
        <div className="empty-state compact">
          <h3>No Matching Documents</h3>
          <p>No matching documents returned for this query and filter combination.</p>
        </div>
      )}

      {totalTestPages > 1 && (
        <div className="results-footer">
          <span>
            Page {testPage} of {totalTestPages} (
            {searchResult.total_count.toLocaleString()} total matches)
          </span>
          <div className="pagination-controls">
            <button
              type="button"
              className="secondary-button"
              disabled={testPage <= 1 || searching}
              onClick={() => onPageChange(testPage - 1)}
            >
              ← Previous
            </button>
            <button
              type="button"
              className="secondary-button"
              disabled={testPage >= totalTestPages || searching}
              onClick={() => onPageChange(testPage + 1)}
            >
              Next →
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

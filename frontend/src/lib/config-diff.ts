import type {
  PlatformCategoryConfig,
  PlatformFieldConfig,
  PlatformSourceFilter,
  PlatformTermBoostRule,
} from "./search-api.ts";

export type ConfigDiffSection =
  | "metadata"
  | "status"
  | "source"
  | "fields"
  | "synonyms"
  | "rules"
  | "instructions"
  | "term_boosts";

export interface ConfigDiffChange {
  section: ConfigDiffSection;
  kind: "added" | "removed" | "changed";
  label: string;
  before?: string;
  after?: string;
  requiresIndexRebuild: boolean;
}

export interface CategoryConfigDiffSummary {
  changes: ConfigDiffChange[];
  hasChanges: boolean;
  requiresIndexRebuild: boolean;
}

export interface FullEditorDraftSnapshot {
  categoryId: string;
  displayName: string;
  description: string;
  active: boolean;
  publicSearchEnabled: boolean;
  sourceType: "sqlserver" | "push";
  connectionEnv: string;
  schema: string;
  table: string;
  idColumn: string;
  maxRecords: number;
  sourceFilters: PlatformSourceFilter[];
  fields: PlatformFieldConfig[];
  synonymText: string;
  instructions: string;
  termBoosts: PlatformTermBoostRule[];
  rules: {
    lexical_enabled: boolean;
    semantic_enabled: boolean;
    semantic_min_score: number;
    semantic_high_confidence_score: number;
    semantic_candidate_limit: number;
    lexical_weight: number;
    semantic_weight: number;
  };
}

export function normalizeTermBoostTerm(term: string): string {
  const tokens = term.toLowerCase().match(/[a-z0-9]+(?:[+#]+)?/g) ?? [];
  return tokens.join(" ");
}

export function validateTermBoostRules(
  rules: PlatformTermBoostRule[],
  fields: PlatformFieldConfig[],
): { validRules: PlatformTermBoostRule[]; errors: string[] } {
  const fieldKeys = new Set(fields.map((f) => f.key.trim().toLowerCase()));
  const seen = new Set<string>();
  const errors: string[] = [];
  const validRules: PlatformTermBoostRule[] = [];

  rules.forEach((rule, index) => {
    const cleanedTerm = rule.term.trim();
    const cleanedFieldKey = rule.field_key ? rule.field_key.trim().toLowerCase() : null;
    if (!cleanedTerm) {
      errors.push(`Boost rule #${index + 1} requires a non-empty term`);
      return;
    }
    const normalizedTerm = normalizeTermBoostTerm(cleanedTerm);
    if (!normalizedTerm) {
      errors.push(`Boost rule #${index + 1} ("${cleanedTerm}") must include a letter or number`);
      return;
    }
    if (!Number.isFinite(rule.boost) || rule.boost < -20 || rule.boost > 20) {
      errors.push(`Boost rule #${index + 1} ("${cleanedTerm}") boost must be between -20 and 20`);
      return;
    }
    if (cleanedFieldKey && !fieldKeys.has(cleanedFieldKey)) {
      errors.push(
        `Boost rule #${index + 1} ("${cleanedTerm}") references unknown field "${cleanedFieldKey}"`,
      );
      return;
    }
    const dedupKey = `${normalizedTerm}|${cleanedFieldKey ?? "*"}`;
    if (seen.has(dedupKey)) {
      errors.push(
        `Duplicate boost rule for "${cleanedTerm}"` +
          (cleanedFieldKey ? ` on field "${cleanedFieldKey}"` : " across all fields"),
      );
      return;
    }
    seen.add(dedupKey);
    validRules.push({
      term: cleanedTerm,
      boost: Number(rule.boost),
      field_key: cleanedFieldKey,
    });
  });

  return { validRules, errors };
}

function normalizeFieldForDraft(field: PlatformFieldConfig): PlatformFieldConfig {
  const searchable = Boolean(field.searchable);
  const filterable = Boolean(field.filterable);
  const dataType = field.data_type ?? "text";
  const rawMode = field.query_filter_mode ?? "none";
  const queryFilterMode = !filterable
    ? "none"
    : rawMode === "required" && ["integer", "number", "date"].includes(dataType)
      ? "preferred"
      : rawMode;

  return {
    key: field.key,
    source_column: field.source_column,
    label: field.label,
    role: field.role,
    weight: Number(field.weight),
    searchable,
    semantic: searchable ? Boolean(field.semantic) : false,
    aliases: [...(field.aliases || [])],
    filterable,
    public_visible: field.public_visible ?? true,
    data_type: dataType,
    query_filter_mode: queryFilterMode,
    query_match: field.query_match ?? "all",
  };
}

/**
 * Extract the COMPLETE editor state from any CategoryConfig (live or historical).
 * Used by both Edit Engine and History -> "Load into Draft" so no field is dropped.
 */
export function extractFullDraftFromConfig(
  config: PlatformCategoryConfig,
): FullEditorDraftSnapshot {
  const sqlSource = config.source.type === "sqlserver" ? config.source : null;
  return {
    categoryId: config.category_id,
    displayName: config.display_name,
    description: config.description || "",
    active: Boolean(config.active),
    publicSearchEnabled: Boolean(config.public_search_enabled),
    sourceType: config.source.type,
    connectionEnv: sqlSource ? sqlSource.connection_env : "",
    schema: sqlSource ? sqlSource.schema : "dbo",
    table: sqlSource ? sqlSource.table : "",
    idColumn: sqlSource ? sqlSource.id_column : "",
    maxRecords: sqlSource ? sqlSource.max_records : 50000,
    sourceFilters: sqlSource
      ? (sqlSource.filters || []).map((filter) => ({
          ...filter,
          values: [...(filter.values || [])],
        }))
      : [],
    fields: (config.fields || []).map(normalizeFieldForDraft),
    synonymText: (config.synonyms || [])
      .map((group) => group.terms.join(", "))
      .join("\n"),
    instructions: config.instructions || "",
    termBoosts: (config.term_boosts || []).map((rule) => ({
      term: rule.term,
      boost: Number(rule.boost),
      field_key: rule.field_key ?? null,
    })),
    rules: {
      lexical_enabled: Boolean(config.rules.lexical_enabled),
      semantic_enabled: Boolean(config.rules.semantic_enabled),
      semantic_min_score: Number(config.rules.semantic_min_score),
      semantic_high_confidence_score: Number(
        config.rules.semantic_high_confidence_score ?? 75,
      ),
      semantic_candidate_limit: Number(config.rules.semantic_candidate_limit),
      lexical_weight: Number(config.rules.lexical_weight),
      semantic_weight: Number(config.rules.semantic_weight),
    },
  };
}

function formatSourceSummary(source: PlatformCategoryConfig["source"]): string {
  if (source.type === "push") return "push";
  const filterCount = source.filters?.length ?? 0;
  return `sqlserver:${source.connection_env} ${source.schema}.${source.table} (id=${source.id_column}, max=${source.max_records}, filters=${filterCount})`;
}

function normalizeSynonymKey(terms: string[]): string {
  return [...terms]
    .map((t) => t.trim().toLowerCase().replace(/\s+/g, " "))
    .filter(Boolean)
    .sort()
    .join(", ");
}

function normalizeBoostKey(rule: PlatformTermBoostRule): string {
  return `${normalizeTermBoostTerm(rule.term)}|${rule.field_key ? rule.field_key.trim().toLowerCase() : "*"}`;
}

function formatBoostLabel(rule: PlatformTermBoostRule): string {
  const scope = rule.field_key ? `field:${rule.field_key}` : "all fields";
  const sign = rule.boost >= 0 ? "+" : "";
  return `"${rule.term}" (${scope}): ${sign}${rule.boost}`;
}

/**
 * Compute a structured, section-by-section diff between two CategoryConfig snapshots.
 * Flags whether any change affects index structure (requiring IndexVersion bump & rebuild).
 */
export function computeCategoryConfigDiff(
  baseConfig: PlatformCategoryConfig,
  targetConfig: PlatformCategoryConfig,
): CategoryConfigDiffSummary {
  const changes: ConfigDiffChange[] = [];

  // 1. Metadata
  if (baseConfig.display_name !== targetConfig.display_name) {
    changes.push({
      section: "metadata",
      kind: "changed",
      label: "Display Name",
      before: baseConfig.display_name,
      after: targetConfig.display_name,
      requiresIndexRebuild: false,
    });
  }
  const baseDesc = (baseConfig.description || "").trim();
  const targetDesc = (targetConfig.description || "").trim();
  if (baseDesc !== targetDesc) {
    changes.push({
      section: "metadata",
      kind: !baseDesc ? "added" : !targetDesc ? "removed" : "changed",
      label: "Description",
      before: baseDesc || "(empty)",
      after: targetDesc || "(empty)",
      requiresIndexRebuild: false,
    });
  }

  // 2. Status & access flags
  if (Boolean(baseConfig.active) !== Boolean(targetConfig.active)) {
    changes.push({
      section: "status",
      kind: "changed",
      label: "Engine Active Status",
      before: baseConfig.active ? "Active" : "Disabled",
      after: targetConfig.active ? "Active" : "Disabled",
      requiresIndexRebuild: false,
    });
  }
  if (
    Boolean(baseConfig.public_search_enabled) !==
    Boolean(targetConfig.public_search_enabled)
  ) {
    changes.push({
      section: "status",
      kind: "changed",
      label: "Public Search Access",
      before: baseConfig.public_search_enabled ? "Public" : "Private",
      after: targetConfig.public_search_enabled ? "Public" : "Private",
      requiresIndexRebuild: false,
    });
  }

  // 3. Source configuration (structural -> index rebuild)
  if (JSON.stringify(baseConfig.source) !== JSON.stringify(targetConfig.source)) {
    changes.push({
      section: "source",
      kind: "changed",
      label: "Data Source",
      before: formatSourceSummary(baseConfig.source),
      after: formatSourceSummary(targetConfig.source),
      requiresIndexRebuild: true,
    });
  }

  // 4. Fields
  const baseFields = new Map(
    (baseConfig.fields || []).map((f) => [f.key, normalizeFieldForDraft(f)]),
  );
  const targetFields = new Map(
    (targetConfig.fields || []).map((f) => [f.key, normalizeFieldForDraft(f)]),
  );

  for (const [key, field] of targetFields) {
    if (!baseFields.has(key)) {
      changes.push({
        section: "fields",
        kind: "added",
        label: `Field "${key}"`,
        after: `${field.source_column} (${field.role}, weight=${field.weight})`,
        requiresIndexRebuild: true,
      });
    }
  }
  for (const [key, field] of baseFields) {
    if (!targetFields.has(key)) {
      changes.push({
        section: "fields",
        kind: "removed",
        label: `Field "${key}"`,
        before: `${field.source_column} (${field.role}, weight=${field.weight})`,
        requiresIndexRebuild: true,
      });
    }
  }
  for (const [key, beforeField] of baseFields) {
    const afterField = targetFields.get(key);
    if (!afterField) continue;

    const structuralProps: Array<{
      prop: keyof PlatformFieldConfig;
      name: string;
    }> = [
      { prop: "source_column", name: "source_column" },
      { prop: "role", name: "role" },
      { prop: "searchable", name: "searchable" },
      { prop: "semantic", name: "semantic" },
      { prop: "filterable", name: "filterable" },
      { prop: "data_type", name: "data_type" },
    ];
    const queryTimeProps: Array<{
      prop: keyof PlatformFieldConfig;
      name: string;
    }> = [
      { prop: "label", name: "label" },
      { prop: "weight", name: "weight" },
      { prop: "public_visible", name: "public_visible" },
      { prop: "query_filter_mode", name: "query_filter_mode" },
      { prop: "query_match", name: "query_match" },
    ];

    for (const { prop, name } of structuralProps) {
      if (beforeField[prop] !== afterField[prop]) {
        changes.push({
          section: "fields",
          kind: "changed",
          label: `Field "${key}".${name}`,
          before: String(beforeField[prop]),
          after: String(afterField[prop]),
          requiresIndexRebuild: true,
        });
      }
    }
    for (const { prop, name } of queryTimeProps) {
      if (beforeField[prop] !== afterField[prop]) {
        changes.push({
          section: "fields",
          kind: "changed",
          label: `Field "${key}".${name}`,
          before: String(beforeField[prop]),
          after: String(afterField[prop]),
          requiresIndexRebuild: false,
        });
      }
    }

    const beforeAliases = [...beforeField.aliases].sort().join(", ");
    const afterAliases = [...afterField.aliases].sort().join(", ");
    if (beforeAliases !== afterAliases) {
      changes.push({
        section: "fields",
        kind: "changed",
        label: `Field "${key}".aliases`,
        before: beforeAliases || "(none)",
        after: afterAliases || "(none)",
        requiresIndexRebuild: false,
      });
    }
  }

  // 5. Synonyms
  const baseSynonyms = new Set(
    (baseConfig.synonyms || []).map((g) => normalizeSynonymKey(g.terms)),
  );
  const targetSynonyms = new Set(
    (targetConfig.synonyms || []).map((g) => normalizeSynonymKey(g.terms)),
  );
  for (const group of targetSynonyms) {
    if (!baseSynonyms.has(group)) {
      changes.push({
        section: "synonyms",
        kind: "added",
        label: "Synonym Group",
        after: group,
        requiresIndexRebuild: false,
      });
    }
  }
  for (const group of baseSynonyms) {
    if (!targetSynonyms.has(group)) {
      changes.push({
        section: "synonyms",
        kind: "removed",
        label: "Synonym Group",
        before: group,
        requiresIndexRebuild: false,
      });
    }
  }

  // 6. Retrieval & fusion rules
  const baseRules = {
    lexical_enabled: Boolean(baseConfig.rules.lexical_enabled),
    semantic_enabled: Boolean(baseConfig.rules.semantic_enabled),
    semantic_min_score: Number(baseConfig.rules.semantic_min_score),
    semantic_high_confidence_score: Number(
      baseConfig.rules.semantic_high_confidence_score ?? 75,
    ),
    semantic_candidate_limit: Number(baseConfig.rules.semantic_candidate_limit),
    lexical_weight: Number(baseConfig.rules.lexical_weight),
    semantic_weight: Number(baseConfig.rules.semantic_weight),
  };
  const targetRules = {
    lexical_enabled: Boolean(targetConfig.rules.lexical_enabled),
    semantic_enabled: Boolean(targetConfig.rules.semantic_enabled),
    semantic_min_score: Number(targetConfig.rules.semantic_min_score),
    semantic_high_confidence_score: Number(
      targetConfig.rules.semantic_high_confidence_score ?? 75,
    ),
    semantic_candidate_limit: Number(targetConfig.rules.semantic_candidate_limit),
    lexical_weight: Number(targetConfig.rules.lexical_weight),
    semantic_weight: Number(targetConfig.rules.semantic_weight),
  };
  (Object.keys(baseRules) as Array<keyof typeof baseRules>).forEach((ruleKey) => {
    if (baseRules[ruleKey] !== targetRules[ruleKey]) {
      changes.push({
        section: "rules",
        kind: "changed",
        label: `Rule "${ruleKey}"`,
        before: String(baseRules[ruleKey]),
        after: String(targetRules[ruleKey]),
        requiresIndexRebuild: false,
      });
    }
  });

  // 7. Instructions
  const baseInstr = (baseConfig.instructions || "").trim();
  const targetInstr = (targetConfig.instructions || "").trim();
  if (baseInstr !== targetInstr) {
    changes.push({
      section: "instructions",
      kind: !baseInstr ? "added" : !targetInstr ? "removed" : "changed",
      label: "Engine Search Instructions",
      before: baseInstr || "(none)",
      after: targetInstr || "(none)",
      requiresIndexRebuild: false,
    });
  }

  // 8. Term boosts
  const baseBoosts = new Map(
    (baseConfig.term_boosts || []).map((r) => [normalizeBoostKey(r), r]),
  );
  const targetBoosts = new Map(
    (targetConfig.term_boosts || []).map((r) => [normalizeBoostKey(r), r]),
  );
  for (const [k, rule] of targetBoosts) {
    if (!baseBoosts.has(k)) {
      changes.push({
        section: "term_boosts",
        kind: "added",
        label: "Term Boost",
        after: formatBoostLabel(rule),
        requiresIndexRebuild: false,
      });
    }
  }
  for (const [k, rule] of baseBoosts) {
    if (!targetBoosts.has(k)) {
      changes.push({
        section: "term_boosts",
        kind: "removed",
        label: "Term Boost",
        before: formatBoostLabel(rule),
        requiresIndexRebuild: false,
      });
    }
  }
  for (const [k, beforeRule] of baseBoosts) {
    const afterRule = targetBoosts.get(k);
    if (!afterRule) continue;
    if (Number(beforeRule.boost) !== Number(afterRule.boost)) {
      changes.push({
        section: "term_boosts",
        kind: "changed",
        label: `Term Boost "${afterRule.term}"${afterRule.field_key ? ` (${afterRule.field_key})` : ""}`,
        before: `${beforeRule.boost >= 0 ? "+" : ""}${beforeRule.boost}`,
        after: `${afterRule.boost >= 0 ? "+" : ""}${afterRule.boost}`,
        requiresIndexRebuild: false,
      });
    }
  }

  return {
    changes,
    hasChanges: changes.length > 0,
    requiresIndexRebuild: changes.some((c) => c.requiresIndexRebuild),
  };
}

/**
 * The strategy brain's ledger as the Brain Lab reads it: the five `/api/brain` responses
 * (shapes from .superpowers/sdd/2026-12-17-strategy-brain/api-contract.md) and the page's
 * pure view logic. Nothing here computes a result: every number comes from the ledger.
 *
 * shortcut: DTOs are hand-declared because shared/generated/api.ts was not regenerated
 * with the brain routes; replace them with Schemas[...] after `npm run gen:api`.
 */

export type RuleValue = string | number | boolean | null | string[];

/** Exactly `RuleSet.to_dict()`. */
export interface RuleSetDto {
  strategy_id: string;
  params: Record<string, number | string | boolean>;
  side: string;
  regime_filter: string;
  vwap_side: string;
  entry_window: string[];
  /** Decimal strings as the backend emits them ("1.5"), shown as given. */
  gap_max_pct: string | null;
  min_rel_volume: string | null;
  loss_cooldown_bars: number;
  time_exit_bars: number;
  risk_fraction: string;
  version: number;
}

export interface BrainRunSummary {
  run_id: string;
  strategy_id: string;
  state: string;
  started_at: number;
  cycles: number;
  current_version: number;
  promotable: boolean;
  error?: string | null;
}

export interface BrainRunConfig {
  symbols: string[];
  timeframe: string;
  start: string;
  end: string;
  train_days: number;
  slice_days: number;
  holdout_days: number;
  min_round_trips: number;
  max_proposals: number;
}

export interface HardRails {
  capital: number;
  max_drawdown: number;
  costs: string;
  square_off: string;
}

export interface FinalCriterion {
  name: string;
  threshold: number;
  value: number | null;
  passed: boolean;
}

export interface BrainRun {
  run_id: string;
  strategy_id: string;
  state: string;
  started_at: number;
  finished_at: number | null;
  wall_seconds: number | null;
  config: BrainRunConfig;
  hard_rails: HardRails;
  versions: { version: number; rule_hash: string; rule_set: RuleSetDto }[];
  equity: { time: number; value: number }[];
  holdout_used: boolean;
  final_report: { passed: boolean; criteria: FinalCriterion[] } | null;
  survivorship_note: string;
  /** Why a `failed` run failed (backend adds it with that state). */
  error?: string | null;
}

/** Values other than `round_trips` are null when the slice had no trades. */
export interface Scorecard {
  net_pnl: number | null;
  max_drawdown_pct: number | null;
  win_rate: number | null;
  expectancy: number | null;
  profit_factor: number | null;
  round_trips: number;
  fees: number | null;
}

export interface DiagnosticRow {
  dimension: string;
  bucket: string;
  n: number;
  wins: number;
  net_pnl: number;
  avg_win: number | null;
  avg_loss: number | null;
  fees: number;
  worst_mae: number | null;
}

/** `status` is one of proposed | invalid | repeated | tested | adopted | rejected | discarded. */
export interface BrainProposal {
  proposal_id: string;
  source: string;
  diagnosis: string;
  hypothesis: string;
  diff: Record<string, RuleValue> | null;
  status: string;
  reason: string;
  trial: { scorecard: Scorecard; stress_scorecard: Scorecard; sharpe: number | null } | null;
}

export interface BrainCycle {
  cycle_id: string;
  index: number;
  window: { start: string; end: string };
  version: number;
  scorecard: Scorecard;
  rows: DiagnosticRow[];
  skipped_by_reason: Record<string, number>;
  equity_end: number;
  drawdown: number;
  proposals: BrainProposal[];
}

export interface TriedEntry {
  cycle: number | null;
  rule_hash: string;
  diff: Record<string, RuleValue> | null;
  status: string;
  reason: string;
  net_pnl: number | null;
}

export interface BrainTried {
  tried: TriedEntry[];
}

export interface MenuField {
  kind: string;
  choices: string[];
  low: number | null;
  high: number | null;
  off_allowed: boolean;
}

export interface BrainMenu {
  menu: Record<string, MenuField>;
  grids: Record<string, Record<string, (number | string)[]>>;
}

export type BrainJobKind = "start_run" | "run_slice" | "test_proposal" | "final_validate";

/** A job row: the page writes it, `tradex-brain worker` does the work. */
export interface BrainJob {
  job_id: string;
  kind: string;
  run_id: string | null;
  state: "pending" | "running" | "done" | "failed";
  error: string | null;
  created_at: string;
  finished_at: string | null;
}

/** Still queued or being worked on. */
export function jobActive(job: Pick<BrainJob, "state">): boolean {
  return job.state === "pending" || job.state === "running";
}

/** "reliance, TCS ,," as ["RELIANCE", "TCS"]. */
export function parseSymbols(text: string): string[] {
  return text.split(",").map((s) => s.trim().toUpperCase()).filter(Boolean);
}

/** Final-report criteria that count something (trades, days): shown as whole numbers. */
const COUNT_CRITERIA = new Set(["oos_round_trips", "oos_span_days"]);

export function criterionText(name: string, v: number | null): string {
  return COUNT_CRITERIA.has(name) && v != null && Number.isFinite(v) ? v.toFixed(0) : fixed2(v);
}

export const GRAPH_COLUMNS = ["factors", "context", "regime", "setup", "action", "execution"] as const;
export type GraphColumn = (typeof GRAPH_COLUMNS)[number];

export interface GraphNode {
  id: string;
  column: GraphColumn;
  label: string;
  /** The rule-set value that governs the node (rule nodes). */
  value?: string;
  /** The measured context row (action nodes). */
  row?: DiagnosticRow;
  lowSample?: boolean;
}

/** A run that ended early ("out": drawdown hit the limit; "failed"): its final validation cannot run. */
export function isStopped(state: string): boolean {
  return state === "out" || state === "failed";
}

/** A ledger float for display: two decimals, an unknown value "—". */
export function fixed2(v: number | null | undefined): string {
  return v == null || !Number.isFinite(v) ? "—" : v.toFixed(2);
}

/** Fewer measured trades than this and a context's counts say little: the page greys it. */
export const LOW_SAMPLE_N = 30;

export function lowSample(n: number): boolean {
  return n < LOW_SAMPLE_N;
}

/** Menu fields in the order the page lists them; `version` is the identity, not a rule. */
const RULE_FIELDS = [
  "strategy_id", "side", "regime_filter", "vwap_side", "entry_window", "gap_max_pct",
  "min_rel_volume", "loss_cooldown_bars", "time_exit_bars", "risk_fraction",
] as const;

/** A rule value as the page prints it: a switched-off number is "off", a window "09:15–15:00". */
export function fieldText(value: unknown): string {
  if (value == null) return "off";
  if (Array.isArray(value)) return value.join("–");
  return String(value);
}

/** A diff (`{"side": "long"}`) as "side: long". */
export function diffText(diff: Record<string, unknown> | null): string {
  return Object.entries(diff ?? {}).map(([field, value]) => `${field}: ${fieldText(value)}`).join(", ");
}

/** Rule fields as flat `field -> value`, a parameter under its diff key `params.<name>`. */
function flatten(rs: RuleSetDto): Map<string, unknown> {
  const out = new Map<string, unknown>([["strategy_id", rs.strategy_id]]);
  for (const [name, value] of Object.entries(rs.params)) out.set(`params.${name}`, value);
  for (const field of RULE_FIELDS.slice(1)) out.set(field, rs[field]);
  return out;
}

/** The fields whose value differs between two versions, in menu order. */
export function diffFields(a: RuleSetDto, b: RuleSetDto): { field: string; before: unknown; after: unknown }[] {
  const before = flatten(a);
  const after = flatten(b);
  const fields = [...new Set([...before.keys(), ...after.keys()])];
  return fields
    .filter((f) => JSON.stringify(before.get(f)) !== JSON.stringify(after.get(f)))
    .map((field) => ({ field, before: before.get(field), after: after.get(field) }));
}

const COLUMN_FIELDS: Record<Exclude<GraphColumn, "action" | "factors">, (keyof RuleSetDto)[]> = {
  context: ["vwap_side", "gap_max_pct", "min_rel_volume"],
  regime: ["regime_filter"],
  setup: ["side", "entry_window"],
  execution: ["risk_fraction", "time_exit_bars", "loss_cooldown_bars"],
};

/**
 * The decision graph's nodes, left to right. Rule nodes carry the rule-set value that governs
 * them; the Action column has one node per measured context of the open slice.
 */
export function graphNodes(ruleSet: RuleSetDto, diagnostics: DiagnosticRow[]): GraphNode[] {
  const rule = (column: GraphColumn, label: string, value: unknown): GraphNode =>
    ({ id: `${column}:${label}`, column, label, value: fieldText(value) });
  const nodes: GraphNode[] = [
    rule("factors", "strategy_id", ruleSet.strategy_id),
    ...Object.entries(ruleSet.params).map(([name, value]) => rule("factors", `params.${name}`, value)),
  ];
  for (const column of GRAPH_COLUMNS) {
    if (column === "action") {
      for (const row of diagnostics) {
        const label = `${row.dimension}: ${row.bucket}`;
        nodes.push({ id: `action:${label}`, column, label, row, lowSample: lowSample(row.n) });
      }
    } else if (column !== "factors") {
      for (const field of COLUMN_FIELDS[column]) nodes.push(rule(column, field, ruleSet[field]));
    }
  }
  return nodes;
}

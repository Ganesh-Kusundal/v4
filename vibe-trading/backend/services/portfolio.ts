/**
 * Real broker portfolio for the Portfolio page, sourced from the gateway's
 * `GET /v1/portfolio` contract (see app-brief Part 2).
 *
 * This loader replaces the old seeded snapshot in `state.ts`. It never returns
 * sample or fabricated rows: a gateway that cannot be reached produces a
 * snapshot whose every configured broker is an account with
 * `status: "error"` and no rows, and a broker the gateway reported as failed
 * becomes an error account carrying the reported class name as `error_code`.
 *
 * Mapping decisions not pinned by the contract (documented in the report):
 * totals are INR; `totals.inr` and `accounts[].total_inr` are new fields and are
 * null when the gateway gave nothing to total up, the legacy `usd`/`cny` fields
 * stay present but null, and `fx` is null.
 */

import {
  gatewayPortfolio,
  type BrokerBlock,
  type BrokerPositionRow,
  type GatewayCallOutcome,
} from "./gateway.ts";

// --- Response shape (mirrors PortfolioSnapshot in frontend/lib/api.ts) ---

export interface BrokerPortfolioPosition {
  source_id: string;
  source_label: string;
  profile_id: string;
  broker: string;
  symbol: string;
  name: string;
  instrument: string | null;
  position_kind: "holding" | "position";
  asset_type: string;
  market: string;
  currency: string;
  quantity: number;
  cost_price: number | null;
  market_price: number | null;
  market_value: number | null;
  unrealized_pnl: number | null;
  pnl_pct: number | null;
  /** Legacy USD/CNY fields: always null — the snapshot is INR-only. */
  market_value_usd: null;
  market_value_cny: null;
  priced: boolean;
  updated_at: string;
}

export interface BrokerPortfolioAccount {
  source_kind: "connection";
  source_id: string;
  profile_id: string;
  label: string;
  broker: string;
  currency: string;
  status: "ok" | "error";
  last_success_at: string | null;
  /** INR net worth for this broker; see `totalInr` for the precedence used. */
  total_inr: number | null;
  total_display: number | null;
  /** Legacy USD/CNY totals: always null — the snapshot is INR-only. */
  total_usd: null;
  total_cny: null;
  /** The gateway's cash/margin line for this broker, verbatim (any field null). */
  broker_account: { balance: number | null; equity: number | null; margin: number | null } | null;
  position_count: number;
  priced_position_count: number;
  unpriced_position_count: number;
  error_code?: string;
  error?: string;
}

export interface BrokerPortfolioSnapshot {
  snapshot_id: string;
  created_at: string;
  complete: boolean;
  display_currency: "INR";
  totals: { usd: null; cny: null; inr: number | null; display: number | null };
  /** Always null — the INR snapshot has no FX leg anymore. */
  fx: null;
  accounts: BrokerPortfolioAccount[];
  positions: BrokerPortfolioPosition[];
  warnings: string[];
}

// --- Broker set used when the gateway answers nothing ---

/**
 * Brokers the gateway is configured to read, used only to label the error
 * accounts of an unreachable-gateway snapshot. After a successful read the
 * names from that response are remembered and preferred.
 */
export function configuredBrokers(): string[] {
  const fromEnv = (process.env.GATEWAY_BROKERS ?? "upstox,dhan")
    .split(",")
    .map((b) => b.trim().toLowerCase())
    .filter(Boolean);
  return fromEnv.length ? fromEnv : ["upstox", "dhan"];
}

let lastSeenBrokers: string[] = [];

// --- Mapping ---

function finiteOrNull(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function brokerLabel(broker: string): string {
  return broker.charAt(0).toUpperCase() + broker.slice(1);
}

/** Exchange segment of a gateway instrument id (`NSE:…`, `NFO:…`), best-effort. */
function marketOf(row: BrokerPositionRow, fallback: string): string {
  const seg = row.instrument?.split(":")[0]?.toUpperCase();
  return seg && /^[A-Z]{2,4}$/.test(seg) ? seg : fallback;
}

function isPriced(row: BrokerPositionRow): boolean {
  return row.priced === true && finiteOrNull(row.ltp) != null;
}

function mapRow(block: BrokerBlock, row: BrokerPositionRow, kind: "holding" | "position", createdAt: string): BrokerPortfolioPosition {
  const priced = isPriced(row);
  const symbol = (row.symbol || row.instrument || "—").trim();
  return {
    source_id: block.broker,
    source_label: brokerLabel(block.broker),
    profile_id: "tradex_gateway",
    broker: block.broker,
    symbol,
    name: row.name?.trim() || symbol,
    instrument: row.instrument ?? null,
    position_kind: kind,
    asset_type: kind === "holding" ? "equity" : "derivative",
    market: marketOf(row, kind === "holding" ? "NSE" : "NFO"),
    currency: block.currency ?? "INR",
    // Quantity is signed at the gateway (negative = short); keep it verbatim.
    quantity: Number.isFinite(row.quantity) ? row.quantity : 0,
    cost_price: finiteOrNull(row.avg_price),
    market_price: priced ? finiteOrNull(row.ltp) : null,
    market_value: priced ? finiteOrNull(row.market_value) : null,
    unrealized_pnl: priced ? finiteOrNull(row.unrealized_pnl) : null,
    pnl_pct: priced ? finiteOrNull(row.pnl_pct) : null,
    market_value_usd: null,
    market_value_cny: null,
    priced,
    updated_at: createdAt,
  };
}

/**
 * Broker net worth in INR: reported equity, else cash + priced holdings, else the
 * priced holdings. Null when none of the three is known — with a contract-legal
 * `account: { equity: null, balance: null }` and no priced row there is no total,
 * and a 0 here would be shown as "Total assets (INR) ₹0" next to real holdings.
 */
function totalInr(
  block: BrokerBlock,
  pricedValueSum: number,
  pricedRowCount: number,
): number | null {
  const equity = finiteOrNull(block.account?.equity);
  if (equity != null) return equity;
  const balance = finiteOrNull(block.account?.balance);
  if (balance != null) return balance + pricedValueSum;
  return pricedRowCount > 0 ? pricedValueSum : null;
}

function mapBroker(block: BrokerBlock, createdAt: string): { account: BrokerPortfolioAccount; rows: BrokerPortfolioPosition[] } {
  const rows = [
    ...(block.holdings ?? []).map((row) => mapRow(block, row, "holding", createdAt)),
    ...(block.positions ?? []).map((row) => mapRow(block, row, "position", createdAt)),
  ];
  const pricedRows = rows.filter((row) => row.priced);
  const pricedValueSum = pricedRows.reduce((sum, row) => sum + (row.market_value ?? 0), 0);
  const failed = typeof block.error === "string" && block.error.length > 0;
  if (failed) {
    // A block that reports an error is not a read. Its rows stay out of the
    // snapshot so they agree with the account's zero counts and with the total.
    return {
      account: {
        source_kind: "connection",
        source_id: block.broker,
        profile_id: "tradex_gateway",
        label: brokerLabel(block.broker),
        broker: block.broker,
        currency: block.currency ?? "INR",
        status: "error",
        last_success_at: null,
        total_inr: null,
        total_display: null,
        total_usd: null,
        total_cny: null,
        broker_account: null,
        position_count: 0,
        priced_position_count: 0,
        unpriced_position_count: 0,
        error_code: block.error,
        error: `The gateway could not read ${brokerLabel(block.broker)} (${block.error}).`,
      },
      rows: [],
    };
  }
  const total = totalInr(block, pricedValueSum, pricedRows.length);
  return {
    account: {
      source_kind: "connection",
      source_id: block.broker,
      profile_id: "tradex_gateway",
      label: brokerLabel(block.broker),
      broker: block.broker,
      currency: block.currency ?? "INR",
      status: "ok",
      last_success_at: createdAt,
      total_inr: total,
      total_display: total,
      total_usd: null,
      total_cny: null,
      broker_account: block.account
        ? {
            balance: finiteOrNull(block.account.balance),
            equity: finiteOrNull(block.account.equity),
            margin: finiteOrNull(block.account.margin),
          }
        : null,
      position_count: rows.length,
      priced_position_count: pricedRows.length,
      unpriced_position_count: rows.length - pricedRows.length,
    },
    rows,
  };
}

/**
 * How to label a gateway read that answered nothing. A 404 from a gateway that
 * answered is not an outage — before the portfolio endpoint merged, the gateway
 * was up and this app was simply too new for it, and "could not be reached"
 * sent people restarting a healthy process.
 */
function readFailure(outcome: GatewayCallOutcome): { code: string; cause: string } {
  if (!outcome.reached) return { code: "gateway_unreachable", cause: "could not be reached" };
  if (outcome.status === 404) {
    return { code: "gateway_endpoint_missing", cause: "is reachable but does not serve /v1/portfolio yet" };
  }
  return { code: "gateway_no_portfolio", cause: "did not return a readable portfolio" };
}

function buildSnapshot(
  data: { ts: number | null; brokers: BrokerBlock[] } | null,
  outcome: GatewayCallOutcome = { reached: false },
): BrokerPortfolioSnapshot {
  const ts = data?.ts ?? Date.now();
  const createdAt = new Date(ts).toISOString();
  const brokers = data?.brokers ?? [];
  const accounts: BrokerPortfolioAccount[] = [];
  const positions: BrokerPortfolioPosition[] = [];
  for (const block of brokers) {
    const { account, rows } = mapBroker(block, createdAt);
    accounts.push(account);
    positions.push(...rows);
  }
  if (!data) {
    // The gateway answered nothing: every configured broker is an error
    // account, no rows, and the label says whether it was down or just said no.
    const failure = readFailure(outcome);
    const remembered = lastSeenBrokers.length ? lastSeenBrokers : configuredBrokers();
    for (const broker of remembered) {
      accounts.push({
        source_kind: "connection",
        source_id: broker,
        profile_id: "tradex_gateway",
        label: brokerLabel(broker),
        broker,
        currency: "INR",
        status: "error",
        last_success_at: null,
        total_inr: null,
        total_display: null,
        total_usd: null,
        total_cny: null,
        broker_account: null,
        position_count: 0,
        priced_position_count: 0,
        unpriced_position_count: 0,
        error_code: failure.code,
        error: `The TradeX gateway ${failure.cause}.`,
      });
    }
    return {
      snapshot_id: `snap_gw_${ts}`,
      created_at: createdAt,
      complete: false,
      display_currency: "INR",
      totals: { usd: null, cny: null, inr: null, display: null },
      fx: null,
      accounts,
      positions: [],
      warnings: [`Portfolio is read live from the TradeX gateway; it ${failure.cause}, so no positions are shown.`],
    };
  }
  lastSeenBrokers = accounts.map((account) => account.broker);
  // Sum only the accounts whose net worth is actually known. If every readable
  // account returned no total (no equity, no balance, no priced row) the
  // snapshot has no total either — 0 here would print "Total assets (INR) ₹0"
  // beside real holdings.
  const knownTotals = accounts
    .filter((account) => account.status === "ok")
    .map((account) => account.total_inr)
    .filter((value): value is number => value != null);
  const inr = knownTotals.length ? knownTotals.reduce((sum, value) => sum + value, 0) : null;
  return {
    snapshot_id: `snap_gw_${ts}`,
    created_at: createdAt,
    complete: accounts.length > 0 && accounts.every((account) => account.status === "ok"),
    display_currency: "INR",
    totals: { usd: null, cny: null, inr, display: inr },
    fx: null,
    accounts,
    positions,
    warnings: accounts.some((account) => account.status === "error")
      ? [accounts.filter((account) => account.status === "error").map((account) => account.label).join(", ") + " could not be read and is excluded from the total."]
      : [],
  };
}

// --- Loader: 60 s cache + single-flight ---

const CACHE_TTL_MS = 60_000;
let cached: { at: number; snapshot: BrokerPortfolioSnapshot } | null = null;
let inFlight: Promise<BrokerPortfolioSnapshot> | null = null;

export function resetPortfolioCache(): void {
  cached = null;
  inFlight = null;
  lastSeenBrokers = [];
}

/**
 * The mapped broker snapshot. Concurrent callers share one gateway read; the
 * result is cached for 60 s unless `forceRefresh` is set (which also bypasses
 * the client's short negative-cache window so Retry really retries).
 */
export async function getBrokerPortfolio(opts: { forceRefresh?: boolean } = {}): Promise<BrokerPortfolioSnapshot> {
  if (!opts.forceRefresh && cached && Date.now() - cached.at < CACHE_TTL_MS) return cached.snapshot;
  if (!opts.forceRefresh && inFlight) return inFlight;
  const flight = (async () => {
    try {
      // The gateway client never throws; this outcome is the only way to tell
      // an unreachable gateway from one that is up and answered the endpoint
      // with a 404 or a body it could not read.
      const outcome: GatewayCallOutcome = { reached: false };
      const data = await gatewayPortfolio({ forceRefresh: opts.forceRefresh === true }, outcome);
      const snapshot = buildSnapshot(data, outcome);
      cached = { at: Date.now(), snapshot };
      return snapshot;
    } finally {
      inFlight = null;
    }
  })();
  inFlight = flight;
  return flight;
}

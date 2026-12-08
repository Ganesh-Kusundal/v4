import crypto from "node:crypto";
import { runDynamicBacktest } from "./backtestData.ts";
import { coreHealthReady, type CorePlainDto } from "./coreClient.ts";
import {
  gatewayDepth,
  gatewayFundamentals,
  gatewayFutures,
  gatewayHealth,
  gatewayInstrumentsResolve,
  gatewayInstrumentsSearch,
  gatewaySymbol,
  KNOWN_NON_INDIAN_ROOTS,
  type GatewayCallOutcome,
} from "./gateway.ts";
import {
  getGatewayQuoteSummary,
  getMarketOverview,
  loadMarketSeries,
  loadMarketSeriesByDateRange,
  type OhlcvBar,
} from "./marketData.ts";
import { getGlobalMarketNews, getMarketSentiment } from "./marketNews.ts";
import type { OpenRouterToolSpec } from "./openrouter.ts";
import { generateOptionsChain } from "./optionsMath.ts";
import { getBrokerPortfolio } from "./portfolio.ts";
import { listUploadedFiles, readUploadedFile } from "./uploadStore.ts";
import {
  backtestIntradayScreener,
  getAutoSyncStatus,
  getMarketBreadth,
  queryDatalakeSql,
  runIntradayScreener,
  screenUniverseMomentum,
  syncDatalakeGaps,
} from "./duckdbService.ts";
import { findStoredOrderProposal, registerOrderProposal } from "./orderProposals.ts";

export interface ToolExecutionContext {
  sessionId?: string;
  attemptId?: string;
  onBacktestRun?: (runId: string) => void;
}

export interface OrderProposalRecord {
  proposal_id: string;
  confirmation_token: string;
  expires_at: string;
  instrument: string;
  side: "BUY" | "SELL";
  quantity: number;
  order_type: "MARKET" | "LIMIT" | "SL" | "SL-M";
  product: "MIS" | "CNC" | "NRML";
  price: number | null;
  trigger_price: number | null;
  status: "pending_confirmation";
  note: string;
}

export function getPendingOrderProposal(tokenOrId: string): OrderProposalRecord | null {
  // Reads the shared proposal store (spec 0007 P4): the chat tool's private
  // pending map diverged from confirm state and vanished on restart.
  const stored = findStoredOrderProposal(tokenOrId);
  if (!stored || stored.kind !== "plain" || stored.source !== "chat") return null;
  const dto = stored.dto as CorePlainDto;
  return {
    proposal_id: stored.proposalId ?? "",
    confirmation_token: stored.token,
    expires_at: new Date(stored.expiresAtMs).toISOString(),
    instrument: dto.instrument_id,
    side: dto.side,
    quantity: dto.quantity,
    order_type: dto.order_type as OrderProposalRecord["order_type"],
    product: (dto.product ?? "CNC") as OrderProposalRecord["product"],
    price: dto.price !== undefined ? Number(dto.price) : null,
    trigger_price: dto.trigger_price !== undefined ? Number(dto.trigger_price) : null,
    status: "pending_confirmation",
    note: "Order proposal created for human review only. No order has been transmitted to any broker.",
  };
}

type ParamType = "string" | "number" | "integer" | "boolean" | "array";

interface ParamSchema {
  type: ParamType;
  description: string;
  required?: boolean;
  enum?: string[];
  itemsType?: "string" | "number";
  default?: unknown;
  minimum?: number;
  maximum?: number;
}

interface ToolDefinition {
  name: string;
  description: string;
  safety: "read" | "proposal";
  parameters: Record<string, ParamSchema>;
  execute: (args: Record<string, unknown>, ctx: ToolExecutionContext) => Promise<unknown>;
}

function toJsonSchema(params: Record<string, ParamSchema>): Record<string, unknown> {
  const properties: Record<string, Record<string, unknown>> = {};
  const required: string[] = [];

  for (const [key, def] of Object.entries(params)) {
    const prop: Record<string, unknown> = {
      type: def.type,
      description: def.description,
    };
    if (def.enum) prop.enum = def.enum;
    if (def.type === "array") {
      prop.items = { type: def.itemsType ?? "string" };
    }
    if (def.minimum !== undefined) prop.minimum = def.minimum;
    if (def.maximum !== undefined) prop.maximum = def.maximum;
    properties[key] = prop;
    if (def.required) required.push(key);
  }

  return {
    type: "object",
    properties,
    ...(required.length > 0 ? { required } : {}),
  };
}

function parseRawArgs(raw: string | Record<string, unknown>): Record<string, unknown> {
  if (typeof raw === "object" && raw !== null && !Array.isArray(raw)) {
    return raw;
  }
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return {};
    const parsed = JSON.parse(trimmed) as unknown;
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>;
    }
  }
  throw new Error("Tool arguments must be a JSON object");
}

function validateAndCoerceArgs(
  schema: Record<string, ParamSchema>,
  raw: Record<string, unknown>,
): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [key, def] of Object.entries(schema)) {
    const val = raw[key];
    if (val === undefined || val === null || val === "") {
      if (def.default !== undefined) {
        out[key] = def.default;
        continue;
      }
      if (def.required) {
        throw new Error(`Missing required argument: ${key}`);
      }
      continue;
    }

    if (def.type === "string") {
      const s = String(val).trim();
      if (def.enum && !def.enum.includes(s)) {
        throw new Error(`Invalid value for ${key}: "${s}". Expected one of: ${def.enum.join(", ")}`);
      }
      if (def.required && !s) {
        throw new Error(`Argument ${key} cannot be empty`);
      }
      out[key] = s;
    } else if (def.type === "number" || def.type === "integer") {
      const n = Number(val);
      if (!Number.isFinite(n)) {
        throw new Error(`Argument ${key} must be a valid number`);
      }
      const coerced = def.type === "integer" ? Math.round(n) : n;
      if (def.minimum !== undefined && coerced < def.minimum) {
        throw new Error(`Argument ${key} must be >= ${def.minimum}`);
      }
      if (def.maximum !== undefined && coerced > def.maximum) {
        throw new Error(`Argument ${key} must be <= ${def.maximum}`);
      }
      out[key] = coerced;
    } else if (def.type === "boolean") {
      if (typeof val === "boolean") {
        out[key] = val;
      } else if (typeof val === "string") {
        out[key] = ["true", "1", "yes"].includes(val.trim().toLowerCase());
      } else {
        out[key] = Boolean(val);
      }
    } else if (def.type === "array") {
      let arr: unknown[];
      if (Array.isArray(val)) {
        arr = val;
      } else if (typeof val === "string") {
        arr = val
          .split(",")
          .map((item) => item.trim())
          .filter(Boolean);
      } else {
        throw new Error(`Argument ${key} must be an array`);
      }
      out[key] = def.itemsType === "number" ? arr.map(Number) : arr.map((x) => String(x).trim());
    }
  }
  return out;
}

function inferMarketScope(symbol: string, explicitMarket?: string): "IN" | "GLOBAL" {
  if (explicitMarket === "IN" || explicitMarket === "GLOBAL") return explicitMarket;
  const upper = symbol.trim().toUpperCase();
  if (
    upper.startsWith("NSE:") ||
    upper.startsWith("BSE:") ||
    upper.startsWith("NFO:") ||
    upper.startsWith("MCX:") ||
    upper.startsWith("IDX:") ||
    upper.endsWith(".NS") ||
    upper.endsWith(".BO") ||
    upper === "^NSEI" ||
    upper === "^NSEBANK" ||
    upper === "^BSESN" ||
    upper === "^CNXIT" ||
    upper === "^INDIAVIX"
  ) {
    return "IN";
  }
  if (upper.includes("-") || upper.includes("=") || upper.startsWith("^") || KNOWN_NON_INDIAN_ROOTS.has(upper)) {
    return "GLOBAL";
  }
  return "IN";
}

function computeHistoryAnalytics(bars: OhlcvBar[]) {
  if (bars.length === 0) {
    return null;
  }
  const closes = bars.map((b) => b.close);
  const startBar = bars[0];
  const endBar = bars[bars.length - 1];
  const startClose = startBar.close;
  const endClose = endBar.close;
  const absChange = endClose - startClose;
  const pctChange = startClose > 0 ? (absChange / startClose) * 100 : 0;

  let high = -Infinity;
  let highDate = endBar.time;
  let low = Infinity;
  let lowDate = endBar.time;
  let peak = -Infinity;
  let maxDd = 0;
  let volSum = 0;

  for (const b of bars) {
    if (b.high > high) {
      high = b.high;
      highDate = b.time;
    }
    if (b.low < low) {
      low = b.low;
      lowDate = b.time;
    }
    if (b.close > peak) peak = b.close;
    const dd = peak > 0 ? ((b.close - peak) / peak) * 100 : 0;
    if (dd < maxDd) maxDd = dd;
    volSum += b.volume;
  }

  const sma = (period: number): number | null => {
    if (closes.length < period) return null;
    const slice = closes.slice(-period);
    const mean = slice.reduce((a, b) => a + b, 0) / slice.length;
    return Number(mean.toFixed(2));
  };

  const dailyReturns: number[] = [];
  for (let i = 1; i < closes.length; i++) {
    if (closes[i - 1] > 0) {
      dailyReturns.push(closes[i] / closes[i - 1] - 1);
    }
  }
  let annualizedVolPct: number | null = null;
  if (dailyReturns.length >= 2) {
    const mean = dailyReturns.reduce((a, b) => a + b, 0) / dailyReturns.length;
    const variance =
      dailyReturns.reduce((acc, r) => acc + (r - mean) ** 2, 0) / (dailyReturns.length - 1);
    annualizedVolPct = Number((Math.sqrt(variance) * Math.sqrt(252) * 100).toFixed(2));
  }

  let annualizedLogSlopePct: number | null = null;
  if (closes.length >= 3) {
    const n = closes.length;
    let sumX = 0;
    let sumY = 0;
    let sumXX = 0;
    let sumXY = 0;
    for (let i = 0; i < n; i++) {
      const y = Math.log(Math.max(closes[i], 1e-9));
      sumX += i;
      sumY += y;
      sumXX += i * i;
      sumXY += i * y;
    }
    const denom = n * sumXX - sumX * sumX;
    if (denom > 0) {
      const dailySlope = (n * sumXY - sumX * sumY) / denom;
      annualizedLogSlopePct = Number(((Math.exp(dailySlope * 252) - 1) * 100).toFixed(2));
    }
  }

  const sma10 = sma(10);
  const sma20 = sma(20);
  const sma50 = sma(50);

  return {
    bar_count: bars.length,
    start_date: startBar.time,
    end_date: endBar.time,
    start_close: Number(startClose.toFixed(2)),
    end_close: Number(endClose.toFixed(2)),
    absolute_change: Number(absChange.toFixed(2)),
    pct_change: Number(pctChange.toFixed(2)),
    period_high: Number(high.toFixed(2)),
    period_high_date: highDate,
    period_low: Number(low.toFixed(2)),
    period_low_date: lowDate,
    max_drawdown_pct: Number(maxDd.toFixed(2)),
    sma_10: sma10,
    sma_20: sma20,
    sma_50: sma50,
    ma_regime:
      sma10 !== null && sma20 !== null
        ? sma10 > sma20
          ? "bullish (SMA10 > SMA20)"
          : sma10 < sma20
            ? "bearish (SMA10 < SMA20)"
            : "neutral"
        : null,
    annualized_vol_pct: annualizedVolPct,
    annualized_log_slope_pct: annualizedLogSlopePct,
    avg_daily_volume: Math.round(volSum / bars.length),
  };
}

const TOOL_DEFINITIONS: ToolDefinition[] = [
  {
    name: "search_instruments",
    description:
      "Search live Dhan/Upstox instrument directory by company name or ticker symbol (e.g. 'TCS', 'RELIANCE', 'NIFTY') and resolve canonical broker IDs.",
    safety: "read",
    parameters: {
      query: { type: "string", description: "Ticker or company search query", required: true },
      asset_class: {
        type: "string",
        description: "Optional filter: equity, futures, options, index",
        enum: ["equity", "futures", "options", "index"],
      },
      limit: {
        type: "integer",
        description: "Maximum results to return (1-25)",
        default: 10,
        minimum: 1,
        maximum: 25,
      },
    },
    async execute(args) {
      const query = String(args.query);
      const assetClass = typeof args.asset_class === "string" ? args.asset_class : undefined;
      const limit = Number(args.limit ?? 10);
      const outcome: GatewayCallOutcome = { reached: false };
      const [matches, resolved] = await Promise.all([
        gatewayInstrumentsSearch(query, assetClass, limit, outcome),
        gatewayInstrumentsResolve(query, assetClass),
      ]);
      if (!matches && !resolved) {
        return {
          status: "unavailable",
          query,
          error: outcome.message || "Instrument search unavailable",
        };
      }
      return {
        status: "ok",
        query,
        resolved,
        matches: (matches ?? []).slice(0, limit),
      };
    },
  },
  {
    name: "get_quote",
    description:
      "Fetch the latest live quote, 1-day return, period return, volatility, and top-of-book depth from TradeX Gateway (with Core Parquet fallback for series context).",
    safety: "read",
    parameters: {
      symbol: {
        type: "string",
        description: "Ticker symbol, e.g. 'TCS', 'NSE:TCS', 'RELIANCE', '^NSEI', 'AAPL'",
        required: true,
      },
      market: {
        type: "string",
        description: "Market scope: 'IN' for Indian equities/indices or 'GLOBAL' for US/crypto/FX",
        enum: ["IN", "GLOBAL"],
      },
    },
    async execute(args) {
      const symbol = String(args.symbol);
      const scope = inferMarketScope(symbol, typeof args.market === "string" ? args.market : undefined);
      const summary = await getGatewayQuoteSummary(symbol, scope);
      const brokerId = scope === "IN" ? gatewaySymbol(symbol) : null;
      const depth = brokerId && !brokerId.startsWith("IDX:") ? await gatewayDepth(brokerId) : null;

      return {
        symbol: summary.symbol,
        market: scope,
        source: summary.source,
        last: summary.last,
        change_1d_pct: summary.change_1d_pct,
        change_period_pct: summary.change_period_pct,
        ann_vol_pct: summary.ann_vol_pct,
        as_of: summary.as_of,
        depth: depth
          ? {
              best_bid: depth.bids?.[0] ?? null,
              best_ask: depth.asks?.[0] ?? null,
              broker: depth.broker,
            }
          : null,
      };
    },
  },
  {
    name: "get_history",
    description:
      "Load verified daily OHLCV historical bars from TradeX Gateway or Core Parquet Datalake and compute exact trend, percentage change, moving averages, volatility, drawdown, and regression slope. For 'last 3 months' use days=65 (approx. 63 trading sessions) or explicit start_date/end_date.",
    safety: "read",
    parameters: {
      symbol: {
        type: "string",
        description: "Ticker symbol, e.g. 'TCS', 'NSE:TCS', 'RELIANCE.NS', '^NSEI', 'MSFT'",
        required: true,
      },
      days: {
        type: "integer",
        description:
          "Trading sessions to look back when start_date/end_date are not supplied (e.g. 22 for 1M, 65 for 3M, 126 for 6M, 252 for 1Y)",
        default: 65,
        minimum: 5,
        maximum: 1500,
      },
      start_date: {
        type: "string",
        description: "Optional ISO start date YYYY-MM-DD (used with end_date)",
      },
      end_date: {
        type: "string",
        description: "Optional ISO end date YYYY-MM-DD (used with start_date)",
      },
    },
    async execute(args) {
      const symbol = String(args.symbol);
      const startDate = typeof args.start_date === "string" ? args.start_date : undefined;
      const endDate = typeof args.end_date === "string" ? args.end_date : undefined;
      const days = Number(args.days ?? 65);

      const res =
        startDate && endDate
          ? await loadMarketSeriesByDateRange(symbol, startDate, endDate)
          : await loadMarketSeries(symbol, days);

      if (res.bars.length === 0 || res.source === "unavailable") {
        return {
          symbol,
          source: res.source,
          bars_returned: 0,
          note: "Historical OHLCV bars are currently unavailable from both Gateway and Core Parquet Datalake.",
        };
      }

      const analytics = computeHistoryAnalytics(res.bars);
      const firstBars = res.bars.slice(0, 5);
      const recentBars = res.bars.slice(-15);

      return {
        symbol,
        source: res.source,
        analytics,
        first_bars: firstBars,
        recent_bars: recentBars,
      };
    },
  },
  {
    name: "get_fundamentals",
    description:
      "Fetch fundamental ratios and valuation metrics (market cap, P/E, P/B, ROE, dividend yield, 52W high/low, sector) for an instrument.",
    safety: "read",
    parameters: {
      symbol: { type: "string", description: "Ticker symbol, e.g. 'TCS', 'NSE:TCS'", required: true },
    },
    async execute(args) {
      const symbol = String(args.symbol);
      const id = gatewaySymbol(symbol) ?? symbol.toUpperCase();
      const data = await gatewayFundamentals(id);
      if (!data) {
        return {
          symbol,
          instrument_id: id,
          status: "unavailable",
          error: "Fundamentals unavailable from gateway",
        };
      }
      return { status: "ok", ...data };
    },
  },
  {
    name: "get_options_chain",
    description:
      "Fetch live options chain (calls, puts, IV, OI, Greeks around ATM spot) for an underlying such as 'NIFTY', 'BANKNIFTY', 'RELIANCE', 'TCS'.",
    safety: "read",
    parameters: {
      ticker: { type: "string", description: "Underlying ticker (e.g. 'NIFTY', 'BANKNIFTY', 'TCS')", required: true },
      near_spot_count: {
        type: "integer",
        description: "Number of strikes around ATM to return",
        default: 8,
        minimum: 3,
        maximum: 25,
      },
    },
    async execute(args) {
      const ticker = String(args.ticker);
      const count = Number(args.near_spot_count ?? 8);
      const res = await generateOptionsChain(ticker, undefined, count);
      const callsOi = res.data.calls.reduce((sum, c) => sum + (c.open_interest || 0), 0);
      const putsOi = res.data.puts.reduce((sum, p) => sum + (p.open_interest || 0), 0);
      return {
        ok: res.ok,
        market: res.market,
        source: res.source,
        ticker: res.data.ticker,
        underlying_price: res.data.underlying_price,
        atm_strike: res.data.atm_strike,
        expiration: res.data.expiration,
        expirations: res.data.expirations.slice(0, 5),
        total_call_oi: callsOi,
        total_put_oi: putsOi,
        put_call_ratio: callsOi > 0 ? Number((putsOi / callsOi).toFixed(3)) : null,
        calls: res.data.calls.slice(0, 10),
        puts: res.data.puts.slice(0, 10),
      };
    },
  },
  {
    name: "get_futures_contracts",
    description: "List active futures contracts (instrument IDs, expiries, lot sizes) for an Indian equity or index underlying.",
    safety: "read",
    parameters: {
      ticker: { type: "string", description: "Underlying symbol (e.g. 'NIFTY', 'BANKNIFTY', 'RELIANCE')", required: true },
      broker: { type: "string", description: "Optional broker preference ('dhan' or 'upstox')" },
    },
    async execute(args) {
      const ticker = String(args.ticker);
      const broker = typeof args.broker === "string" ? args.broker : undefined;
      const outcome: GatewayCallOutcome = { reached: false };
      const data = await gatewayFutures(ticker, broker, outcome);
      if (!data) {
        return {
          ticker,
          status: "unavailable",
          error: outcome.message || "Futures contracts unavailable",
        };
      }
      return { status: "ok", ...data };
    },
  },
  {
    name: "get_market_overview",
    description:
      "Get a broad market snapshot covering benchmark indices (^NSEI, ^NSEBANK, ^BSESN, ^INDIAVIX or US benchmarks), sector returns, and volatility.",
    safety: "read",
    parameters: {
      range: {
        type: "string",
        description: "Horizon: 1M, 3M, 6M, or 1Y",
        default: "3M",
        enum: ["1M", "3M", "6M", "1Y"],
      },
      market: {
        type: "string",
        description: "Market region: IN or GLOBAL",
        default: "IN",
        enum: ["IN", "GLOBAL"],
      },
    },
    async execute(args) {
      const range = String(args.range ?? "3M");
      const market = String(args.market ?? "IN");
      const ov = await getMarketOverview(range, market);
      return {
        as_of: ov.as_of,
        range: ov.range,
        market: ov.market,
        breadth: ov.breadth,
        indices: ov.indices.map((i) => ({
          symbol: i.symbol,
          name: i.name,
          last: i.last,
          change_1d_pct: i.change_1d_pct,
          change_period_pct: i.change_period_pct,
          ann_vol_pct: i.ann_vol_pct,
          source: i.source,
        })),
        sectors: ov.sectors,
      };
    },
  },
  {
    name: "get_market_news",
    description: "Fetch live market news headlines and sentiment scores for a specific ticker or broader topic/region.",
    safety: "read",
    parameters: {
      symbol: { type: "string", description: "Optional ticker symbol filter, e.g. 'TCS', 'RELIANCE.NS', 'AAPL'" },
      topic: {
        type: "string",
        description: "Optional topic when no symbol given: all, equities, macro, crypto, commodities",
        default: "all",
        enum: ["all", "equities", "macro", "crypto", "commodities"],
      },
      region: {
        type: "string",
        description: "Optional region when browsing broad news: all, india, global",
        default: "india",
        enum: ["all", "india", "global"],
      },
      limit: { type: "integer", description: "Max headlines (1-20)", default: 8, minimum: 1, maximum: 20 },
    },
    async execute(args) {
      const symbol = typeof args.symbol === "string" && args.symbol ? args.symbol : undefined;
      const limit = Number(args.limit ?? 8);
      if (symbol) {
        const res = await getMarketSentiment({ symbol });
        return {
          provider: res.provider,
          as_of: res.as_of,
          symbol: res.filter_symbol,
          summary: res.summary,
          note: res.note,
          headlines: res.headlines.slice(0, limit),
        };
      }
      const res = await getGlobalMarketNews({
        topic: String(args.topic ?? "all"),
        region: String(args.region ?? "india"),
      });
      return {
        providers: res.providers,
        as_of: res.as_of,
        summary: res.summary,
        headlines: res.headlines.slice(0, limit),
      };
    },
  },
  {
    name: "get_portfolio",
    description:
      "Fetch live broker portfolio holdings, F&O positions, account cash/margin balances, and INR totals across Dhan and Upstox via TradeX Gateway.",
    safety: "read",
    parameters: {
      force_refresh: {
        type: "boolean",
        description: "Bypass the 60s portfolio cache and force a fresh broker read",
        default: false,
      },
    },
    async execute(args) {
      const snap = await getBrokerPortfolio({ forceRefresh: Boolean(args.force_refresh) });
      return {
        as_of: snap.created_at,
        complete: snap.complete,
        display_currency: snap.display_currency,
        totals: snap.totals,
        accounts: snap.accounts,
        holdings: snap.positions.filter((p) => p.position_kind === "holding").slice(0, 40),
        positions: snap.positions.filter((p) => p.position_kind === "position").slice(0, 40),
        warnings: snap.warnings,
      };
    },
  },
  {
    name: "get_system_health",
    description: "Check live connectivity and readiness of TradeX Gateway (Dhan, Upstox, Yahoo) and Core Parquet/Execution server.",
    safety: "read",
    parameters: {},
    async execute() {
      const [gateway, core] = await Promise.all([gatewayHealth(), coreHealthReady()]);
      return { gateway, core };
    },
  },
  {
    name: "run_backtest",
    description:
      "Run a dual-MA momentum backtest over historical OHLCV bars for one or more symbols and persist a full report artifact (Sharpe, CAGR, Max Drawdown, Win Rate, trades).",
    safety: "read",
    parameters: {
      codes: {
        type: "array",
        itemsType: "string",
        description: "List of ticker symbols to backtest (e.g. ['TCS.NS', 'INFY.NS'])",
        required: true,
      },
      days: {
        type: "integer",
        description: "Lookback trading days (60-756)",
        default: 252,
        minimum: 30,
        maximum: 756,
      },
      fast_ma: { type: "integer", description: "Fast SMA period", default: 12, minimum: 3, maximum: 60 },
      slow_ma: { type: "integer", description: "Slow SMA period", default: 35, minimum: 10, maximum: 200 },
      prompt: { type: "string", description: "Short description of the strategy test" },
    },
    async execute(args, ctx) {
      const codes = (args.codes as string[]).slice(0, 12);
      const days = Number(args.days ?? 252);
      const fastMa = Number(args.fast_ma ?? 12);
      const slowMa = Number(args.slow_ma ?? 35);
      const prompt = typeof args.prompt === "string" && args.prompt ? args.prompt : `Backtest ${codes.join(", ")}`;
      const run = await runDynamicBacktest({ codes, days, fastMa, slowMa, prompt });
      ctx.onBacktestRun?.(run.run_id);
      const metrics = (run.data.metrics ?? {}) as Record<string, unknown>;
      return {
        run_id: run.run_id,
        status: run.status,
        codes: run.codes,
        start_date: run.start_date,
        end_date: run.end_date,
        metrics,
        report_path: `/runs/${run.run_id}`,
      };
    },
  },
  {
    name: "read_uploaded_file",
    description:
      "Inspect a file uploaded by the user in chat (/uploads/...) — parses CSV columns, numeric stats, preview rows, JSON, or text content.",
    safety: "read",
    parameters: {
      file_path_or_name: {
        type: "string",
        description: "Uploaded file path (e.g. '/uploads/abcd_data.csv') or filename; pass 'list' to view recent uploads",
        required: true,
      },
    },
    async execute(args) {
      const target = String(args.file_path_or_name);
      if (target.toLowerCase() === "list") {
        return { files: listUploadedFiles().slice(0, 20) };
      }
      return readUploadedFile(target);
    },
  },
  {
    name: "screen_universe_momentum",
    description:
      "Scan the entire ~500-stock NSE Parquet datalake via DuckDB to rank strong or weak momentum leaders (trailing return, 1M return, SMA20/SMA50 regime, volume ratio). Automatically triggers background gap sync for existing symbols if data lags the last closed NSE session.",
    safety: "read",
    parameters: {
      lookback_days: {
        type: "integer",
        description: "Trailing trading sessions for momentum return (default 63 for ~3M, min 10, max 252)",
        default: 63,
        minimum: 10,
        maximum: 252,
      },
      direction: {
        type: "string",
        description: "Rank strongest momentum ('strong') or weakest laggards ('weak')",
        default: "strong",
        enum: ["strong", "weak"],
      },
      limit: {
        type: "integer",
        description: "Number of ranked symbols to return (default 15, max 50)",
        default: 15,
        minimum: 1,
        maximum: 50,
      },
      min_price: {
        type: "number",
        description: "Minimum last close price in INR to filter penny moves (default 20)",
        default: 20,
      },
      only_above_sma50: {
        type: "boolean",
        description: "When true, return only stocks currently trading above SMA50",
        default: false,
      },
    },
    async execute(args) {
      return screenUniverseMomentum({
        lookback_days: args.lookback_days !== undefined ? Number(args.lookback_days) : 63,
        direction: args.direction === "weak" ? "weak" : "strong",
        limit: args.limit !== undefined ? Number(args.limit) : 15,
        min_price: args.min_price !== undefined ? Number(args.min_price) : 20,
        only_above_sma50: Boolean(args.only_above_sma50),
      });
    },
  },
  {
    name: "get_market_breadth",
    description:
      "Compute NSE 500 market breadth from the DuckDB Parquet datalake: % of symbols above their N-day moving average plus daily advances and declines. Automatically triggers background gap sync if datalake is stale.",
    safety: "read",
    parameters: {
      dma: {
        type: "integer",
        description: "Daily moving average period (e.g. 20, 50, 200; default 50)",
        default: 50,
        minimum: 5,
        maximum: 200,
      },
      days: {
        type: "integer",
        description: "Number of recent sessions to return (default 10, max 60)",
        default: 10,
        minimum: 1,
        maximum: 60,
      },
    },
    async execute(args) {
      return getMarketBreadth({
        dma: args.dma !== undefined ? Number(args.dma) : 50,
        days: args.days !== undefined ? Number(args.days) : 10,
      });
    },
  },
  {
    name: "query_datalake_sql",
    description:
      "Execute a read-only DuckDB SELECT or WITH query against the `ohlcv` view (columns: symbol, timestamp, open, high, low, close, volume, year, month) across all ~500 NSE symbols. Tip: filter by `year >= 2026` for fast queries.",
    safety: "read",
    parameters: {
      sql: {
        type: "string",
        description: "Read-only DuckDB SELECT or WITH query over `ohlcv`",
        required: true,
      },
      limit: {
        type: "integer",
        description: "Row limit (default 100, max 500)",
        default: 100,
        minimum: 1,
        maximum: 500,
      },
    },
    async execute(args) {
      return queryDatalakeSql({
        sql: String(args.sql),
        limit: args.limit !== undefined ? Number(args.limit) : 100,
      });
    },
  },
  {
    name: "run_intraday_screener",
    description:
      "Build and run a point-in-time intraday stock screener across all ~500 NSE Parquet symbols up to a specific IST scan_time (e.g. '09:45'), using zero-look-ahead opening gap %, pre-scan return %, relative volume vs trailing N days at the same time of day, close position in range, and prior-day SMA.",
    safety: "read",
    parameters: {
      as_of_date: { type: "string", description: "Optional date YYYY-MM-DD (defaults to latest full-coverage NSE session)" },
      scan_time: { type: "string", description: "IST cutoff time HH:MM between 09:20 and 15:15 (default '09:45')", default: "09:45" },
      gap_min_pct: { type: "number", description: "Minimum overnight gap % vs prior close" },
      gap_max_pct: { type: "number", description: "Maximum overnight gap % vs prior close" },
      pre_ret_min_pct: { type: "number", description: "Minimum return % from open to scan_time" },
      pre_ret_max_pct: { type: "number", description: "Maximum return % from open to scan_time" },
      rel_vol_min: { type: "number", description: "Minimum relative volume vs trailing vol_lookback_days average at scan_time (e.g. 2.0)" },
      vol_lookback_days: { type: "integer", description: "Trailing days for baseline volume at scan_time (default 14)", default: 14, minimum: 3, maximum: 60 },
      close_pos_min: { type: "number", description: "Minimum close position in 09:15..scan_time range (0.0 to 1.0)" },
      above_sma_days: { type: "integer", description: "Require price above/below prior N-day SMA (e.g. 20 or 50)" },
      min_price: { type: "number", description: "Minimum stock price INR (default 50)", default: 50 },
      max_price: { type: "number", description: "Optional maximum stock price INR" },
      direction: { type: "string", description: "Long or short setup", default: "long", enum: ["long", "short"] },
      rank_by: { type: "string", description: "Ranking metric", default: "rel_vol", enum: ["rel_vol", "pre_ret", "gap_pct"] },
      max_picks: { type: "integer", description: "Max candidates to return (default 15, max 50)", default: 15, minimum: 1, maximum: 50 },
    },
    async execute(args) {
      return runIntradayScreener(args);
    },
  },
  {
    name: "backtest_intraday_screener",
    description:
      "Backtest any custom intraday screener across all ~500 NSE stocks in DuckDB with zero look-ahead bias: scan up to scan_time (e.g. '09:45') using relative volume / gap / return / SMA, enter at entry_time (e.g. '09:50'), exit at exit_time (e.g. '15:15') or 1-minute stop-loss/target, and persist a full run_id equity curve & metrics report.",
    safety: "read",
    parameters: {
      scan_time: { type: "string", description: "IST screener cutoff HH:MM (default '09:45')", default: "09:45" },
      entry_time: { type: "string", description: "IST entry bar HH:MM >= scan_time (default '09:50')", default: "09:50" },
      exit_time: { type: "string", description: "IST exit bar HH:MM > entry_time (default '15:15')", default: "15:15" },
      lookback_days: { type: "integer", description: "Trading sessions to backtest (default 30, max 180)", default: 30, minimum: 5, maximum: 180 },
      top_k_per_day: { type: "integer", description: "Max equal-weight picks traded per day (default 5, max 20)", default: 5, minimum: 1, maximum: 20 },
      gap_min_pct: { type: "number", description: "Minimum overnight gap %" },
      gap_max_pct: { type: "number", description: "Maximum overnight gap %" },
      pre_ret_min_pct: { type: "number", description: "Minimum open-to-scan_time return %" },
      pre_ret_max_pct: { type: "number", description: "Maximum open-to-scan_time return %" },
      rel_vol_min: { type: "number", description: "Minimum relative volume vs trailing vol_lookback_days at scan_time" },
      vol_lookback_days: { type: "integer", description: "Trailing days for historical scan_time volume baseline (default 14)", default: 14, minimum: 3, maximum: 60 },
      close_pos_min: { type: "number", description: "Minimum close position in scan range (0..1)" },
      above_sma_days: { type: "integer", description: "Require price above/below prior N-day SMA" },
      min_price: { type: "number", description: "Minimum stock price INR (default 50)", default: 50 },
      max_price: { type: "number", description: "Optional maximum stock price INR" },
      stop_loss_pct: { type: "number", description: "Optional 1-minute intraday stop-loss % (e.g. 1.5)" },
      target_pct: { type: "number", description: "Optional 1-minute intraday profit target % (e.g. 3.0)" },
      slippage_bps: { type: "number", description: "Round-trip slippage + brokerage in bps (default 10)", default: 10 },
      direction: { type: "string", description: "Long or short intraday trade direction", default: "long", enum: ["long", "short"] },
      rank_by: { type: "string", description: "Daily candidate ranking metric", default: "rel_vol", enum: ["rel_vol", "pre_ret", "gap_pct"] },
    },
    async execute(args, ctx) {
      const res = await backtestIntradayScreener(args);
      if (typeof res.run_id === "string" && res.run_id) {
        ctx.onBacktestRun?.(res.run_id);
      }
      return res;
    },
  },
  {
    name: "sync_datalake_gaps",
    description:
      "Inspect datalake gap-sync status or run gap detection/backfill (`SyncService.converge`) for symbols already in the Parquet datalake. Never adds arbitrary new symbols.",
    safety: "read",
    parameters: {
      action: {
        type: "string",
        description: "'status' to check current sync state, 'dry_run' to scan gaps without writing, or 'sync' to run SyncService.converge",
        default: "status",
        enum: ["status", "dry_run", "sync"],
      },
      symbols: {
        type: "array",
        description: "Optional list of existing symbols to sync/scan (omit for full existing universe)",
        itemsType: "string",
      },
      lookback_days: {
        type: "integer",
        description: "Days back from today to scan/fill gaps (default 45)",
        default: 45,
        minimum: 1,
        maximum: 90,
      },
    },
    async execute(args) {
      const action = String(args.action ?? "status");
      if (action === "status") {
        return { ok: true, gap_sync_status: getAutoSyncStatus() };
      }
      const symbols = Array.isArray(args.symbols)
        ? args.symbols.map((s) => String(s).trim()).filter(Boolean)
        : undefined;
      return syncDatalakeGaps({
        symbols,
        lookback_days: args.lookback_days !== undefined ? Number(args.lookback_days) : 45,
        dry_run: action === "dry_run",
      });
    },
  },
  {
    name: "propose_order",
    description:
      "Prepare a guarded order proposal with a short-lived confirmation token for user review. NEVER executes or submits an order directly to a broker.",
    safety: "proposal",
    parameters: {
      symbol: { type: "string", description: "Ticker or instrument ID (e.g. 'TCS', 'NSE:TCS')", required: true },
      side: { type: "string", description: "BUY or SELL", required: true, enum: ["BUY", "SELL"] },
      quantity: { type: "integer", description: "Order quantity (positive integer)", required: true, minimum: 1 },
      order_type: {
        type: "string",
        description: "Order type",
        default: "LIMIT",
        enum: ["MARKET", "LIMIT", "SL", "SL-M"],
      },
      product: {
        type: "string",
        description: "Product type: MIS (intraday), CNC (delivery), NRML (F&O)",
        default: "CNC",
        enum: ["MIS", "CNC", "NRML"],
      },
      price: { type: "number", description: "Limit price (required for LIMIT/SL)" },
      trigger_price: { type: "number", description: "Trigger price (required for SL/SL-M)" },
    },
    async execute(args) {
      const rawSymbol = String(args.symbol);
      const resolved = await gatewayInstrumentsResolve(rawSymbol);
      const instrument =
        (typeof resolved?.instrument_id === "string" && resolved.instrument_id) ||
        gatewaySymbol(rawSymbol) ||
        rawSymbol.toUpperCase();
      const side = String(args.side) as "BUY" | "SELL";
      const quantity = Number(args.quantity);
      const orderType = String(args.order_type ?? "LIMIT") as OrderProposalRecord["order_type"];
      const product = String(args.product ?? "CNC") as OrderProposalRecord["product"];
      const price = args.price !== undefined ? Number(args.price) : null;
      const triggerPrice = args.trigger_price !== undefined ? Number(args.trigger_price) : null;

      if ((orderType === "LIMIT" || orderType === "SL") && (price === null || price <= 0)) {
        return {
          status: "rejected",
          error: `${orderType} orders require a positive limit price.`,
        };
      }

      const proposalId = `prop_${crypto.randomBytes(5).toString("hex")}`;
      const confirmationToken = `confirm_${crypto.randomBytes(8).toString("hex")}`;
      const proposal: OrderProposalRecord = {
        proposal_id: proposalId,
        confirmation_token: confirmationToken,
        expires_at: new Date(Date.now() + 5 * 60_000).toISOString(),
        instrument,
        side,
        quantity,
        order_type: orderType,
        product,
        price,
        trigger_price: triggerPrice,
        status: "pending_confirmation",
        note: "Order proposal created for human review only. No order has been transmitted to any broker.",
      };
      const plainDto: CorePlainDto = {
        instrument_id: instrument,
        side,
        order_type: orderType,
        quantity,
        ...(price !== null ? { price: price.toFixed(2) } : {}),
        ...(triggerPrice !== null ? { trigger_price: triggerPrice.toFixed(2) } : {}),
        product,
      };
      registerOrderProposal({
        token: confirmationToken,
        proposalId,
        kind: "plain",
        dto: plainDto,
        source: "chat",
        expiresAtMs: Date.now() + 5 * 60_000,
      });
      return proposal;
    },
  },
];

const TOOL_MAP = new Map<string, ToolDefinition>(TOOL_DEFINITIONS.map((t) => [t.name, t]));

export function getAgentToolSpecs(opts: { includeProposal?: boolean } = {}): OpenRouterToolSpec[] {
  const includeProposal = opts.includeProposal ?? true;
  return TOOL_DEFINITIONS.filter((t) => includeProposal || t.safety === "read").map((t) => ({
    type: "function",
    function: {
      name: t.name,
      description: t.description,
      parameters: toJsonSchema(t.parameters),
    },
  }));
}

export function summarizeToolPreview(name: string, result: unknown): string {
  if (!result || typeof result !== "object") return String(result ?? "ok");
  const r = result as Record<string, unknown>;
  if (typeof r.error === "string") return r.error.slice(0, 140);
  if (name === "get_history") {
    const a = r.analytics as Record<string, unknown> | undefined;
    if (a) {
      return `${String(r.symbol)}: ${a.bar_count} bars (${a.start_date}→${a.end_date}), ${a.pct_change}% [${r.source}]`;
    }
    return `${String(r.symbol)}: ${String(r.source ?? "unavailable")}`;
  }
  if (name === "get_quote") {
    return `${String(r.symbol)}: ${r.last} (${r.change_1d_pct ?? "—"}%) [${r.source}]`;
  }
  if (name === "search_instruments") {
    const count = Array.isArray(r.matches) ? r.matches.length : 0;
    return `Found ${count} matches for "${String(r.query)}"`;
  }
  if (name === "run_backtest") {
    const m = (r.metrics ?? {}) as Record<string, unknown>;
    return `Run ${String(r.run_id)}: Return ${(Number(m.total_return ?? 0) * 100).toFixed(2)}% | Sharpe ${String(m.sharpe ?? "—")}`;
  }
  if (name === "get_portfolio") {
    const totals = (r.totals ?? {}) as Record<string, unknown>;
    const hCount = Array.isArray(r.holdings) ? r.holdings.length : 0;
    const pCount = Array.isArray(r.positions) ? r.positions.length : 0;
    return `INR Total: ${totals.inr ?? "unavailable"} | ${hCount} holdings, ${pCount} positions`;
  }
  if (name === "get_options_chain") {
    return `${String(r.ticker)} spot=${String(r.underlying_price)} PCR=${String(r.put_call_ratio ?? "—")} [${String(r.source)}]`;
  }
  if (name === "screen_universe_momentum") {
    const rows = Array.isArray(r.rows) ? (r.rows as Array<Record<string, unknown>>) : [];
    const top = rows.slice(0, 3).map((row) => `${String(row.symbol)}(${String(row.ret_window_pct)}%)`).join(", ");
    const syncNote = r.auto_gap_sync_triggered ? " [gap sync started]" : "";
    return `Screened ${String(r.universe_count ?? "?")} symbols (${String(r.lookback_days ?? 63)}d): ${top || "no rows"}${syncNote}`;
  }
  if (name === "get_market_breadth") {
    const rows = Array.isArray(r.rows) ? (r.rows as Array<Record<string, unknown>>) : [];
    const latest = rows[0];
    return latest
      ? `Breadth DMA${String(r.dma ?? 50)} (${String(latest.date)}): ${String(latest.pct_above_dma)}% above DMA`
      : `Breadth DMA${String(r.dma ?? 50)}: no rows`;
  }
  if (name === "query_datalake_sql") {
    return `DuckDB query returned ${String(r.row_count ?? 0)} rows`;
  }
  if (name === "run_intraday_screener") {
    const rows = Array.isArray(r.rows) ? (r.rows as Array<Record<string, unknown>>) : [];
    const top = rows.slice(0, 3).map((row) => `${String(row.symbol)}(${String(row.rel_vol)}x)`).join(", ");
    return `Intraday scan @${String(r.scan_time ?? "09:45")} (${String(r.as_of_date ?? "")}): ${rows.length} picks${top ? ` — ${top}` : ""}`;
  }
  if (name === "backtest_intraday_screener") {
    const m = (r.metrics ?? {}) as Record<string, unknown>;
    return `Screener Backtest ${String(r.run_id ?? "")}: ${String(m.trade_count ?? 0)} trades, Return ${(Number(m.total_return ?? 0) * 100).toFixed(2)}%, Win ${(Number(m.win_rate ?? 0) * 100).toFixed(1)}%`;
  }
  if (name === "sync_datalake_gaps") {
    const st = (r.gap_sync_status ?? {}) as Record<string, unknown>;
    return `Gap sync status: ${String(st.status ?? (r.ok ? "ok" : "error"))}`;
  }
  if (name === "propose_order") {
    return `Proposal ${String(r.proposal_id)}: ${String(r.side)} ${String(r.quantity)} ${String(r.instrument)} (awaiting confirmation)`;
  }
  return JSON.stringify(result).slice(0, 140);
}

export async function executeAgentTool(
  name: string,
  rawArgs: string | Record<string, unknown>,
  ctx: ToolExecutionContext = {},
  opts: { allowProposal?: boolean } = {},
): Promise<{ ok: boolean; data: unknown; preview: string }> {
  const def = TOOL_MAP.get(name);
  if (!def) {
    const err = { ok: false, error: `Unknown tool: ${name}` };
    return { ok: false, data: err, preview: err.error };
  }
  if (def.safety === "proposal" && opts.allowProposal === false) {
    const err = { ok: false, error: `Tool "${name}" is disabled in read-only Swarm mode` };
    return { ok: false, data: err, preview: err.error };
  }
  try {
    const parsed = parseRawArgs(rawArgs);
    const validated = validateAndCoerceArgs(def.parameters, parsed);
    const data = await def.execute(validated, ctx);
    const preview = summarizeToolPreview(name, data);
    return { ok: true, data, preview };
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    return { ok: false, data: { error: msg }, preview: msg.slice(0, 140) };
  }
}

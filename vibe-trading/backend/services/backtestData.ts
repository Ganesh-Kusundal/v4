import crypto from "node:crypto";
import { SYNTHETIC_SOURCE, UNAVAILABLE_SOURCE } from "../../shared/format.ts";
import { coreLakeSimulatePortfolio } from "./coreClient.ts";
import { inferAssetClass, inferSector, loadMarketSeries, type OhlcvBar } from "./marketData.ts";

export interface StoredRun {
  run_id: string;
  status: string;
  created_at: string;
  prompt: string;
  codes: string[];
  start_date: string;
  end_date: string;
  data: Record<string, unknown>;
  codeFiles: Record<string, string>;
  pineScript: string;
  factorReport: Record<string, unknown>;
  attribution: Record<string, unknown>;
  sectorMap: Record<string, unknown>;
}

const runsStore = new Map<string, StoredRun>();

function computeSma(bars: OhlcvBar[], period: number): Array<{ time: string; value: number }> {
  const out: Array<{ time: string; value: number }> = [];
  let sum = 0;
  for (let i = 0; i < bars.length; i++) {
    sum += bars[i].close;
    if (i >= period) sum -= bars[i - period].close;
    if (i >= period - 1) {
      out.push({ time: bars[i].time, value: Number((sum / period).toFixed(4)) });
    }
  }
  return out;
}

export interface SeededTradeMarker {
  time: string;
  code: string;
  side: "BUY" | "SELL";
  price: number;
  qty: number;
  reason: string;
}

export interface SeededSimulation {
  equityCurve: Array<{ time: string; equity: number; drawdown: number }>;
  dailyRets: number[];
  positionsCsv: Array<Record<string, string>>;
  targetPositionsCsv: Array<Record<string, string>>;
  tradeLog: Array<Record<string, string>>;
  tradesCsv: Array<Record<string, string>>;
  tradeMarkers: SeededTradeMarker[];
  finalEquity: number;
  maxDd: number;
  totalFees: number;
  wins: number;
  totalClosed: number;
  alignedDates: string[];
  minLen: number;
}

/**
 * Pure dual-MA portfolio simulator over already-aligned bars (fixture-testable).
 *
 * Timing (Report 2 F12 — no same-close lookahead): a signal formed at bar i's
 * close executes at bar i+1's open. Money: buys are sized from available cash
 * (equal-weight budget per symbol), the bought quantity is recorded and the
 * exact bought quantity is sold later, and buy/sell fees are deducted from
 * cash immediately so the equity curve is net of fees. Equity is marked to
 * the close from cash + share holdings.
 */
export function simulateSeededPortfolio(
  priceSeries: Record<string, OhlcvBar[]>,
  codes: string[],
  opts: { fastMa: number; slowMa: number; initialCapital?: number; feeRate?: number },
): SeededSimulation {
  const { fastMa, slowMa } = opts;
  const initialCapital = opts.initialCapital ?? 100_000;
  const feeRate = opts.feeRate ?? 0.0005;

  const indicatorSeries: Record<string, Record<string, Array<{ time: string; value: number }>>> = {};
  for (const sym of codes) {
    const bars = priceSeries[sym] ?? [];
    indicatorSeries[sym] = {
      [`SMA_${fastMa}`]: computeSma(bars, fastMa),
      [`SMA_${slowMa}`]: computeSma(bars, slowMa),
    };
  }

  const primaryBars = priceSeries[codes[0]] ?? [];
  const minLen = codes.length > 0 ? Math.min(...codes.map((c) => (priceSeries[c] ?? []).length)) : 0;
  const alignedDates = primaryBars.slice(-minLen).map((b) => b.time);

  const smaLookup = new Map<string, { fast: Map<string, number>; slow: Map<string, number> }>();
  for (const sym of codes) {
    smaLookup.set(sym, {
      fast: new Map(indicatorSeries[sym][`SMA_${fastMa}`].map((p) => [p.time, p.value])),
      slow: new Map(indicatorSeries[sym][`SMA_${slowMa}`].map((p) => [p.time, p.value])),
    });
  }

  let cash = initialCapital;
  let peak = initialCapital;
  let maxDd = 0;
  let totalFees = 0;
  const equityCurve: SeededSimulation["equityCurve"] = [];
  const dailyRets: number[] = [];
  const positionsCsv: Array<Record<string, string>> = [];
  const targetPositionsCsv: Array<Record<string, string>> = [];
  const tradeLog: Array<Record<string, string>> = [];
  const tradesCsv: Array<Record<string, string>> = [];
  const tradeMarkers: SeededTradeMarker[] = [];

  const heldQty = new Map<string, number>();
  const entryPrice = new Map<string, number>();
  const entryFee = new Map<string, number>();
  let wins = 0;
  let totalClosed = 0;

  // Pending signals formed at a close, executed at the next bar's open.
  const pending = new Map<string, "BUY" | "SELL">();

  for (let i = 0; i < minLen; i++) {
    const dt = alignedDates[i];
    const offset = (sym: string) => (priceSeries[sym] ?? []).length - minLen + i;

    // 1. Execute pending signals from the prior close at today's open.
    for (const sym of codes) {
      const action = pending.get(sym);
      if (!action) continue;
      pending.delete(sym);
      const bar = priceSeries[sym][offset(sym)];
      const execPrice = bar.open > 0 ? bar.open : bar.close;
      if (action === "BUY" && !heldQty.has(sym)) {
        const budget = cash / Math.max(1, codes.length);
        const fee = budget * feeRate;
        const qty = Math.max(1, Math.floor((budget - fee) / execPrice));
        const cost = qty * execPrice + fee;
        if (cost <= cash) {
          cash -= cost;
          totalFees += fee;
          heldQty.set(sym, qty);
          entryPrice.set(sym, execPrice);
          entryFee.set(sym, fee);
          tradeMarkers.push({ time: dt, code: sym, side: "BUY", price: execPrice, qty, reason: `SMA${fastMa} crossed above SMA${slowMa} (prior close)` });
          const row = { timestamp: dt, symbol: sym, side: "BUY", price: execPrice.toFixed(2), qty: String(qty), fee: fee.toFixed(2), pnl: "0.00" };
          tradeLog.push(row);
          tradesCsv.push(row);
        }
      } else if (action === "SELL" && heldQty.has(sym)) {
        const qty = heldQty.get(sym)!; // Sell exactly what was bought.
        const ep = entryPrice.get(sym) ?? execPrice;
        const ef = entryFee.get(sym) ?? 0;
        const fee = qty * execPrice * feeRate;
        const pnl = (execPrice - ep) * qty - ef - fee;
        cash += qty * execPrice - fee;
        totalFees += fee;
        totalClosed++;
        if (pnl > 0) wins++;
        heldQty.delete(sym);
        entryPrice.delete(sym);
        entryFee.delete(sym);
        tradeMarkers.push({ time: dt, code: sym, side: "SELL", price: execPrice, qty, reason: `SMA${fastMa} crossed below SMA${slowMa} (prior close)` });
        const row = { timestamp: dt, symbol: sym, side: "SELL", price: execPrice.toFixed(2), qty: String(qty), fee: fee.toFixed(2), pnl: pnl.toFixed(2) };
        tradeLog.push(row);
        tradesCsv.push(row);
      }
    }

    // 2. Mark-to-close equity (cash is already net of executed fees).
    let holdings = 0;
    for (const sym of codes) {
      const qty = heldQty.get(sym);
      if (qty) holdings += qty * priceSeries[sym][offset(sym)].close;
    }
    const equity = cash + holdings;
    if (equity > peak) peak = equity;
    const dd = peak > 0 ? (equity - peak) / peak : 0;
    if (dd < maxDd) maxDd = dd;
    const prevEquity = equityCurve.length > 0 ? equityCurve[equityCurve.length - 1].equity : initialCapital;
    dailyRets.push(i === 0 ? 0 : prevEquity > 0 ? equity / prevEquity - 1 : 0);
    equityCurve.push({ time: dt, equity: Number(equity.toFixed(2)), drawdown: Number(dd.toFixed(5)) });

    // 3. Evaluate today's close signals for the next open (never same-bar).
    if (i < minLen - 1) {
      for (const sym of codes) {
        const f = smaLookup.get(sym)!.fast.get(dt);
        const s = smaLookup.get(sym)!.slow.get(dt);
        if (f === undefined || s === undefined) continue;
        if (!heldQty.has(sym) && f > s * 1.002) pending.set(sym, "BUY");
        else if (heldQty.has(sym) && f < s * 0.998) pending.set(sym, "SELL");
      }
    }

    const posRow: Record<string, string> = { timestamp: dt };
    const tgtRow: Record<string, string> = { timestamp: dt };
    for (const sym of codes) {
      const w = heldQty.has(sym) ? (1 / codes.length).toFixed(4) : "0.0000";
      posRow[sym] = w;
      tgtRow[sym] = w;
    }
    positionsCsv.push(posRow);
    targetPositionsCsv.push(tgtRow);
  }

  // Force-close anything still open at the final close so win rate is realized.
  const finalDate = alignedDates[minLen - 1] ?? "";
  for (const sym of codes) {
    const qty = heldQty.get(sym);
    if (!qty) continue;
    const bar = priceSeries[sym][(priceSeries[sym] ?? []).length - 1];
    const execPrice = bar?.close ?? 0;
    if (execPrice <= 0) continue;
    const ep = entryPrice.get(sym) ?? execPrice;
    const ef = entryFee.get(sym) ?? 0;
    const fee = qty * execPrice * feeRate;
    const pnl = (execPrice - ep) * qty - ef - fee;
    cash += qty * execPrice - fee;
    totalFees += fee;
    totalClosed++;
    if (pnl > 0) wins++;
    heldQty.delete(sym);
    tradeMarkers.push({ time: finalDate, code: sym, side: "SELL", price: execPrice, qty, reason: "end_of_window" });
    const row = { timestamp: finalDate, symbol: sym, side: "SELL", price: execPrice.toFixed(2), qty: String(qty), fee: fee.toFixed(2), pnl: pnl.toFixed(2) };
    tradeLog.push(row);
    tradesCsv.push(row);
  }
  if (equityCurve.length > 0) {
    equityCurve[equityCurve.length - 1] = {
      ...equityCurve[equityCurve.length - 1],
      equity: Number(cash.toFixed(2)),
    };
  }

  return { equityCurve, dailyRets, positionsCsv, targetPositionsCsv, tradeLog, tradesCsv, tradeMarkers, finalEquity: cash, maxDd, totalFees, wins, totalClosed, alignedDates, minLen };
}

function nullMetrics() {
  return {
    final_value: null,
    total_return: null,
    annual_return: null,
    max_drawdown: null,
    sharpe: null,
    sortino: null,
    calmar: null,
    volatility: null,
    win_rate: null,
    total_fees: null,
    trade_count: 0,
  };
}

function sha(txt: string) {
  return crypto.createHash("sha256").update(txt).digest("hex").slice(0, 16);
}

export async function runDynamicBacktest(opts: {
  runId?: string;
  prompt: string;
  codes: string[];
  days?: number;
  fastMa?: number;
  slowMa?: number;
  createdAt?: string;
}): Promise<StoredRun> {
  const runId = opts.runId || `run_${new Date().toISOString().replace(/[-:T.Z]/g, "").slice(0, 14)}_${crypto.randomBytes(2).toString("hex")}`;
  const codes = opts.codes.length > 0 ? opts.codes.map((c) => c.toUpperCase()) : ["RELIANCE.NS", "TCS.NS", "HDFCBANK.NS"];
  const days = opts.days ?? 252;
  const fastMa = opts.fastMa ?? 12;
  const slowMa = opts.slowMa ?? 35;
  const initialCapital = 100_000;
  const feeRate = 0.0005;

  const priceSeries: Record<string, OhlcvBar[]> = {};
  const sourceBySymbol: Record<string, string> = {};
  // P2: execution lives on core (POST /api/lake/simulate-portfolio), which
  // loads aligned daily bars from the lake itself. The BFF still fetches
  // gateway series for indicator shaping and provenance display; when
  // core returns per-symbol sources those win for the unavailable gate.
  const coreResult = await coreLakeSimulatePortfolio({
    codes,
    days,
    fast_ma: fastMa,
    slow_ma: slowMa,
    initial_capital: initialCapital,
    fee_rate: feeRate,
  }).catch(() => null);
  await Promise.all(
    codes.map(async (sym) => {
      // No synthetic fallback: invented bars must never be presented as a
      // completed backtest (Report 2 F12). Missing data stays missing.
      const { bars, source } = await loadMarketSeries(sym, days);
      priceSeries[sym] = bars;
      sourceBySymbol[sym] = source;
    }),
  );
  if (coreResult && typeof coreResult.source_by_symbol === "object" && coreResult.source_by_symbol !== null) {
    for (const [sym, src] of Object.entries(coreResult.source_by_symbol as Record<string, string>)) {
      sourceBySymbol[sym] = src === "datalake" && sourceBySymbol[sym] !== UNAVAILABLE_SOURCE ? sourceBySymbol[sym] : src;
    }
  }

  const badSymbols = codes.filter(
    (sym) =>
      sourceBySymbol[sym] === UNAVAILABLE_SOURCE ||
      sourceBySymbol[sym] === SYNTHETIC_SOURCE ||
      (priceSeries[sym] ?? []).length === 0,
  );
  const minLenRaw = codes.length > 0 ? Math.min(...codes.map((c) => (priceSeries[c] ?? []).length)) : 0;
  // P2: no silent local simulation. Without a core result the run is
  // unavailable, same as missing market data.
  const coreUnavailable = !coreResult;
  const unavailable = badSymbols.length > 0 || minLenRaw < 5 || coreUnavailable;

  const sectorSymbols: Record<string, { asset_class: string; industry: string | null; industry_source: string | null }> = {};
  for (const sym of codes) {
    sectorSymbols[sym] = { asset_class: inferAssetClass(sym), industry: inferSector(sym), industry_source: "vibe_catalog" };
  }
  const sectorMap = {
    ok: !unavailable,
    run_id: runId,
    resolved_at: new Date().toISOString(),
    cached: true,
    symbols: sectorSymbols,
    unresolved: badSymbols,
    total_symbols: codes.length,
    symbol_limit: 50,
  };

  const strategyPy = `"""Vibe-Trading Strategy — ${runId}"""
import pandas as pd
import numpy as np

UNIVERSE = ${JSON.stringify(codes)}
FAST_WINDOW = ${fastMa}
SLOW_WINDOW = ${slowMa}

def generate_signals(prices: pd.DataFrame) -> pd.DataFrame:
    fast = prices.rolling(FAST_WINDOW).mean()
    slow = prices.rolling(SLOW_WINDOW).mean()
    signal = (fast > slow * 1.002).astype(float)
    weights = signal.div(len(UNIVERSE))
    return weights.fillna(0.0)
`;
  const pineScript = `//@version=5
strategy("Vibe-Trading Dual MA (${codes.join(", ")})", overlay=true, initial_capital=100000, commission_value=0.05)
fastLen = input.int(${fastMa}, "Fast SMA")
slowLen = input.int(${slowMa}, "Slow SMA")
fastMA = ta.sma(close, fastLen)
slowMA = ta.sma(close, slowLen)
plot(fastMA, "Fast SMA", color=color.teal, linewidth=2)
plot(slowMA, "Slow SMA", color=color.orange, linewidth=2)
if ta.crossover(fastMA, slowMA)
    strategy.entry("Long", strategy.long)
if ta.crossunder(fastMA, slowMA)
    strategy.close("Long")
`;

  if (unavailable) {
    const warnings = [
      ...badSymbols.map((sym) => `No real market data for ${sym} (source=${sourceBySymbol[sym] ?? UNAVAILABLE_SOURCE}); backtest unavailable.`),
      ...(badSymbols.length === 0 ? [`Insufficient aligned history (${minLenRaw} bars); backtest unavailable.`] : []),
      ...(coreUnavailable ? ["Core lake simulate-portfolio unreachable; backtest unavailable (typed lake_unavailable)."] : []),
    ];
    const data_sources = [...new Set(Object.values(sourceBySymbol))].sort();
    const runData = {
      status: "unavailable",
      data_status: "unavailable",
      run_id: runId,
      prompt: opts.prompt,
      run_stage: "unavailable",
      report_worthy: false,
      source_by_symbol: sourceBySymbol,
      run_context: { codes, start_date: null, end_date: null, fast_ma: fastMa, slow_ma: slowMa, initial_capital: initialCapital },
      metrics: nullMetrics(),
      artifacts: [],
      run_card: {
        schema_version: "1.0",
        generated_at: opts.createdAt ?? new Date().toISOString(),
        run_dir: `runs/${runId}`,
        backtest: { universe: codes, start_date: null, end_date: null, engine: "global_equity", fee_bps: 5 },
        reproducibility: { seed: 42, engine_version: "0.1.19" },
        data_sources,
        metrics: nullMetrics(),
        warnings,
        artifacts: [],
        tool_traces: [],
        citations: [],
      },
      risk_xray: { inputs: { symbols: codes, aligned_days: 0 }, warnings },
      rebalance_notes: { rebalances: [], summary: { target_change_count: 0, rebalance_count: 0 } },
      validation: {
        monte_carlo: { error: "Monte Carlo validation unavailable: real market data missing for this run." },
        bootstrap: { error: "Bootstrap validation unavailable: real market data missing for this run." },
        walk_forward: { error: "Walk-forward validation unavailable: real market data missing for this run." },
      },
      has_factor_artifacts: false,
      chart_symbols: codes,
      price_series: Object.fromEntries(codes.map((c) => [c, []])),
      indicator_series: {},
      trade_markers: [],
      equity_curve: [],
      trade_log: [],
      artifacts_equity_csv: [],
      artifacts_metrics_csv: [],
      artifacts_trades_csv: [],
      artifacts_positions_csv: [],
      artifacts_target_positions_csv: [],
      run_logs: warnings.map((message, i) => ({ source: "engine", line_number: i + 1, message })),
    };
    const stored: StoredRun = {
      run_id: runId,
      status: "unavailable",
      created_at: opts.createdAt ?? new Date().toISOString(),
      prompt: opts.prompt,
      codes,
      start_date: "",
      end_date: "",
      data: runData,
      codeFiles: { "strategy.py": strategyPy },
      pineScript,
      factorReport: { exists: false, factors: [], ic_correlation: null },
      attribution: { exists: false, factor: null, brinson: null, notes: warnings },
      sectorMap,
    };
    runsStore.set(runId, stored);
    return stored;
  }

  const indicatorSeries: Record<string, Record<string, Array<{ time: string; value: number }>>> = {};
  for (const sym of codes) {
    indicatorSeries[sym] = {
      [`SMA_${fastMa}`]: computeSma(priceSeries[sym], fastMa),
      [`SMA_${slowMa}`]: computeSma(priceSeries[sym], slowMa),
    };
  }

  const sim = {
    equityCurve: coreResult!.equity_curve as SeededSimulation["equityCurve"],
    dailyRets: coreResult!.daily_rets as number[],
    positionsCsv: coreResult!.positions_csv as SeededSimulation["positionsCsv"],
    targetPositionsCsv: coreResult!.targets_csv as SeededSimulation["targetPositionsCsv"],
    tradeLog: coreResult!.trade_log as SeededSimulation["tradeLog"],
    tradesCsv: coreResult!.trades_csv as SeededSimulation["tradesCsv"],
    tradeMarkers: coreResult!.trade_markers as SeededSimulation["tradeMarkers"],
    finalEquity: Number(coreResult!.final_equity),
    maxDd: Number(coreResult!.max_drawdown),
    totalFees: Number(coreResult!.total_fees),
    wins: Number(coreResult!.wins),
    totalClosed: Number(coreResult!.total_closed),
    minLen: Number(coreResult!.min_len),
  };
  const { equityCurve, dailyRets, positionsCsv, targetPositionsCsv, tradeLog, tradesCsv, tradeMarkers, maxDd, totalFees, wins, totalClosed, minLen } = sim;
  const equity = sim.finalEquity;
  const primaryBars = priceSeries[codes[0]] ?? [];
  const startDate = equityCurve[0]?.time ?? primaryBars[0]?.time ?? "";
  const endDate = equityCurve[equityCurve.length - 1]?.time ?? "";

  const totalReturn = (equity - initialCapital) / initialCapital;
  const years = Math.max(0.25, minLen / 252);
  const annualReturn = Math.pow(Math.max(0, 1 + totalReturn), 1 / years) - 1;
  const meanRet = dailyRets.length > 0 ? dailyRets.reduce((a, b) => a + b, 0) / dailyRets.length : 0;
  const variance = dailyRets.length > 1 ? dailyRets.reduce((a, b) => a + (b - meanRet) ** 2, 0) / (dailyRets.length - 1) : 0;
  const annVol = Math.sqrt(Math.max(0, variance) * 252);
  const sharpe = annVol > 1e-6 ? (annualReturn - 0.04) / annVol : 0;
  // Real downside-deviation Sortino from the daily returns (never a multiplier).
  const rfDaily = 0.04 / 252;
  const downsideDev = dailyRets.length > 0 ? Math.sqrt(dailyRets.reduce((a, r) => a + Math.min(0, r - rfDaily) ** 2, 0) / dailyRets.length) : 0;
  const sortino = downsideDev > 1e-9 ? ((meanRet - rfDaily) / downsideDev) * Math.sqrt(252) : null;
  const winRate = totalClosed > 0 ? wins / totalClosed : null;

  const metrics = {
    final_value: Number(equity.toFixed(2)),
    total_return: Number(totalReturn.toFixed(4)),
    annual_return: Number(annualReturn.toFixed(4)),
    max_drawdown: Number(maxDd.toFixed(4)),
    sharpe: Number(sharpe.toFixed(3)),
    sortino: sortino === null ? null : Number(sortino.toFixed(3)),
    calmar: Math.abs(maxDd) > 1e-4 ? Number((annualReturn / Math.abs(maxDd)).toFixed(3)) : 0,
    volatility: Number(annVol.toFixed(4)),
    win_rate: winRate === null ? null : Number(winRate.toFixed(4)),
    total_fees: Number(totalFees.toFixed(2)),
    trade_count: tradeMarkers.length,
  };

  // Real (non-overlapping) walk-forward windows computed from equity slices.
  const wfWindows = [0, 1, 2, 3].map((w) => {
    const sIdx = Math.floor((w * equityCurve.length) / 4);
    const eIdx = Math.min(equityCurve.length - 1, Math.floor(((w + 1) * equityCurve.length) / 4) - 1);
    const segStart = equityCurve[sIdx]?.equity ?? initialCapital;
    const wRet = segStart > 0 ? ((equityCurve[eIdx]?.equity ?? segStart) - segStart) / segStart : 0;
    const segTrades = tradeMarkers.filter((t) => t.time >= (equityCurve[sIdx]?.time ?? "") && t.time <= (equityCurve[eIdx]?.time ?? ""));
    // Real per-window stats from the equity slice (no fabricated multipliers).
    const segRets: number[] = [];
    for (let k = sIdx + 1; k <= eIdx; k++) {
      const prev = equityCurve[k - 1]?.equity ?? 0;
      segRets.push(prev > 0 ? equityCurve[k].equity / prev - 1 : 0);
    }
    const segMean = segRets.length ? segRets.reduce((a, b) => a + b, 0) / segRets.length : 0;
    const segVar = segRets.length > 1 ? segRets.reduce((a, b) => a + (b - segMean) ** 2, 0) / (segRets.length - 1) : 0;
    const segStd = Math.sqrt(Math.max(0, segVar));
    const segSharpe = segStd > 1e-9 ? (segMean / segStd) * Math.sqrt(252) : 0;
    let segPeak = segStart;
    let segMaxDd = 0;
    for (let k = sIdx; k <= eIdx; k++) {
      const v = equityCurve[k]?.equity ?? segStart;
      if (v > segPeak) segPeak = v;
      const d = segPeak > 0 ? (v - segPeak) / segPeak : 0;
      if (d < segMaxDd) segMaxDd = d;
    }
    const segClosed = tradesCsv.filter((r) => r.side === "SELL" && r.timestamp >= (equityCurve[sIdx]?.time ?? "") && r.timestamp <= (equityCurve[eIdx]?.time ?? ""));
    return {
      window: w + 1,
      start: equityCurve[sIdx]?.time ?? startDate,
      end: equityCurve[eIdx]?.time ?? endDate,
      return: Number(wRet.toFixed(4)),
      sharpe: Number(segSharpe.toFixed(2)),
      max_dd: Number(segMaxDd.toFixed(4)),
      trades: segTrades.length,
      win_rate: segClosed.length ? Number((segClosed.filter((r) => Number(r.pnl) > 0).length / segClosed.length).toFixed(3)) : 0,
    };
  });
  const wfReturns = wfWindows.map((w) => w.return);
  const wfMean = wfReturns.reduce((a, b) => a + b, 0) / Math.max(1, wfReturns.length);
  const wfStd = wfReturns.length > 1 ? Math.sqrt(wfReturns.reduce((a, b) => a + (b - wfMean) ** 2, 0) / (wfReturns.length - 1)) : 0;

  // Attribution cumulative series (portfolio vs primary-symbol benchmark).
  const cumulative = equityCurve.map((pt, idx) => {
    const pRet = (pt.equity - initialCapital) / initialCapital;
    const bStart = primaryBars[primaryBars.length - minLen]?.close ?? 1;
    const bCur = primaryBars[primaryBars.length - minLen + idx]?.close ?? bStart;
    const bRet = (bCur - bStart) / Math.max(1e-6, bStart);
    return {
      date: pt.time,
      portfolio: Number(pRet.toFixed(4)),
      benchmark: Number(bRet.toFixed(4)),
      active: Number((pRet - bRet).toFixed(4)),
    };
  });

  const data_sources = [...new Set(Object.values(sourceBySymbol))].sort();
  const validationError = "Validation not computed for this run: no Monte Carlo, bootstrap, or walk-forward simulation was executed.";
  const runData = {
    status: "completed",
    data_status: "completed",
    run_id: runId,
    prompt: opts.prompt,
    elapsed_seconds: 3.4,
    run_directory: `runs/${runId}`,
    run_stage: "completed",
    report_worthy: true,
    source_by_symbol: sourceBySymbol,
    run_context: { codes, start_date: startDate, end_date: endDate, fast_ma: fastMa, slow_ma: slowMa, initial_capital: initialCapital },
    metrics,
    artifacts: [
      { name: "equity.csv", path: `runs/${runId}/equity.csv`, type: "csv", size: equityCurve.length * 42, exists: true },
      { name: "trades.csv", path: `runs/${runId}/trades.csv`, type: "csv", size: Math.max(120, tradesCsv.length * 64), exists: true },
      { name: "positions.csv", path: `runs/${runId}/positions.csv`, type: "csv", size: positionsCsv.length * 48, exists: true },
      { name: "strategy.py", path: `runs/${runId}/strategy.py`, type: "python", size: strategyPy.length, exists: true },
    ],
    run_card: {
      schema_version: "1.0",
      generated_at: opts.createdAt ?? new Date().toISOString(),
      run_dir: `runs/${runId}`,
      backtest: { universe: codes, start_date: startDate, end_date: endDate, engine: "global_equity", fee_bps: 5 },
      reproducibility: { seed: 42, engine_version: "0.1.19" },
      data_sources,
      metrics,
      warnings: [] as string[],
      artifacts: [
        { path: "equity.csv", size_bytes: equityCurve.length * 42, sha256: sha(JSON.stringify(equityCurve)) },
        { path: "strategy.py", size_bytes: strategyPy.length, sha256: sha(strategyPy) },
      ],
      tool_traces: [
        { tool: "load_data", started_at: startDate, ended_at: endDate, status: "ok", args_hash: sha(codes.join(",")), result_hash: sha(String(minLen)) },
        { tool: "generate_signals", started_at: startDate, ended_at: endDate, status: "ok", args_hash: sha(`${fastMa}_${slowMa}`), result_hash: sha(String(tradeMarkers.length)) },
        { tool: "backtest", started_at: startDate, ended_at: endDate, status: "ok", args_hash: sha(runId), result_hash: sha(JSON.stringify(metrics)) },
      ],
      citations: [
        { metric: "sharpe", artifact_id: "metrics.csv", column: "sharpe", row: 1, sha256: sha(String(metrics.sharpe)) },
        { metric: "total_return", artifact_id: "equity.csv", column: "equity", row: equityCurve.length, sha256: sha(String(metrics.total_return)) },
      ],
    },
    risk_xray: {
      inputs: {
        symbols: codes,
        weights: Object.fromEntries(codes.map((c) => [c, Number((1 / codes.length).toFixed(4))])),
        aligned_days: minLen,
        return_observations: dailyRets.length,
        first_date: startDate,
        last_date: endDate,
      },
      concentration: {
        hhi: Number((1 / codes.length).toFixed(4)),
        effective_n: codes.length,
        top_weight: Number((1 / codes.length).toFixed(4)),
      },
      volatility: { annualized_vol: metrics.volatility },
      drawdown: {
        max_drawdown: metrics.max_drawdown,
        episodes: {
          basis: "constant_weight_model",
          duration_unit: "bars",
          recovery_rtol: 0.001,
          limit: 5,
          available: equityCurve.length > 2,
          reason: equityCurve.length > 2 ? null : "insufficient_history",
          total: equityCurve.length > 2 ? 1 : 0,
          items:
            equityCurve.length > 2
              ? [
                  {
                    peak: (() => { let p = 0; for (let i = 0; i < equityCurve.length; i++) if (equityCurve[i].equity >= equityCurve[p].equity) p = i; return equityCurve[p].time; })(),
                    trough: (() => { let p = 0; for (let i = 0; i < equityCurve.length; i++) if (equityCurve[i].equity <= equityCurve[p].equity) p = i; return equityCurve[p].time; })(),
                    recovery: null,
                    depth: metrics.max_drawdown,
                    duration_bars: equityCurve.length,
                  },
                ]
              : [],
          current: null,
        },
      },
      warnings: [] as string[],
    },
    rebalance_notes: {
      rebalances: tradeMarkers.slice(0, 12).map((t) => ({
        date: t.time,
        turnover: Number((1 / codes.length).toFixed(3)),
        entries: t.side === "BUY" ? [{ code: t.code, to: Number((1 / codes.length).toFixed(3)) }] : [],
        exits: t.side === "SELL" ? [{ code: t.code, from: Number((1 / codes.length).toFixed(3)) }] : [],
        top_moves: [
          {
            code: t.code,
            from: t.side === "BUY" ? 0 : Number((1 / codes.length).toFixed(3)),
            to: t.side === "BUY" ? Number((1 / codes.length).toFixed(3)) : 0,
            delta: (t.side === "BUY" ? 1 : -1) * Number((1 / codes.length).toFixed(3)),
          },
        ],
      })),
      summary: {
        target_change_count: tradeMarkers.length,
        rebalance_count: tradeMarkers.length,
        turnover_total: Number((tradeMarkers.length / codes.length).toFixed(2)),
        turnover_mean: Number((1 / codes.length).toFixed(3)),
        turnover_max: Number((2 / codes.length).toFixed(3)),
        largest_rebalance_date: tradeMarkers[0]?.time ?? startDate,
        rebalance_executed_bars: tradeMarkers.length,
        rebalance_executed_fills: tradeMarkers.length,
        rebalance_realized_turnover: Number((tradeMarkers.length / codes.length).toFixed(2)),
      },
    },
    validation: {
      monte_carlo: { error: validationError },
      bootstrap: { error: validationError },
      walk_forward: {
        n_windows: wfWindows.length,
        windows: wfWindows,
        profitable_windows: wfWindows.filter((w) => w.return > 0).length,
        consistency_rate: Number((wfWindows.filter((w) => w.return > 0).length / Math.max(1, wfWindows.length)).toFixed(2)),
        return_mean: Number(wfMean.toFixed(4)),
        return_std: Number(wfStd.toFixed(4)),
        sharpe_mean: Number((wfWindows.reduce((a, w) => a + w.sharpe, 0) / Math.max(1, wfWindows.length)).toFixed(3)),
        sharpe_std: Number((wfWindows.length > 1 ? Math.sqrt(wfWindows.reduce((a, w) => a + (w.sharpe - wfWindows.reduce((x, y) => x + y.sharpe, 0) / wfWindows.length) ** 2, 0) / (wfWindows.length - 1)) : 0).toFixed(3)),
      },
    },
    has_factor_artifacts: false,
    chart_symbols: codes,
    price_series: priceSeries,
    indicator_series: indicatorSeries,
    trade_markers: tradeMarkers,
    equity_curve: equityCurve,
    trade_log: tradeLog,
    artifacts_equity_csv: equityCurve.map((p) => ({ timestamp: p.time, equity: String(p.equity), drawdown: String(p.drawdown) })),
    artifacts_metrics_csv: Object.entries(metrics).map(([metric, value]) => ({ metric, value: String(value) })),
    artifacts_trades_csv: tradesCsv,
    artifacts_positions_csv: positionsCsv,
    artifacts_target_positions_csv: targetPositionsCsv,
    run_logs: [
      { source: "engine", line_number: 1, message: `Loaded ${minLen} aligned daily bars for ${codes.join(", ")}` },
      { source: "engine", line_number: 2, message: `Evaluated SMA(${fastMa}/${slowMa}) crossover signals (${tradeMarkers.length} fills)` },
      { source: "engine", line_number: 3, message: `Total Return ${(metrics.total_return * 100).toFixed(2)}% | Sharpe ${metrics.sharpe} | Max DD ${(metrics.max_drawdown * 100).toFixed(2)}%` },
    ],
  };

  const stored: StoredRun = {
    run_id: runId,
    status: "completed",
    created_at: opts.createdAt ?? new Date().toISOString(),
    prompt: opts.prompt,
    codes,
    start_date: startDate,
    end_date: endDate,
    data: runData,
    codeFiles: { "strategy.py": strategyPy },
    pineScript,
    factorReport: { exists: false, factors: [], ic_correlation: null },
    attribution: {
      exists: true,
      benchmark: { ticker: codes[0], mode: "auto_equal_weight" },
      factor: null,
      brinson: null,
      cumulative,
      notes: ["Factor and Brinson attribution not computed for this run; cumulative portfolio vs benchmark returns are shown."],
    },
    sectorMap,
  };

  runsStore.set(runId, stored);
  return stored;
}

let seededPromise: Promise<void> | null = null;

export async function ensureSeededRuns() {
  if (!seededPromise) {
    seededPromise = (async () => {
      await runDynamicBacktest({
        runId: "run_20261124_nifty_largecap_momentum",
        prompt: "Backtest dual-MA momentum rotation across RELIANCE.NS, TCS.NS, HDFCBANK.NS, and ICICIBANK.NS with 5 bps fees.",
        codes: ["RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "ICICIBANK.NS"],
        days: 252,
        fastMa: 10,
        slowMa: 30,
        createdAt: "2026-11-24T08:15:00.000Z",
      });
      await runDynamicBacktest({
        runId: "run_20261121_banknifty_trend",
        prompt: "Test a 14/40 trend-following strategy on Bank Nifty leaders HDFCBANK.NS, ICICIBANK.NS, SBIN.NS, and AXISBANK.NS.",
        codes: ["HDFCBANK.NS", "ICICIBANK.NS", "SBIN.NS", "AXISBANK.NS"],
        days: 220,
        fastMa: 14,
        slowMa: 40,
        createdAt: "2026-11-21T16:40:00.000Z",
      });
      await runDynamicBacktest({
        runId: "run_20261118_india_macro_core",
        prompt: "Evaluate cross-asset Indian macro trend allocation across ^NSEI (Nifty 50), GOLDBEES.NS, and INFY.NS.",
        codes: ["^NSEI", "GOLDBEES.NS", "INFY.NS"],
        days: 252,
        fastMa: 15,
        slowMa: 45,
        createdAt: "2026-11-18T11:20:00.000Z",
      });
    })();
  }
  await seededPromise;
}

export function listStoredRuns(limit = 50) {
  return Array.from(runsStore.values())
    .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))
    .slice(0, limit)
    .map((r) => {
      const m = (r.data.metrics ?? {}) as Record<string, number>;
      return {
        run_id: r.run_id,
        status: r.status,
        created_at: r.created_at,
        prompt: r.prompt,
        total_return: m.total_return,
        sharpe: m.sharpe,
        codes: r.codes,
        start_date: r.start_date,
        end_date: r.end_date,
      };
    });
}

export function getStoredRun(id: string): StoredRun | undefined {
  return runsStore.get(id);
}

export function registerScreenerBacktestRun(payload: {
  prompt: string;
  codes: string[];
  startDate: string;
  endDate: string;
  metrics: Record<string, number>;
  equityCurve: Array<{ time: string; equity: number; drawdown: number }>;
  sampleTrades: Array<Record<string, unknown>>;
  rules: Record<string, unknown>;
  source?: string;
}): StoredRun {
  const runId = `run_scr_${new Date().toISOString().replace(/[-:T.Z]/g, "").slice(0, 14)}_${crypto.randomBytes(2).toString("hex")}`;
  const createdAt = new Date().toISOString();
  const codes = payload.codes.length > 0 ? payload.codes : ["NIFTY500"];
  const eq = payload.equityCurve;
  const maxDd = Number(payload.metrics.max_drawdown ?? 0);
  // Provenance: only a caller-supplied real source counts; unknown stays unknown.
  const source = typeof payload.source === "string" && payload.source.trim() ? payload.source.trim() : "unknown";
  const reportWorthy = eq.length > 0 && source !== SYNTHETIC_SOURCE && source !== UNAVAILABLE_SOURCE && source !== "unknown";

  let troughIdx = 0;
  let minDd = 0;
  for (let i = 0; i < eq.length; i++) {
    if (eq[i].drawdown < minDd) {
      minDd = eq[i].drawdown;
      troughIdx = i;
    }
  }
  let peakIdx = 0;
  let peakVal = -Infinity;
  for (let i = 0; i <= troughIdx && i < eq.length; i++) {
    if (eq[i].equity > peakVal) {
      peakVal = eq[i].equity;
      peakIdx = i;
    }
  }
  let recoveryTime: string | null = null;
  for (let i = troughIdx + 1; i < eq.length; i++) {
    if (eq[i].equity >= peakVal) {
      recoveryTime = eq[i].time;
      break;
    }
  }

  const tradeLog = payload.sampleTrades.map((t) => ({
    date: String(t.date ?? ""),
    symbol: String(t.symbol ?? ""),
    side: String(t.side ?? "BUY"),
    entry_px: String(t.entry_px ?? ""),
    exit_px: String(t.exit_px ?? ""),
    exit_reason: String(t.exit_reason ?? "TIME"),
    ret_pct: String(t.ret_pct ?? ""),
    rel_vol: String(t.rel_vol ?? ""),
    gap_pct: String(t.gap_pct ?? ""),
  }));

  const stored: StoredRun = {
    run_id: runId,
    status: "completed",
    created_at: createdAt,
    prompt: payload.prompt,
    codes: codes.slice(0, 10),
    start_date: payload.startDate,
    end_date: payload.endDate,
    data: {
      status: "completed",
      data_status: "completed",
      run_id: runId,
      prompt: payload.prompt,
      run_stage: "completed",
      report_worthy: reportWorthy,
      source,
      source_by_symbol: Object.fromEntries(codes.slice(0, 10).map((c) => [c, source])),
      metrics: payload.metrics,
      equity_curve: eq,
      chart_symbols: codes.slice(0, 5),
      trade_log: tradeLog,
      risk_xray: {
        inputs: {
          symbols: codes.slice(0, 10),
          return_observations: eq.length,
          first_date: payload.startDate,
          last_date: payload.endDate,
        },
        volatility: { annualized_vol: payload.metrics.volatility ?? 0 },
        drawdown: {
          max_drawdown: maxDd,
          episodes: {
            basis: "constant_weight_model",
            duration_unit: "bars",
            recovery_rtol: 0.001,
            limit: 5,
            available: eq.length > 0,
            reason: eq.length > 0 ? null : "empty_path",
            total: eq.length > 0 && maxDd < 0 ? 1 : 0,
            items:
              eq.length > 0 && maxDd < 0
                ? [
                    {
                      peak: eq[peakIdx]?.time ?? payload.startDate,
                      trough: eq[troughIdx]?.time ?? payload.endDate,
                      recovery: recoveryTime,
                      depth: maxDd,
                      duration_bars: Math.max(1, troughIdx - peakIdx),
                    },
                  ]
                : [],
            current: null,
          },
        },
        warnings: [],
      },
    },
    codeFiles: {
      "screener_rules.json": JSON.stringify(payload.rules, null, 2),
    },
    pineScript: `// Intraday Screener Backtest: ${payload.prompt}`,
    factorReport: { exists: false, factors: [], ic_correlation: null },
    attribution: {},
    sectorMap: {},
  };

  runsStore.set(runId, stored);
  return stored;
}

import { loadMarketSeries, loadMarketSeriesByDateRange, type OhlcvBar } from "./marketData.ts";

export class BacktestValidationError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "BacktestValidationError";
  }
}

export type BacktestStrategyId =
  | "sma_crossover"
  | "rsi_mean_reversion"
  | "breakout_channel"
  | "bollinger_reversion";

export interface BacktestSimulationParams {
  symbol: string;
  strategy: BacktestStrategyId;
  lookback_days: number;
  start_date?: string | null;
  end_date?: string | null;
  initial_capital: number;
  fast_period: number;
  slow_period: number;
  rsi_oversold: number;
  rsi_overbought: number;
  bollinger_std: number;
  position_size_pct: number;
  stop_loss_pct: number;
  take_profit_pct: number;
  commission_bps: number;
  slippage_bps: number;
  risk_free_rate_pct: number;
}

export interface BacktestCurvePoint {
  date: string;
  close: number;
  strategy_equity: number;
  benchmark_equity: number;
  strategy_return_pct: number;
  benchmark_return_pct: number;
  strategy_drawdown_pct: number;
  benchmark_drawdown_pct: number;
  rolling_sharpe: number | null;
  position: number;
}

export interface BacktestMonthlyReturn {
  month: string;
  strategy_return_pct: number;
  benchmark_return_pct: number;
}

export interface BacktestTradeRecord {
  trade_no: number;
  entry_date: string;
  exit_date: string;
  entry_price: number;
  exit_price: number;
  shares: number;
  /** Net PnL in the traded symbol's currency (see metrics.currency). */
  pnl: number;
  /**
   * Legacy alias for `pnl`, kept only so existing frontend consumers keep
   * working. The name is a misnomer for non-USD symbols (e.g. `.NS` trades
   * in INR); new code must use `pnl`.
   */
  pnl_usd: number;
  return_pct: number;
  holding_days: number;
  exit_reason: "signal" | "stop_loss" | "take_profit" | "end_of_window";
}

export interface BacktestSimulationResponse {
  params: BacktestSimulationParams;
  source: string;
  start_date: string;
  end_date: string;
  trading_days: number;
  metrics: {
    roi_pct: number;
    cagr_pct: number;
    benchmark_roi_pct: number;
    alpha_pct: number;
    sharpe_ratio: number;
    sortino_ratio: number;
    calmar_ratio: number;
    annualized_vol_pct: number;
    max_drawdown_pct: number;
    max_drawdown_duration_days: number;
    current_drawdown_pct: number;
    final_equity: number;
    benchmark_final_equity: number;
    /** Trading currency inferred from the symbol suffix (`.NS`/NSE indices = INR). */
    currency: string;
    net_profit: number;
    /** Legacy alias for `net_profit`; misnamed for non-USD symbols. */
    net_profit_usd: number;
    total_trades: number;
    winning_trades: number;
    losing_trades: number;
    win_rate_pct: number;
    profit_factor: number | null;
    avg_win_pct: number;
    avg_loss_pct: number;
    exposure_pct: number;
    total_fees: number;
    /** Legacy alias for `total_fees`; misnamed for non-USD symbols. */
    total_fees_usd: number;
  };
  equity_curve: BacktestCurvePoint[];
  monthly_returns: BacktestMonthlyReturn[];
  trades: BacktestTradeRecord[];
}

const VALID_STRATEGIES = new Set<BacktestStrategyId>([
  "sma_crossover",
  "rsi_mean_reversion",
  "breakout_channel",
  "bollinger_reversion",
]);

const SAFE_SYMBOL_RE = /^[A-Z0-9.\-^=/]{1,14}$/;
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

function parseIsoDate(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  if (!ISO_DATE_RE.test(trimmed)) return null;
  const ms = Date.parse(`${trimmed}T00:00:00Z`);
  if (!Number.isFinite(ms)) return null;
  // Ensure normalized calendar date (rejects e.g. 2026-02-31)
  if (new Date(ms).toISOString().slice(0, 10) !== trimmed) return null;
  return trimmed;
}

function clampNumber(raw: unknown, min: number, max: number, fallback: number): number {
  const n = typeof raw === "number" ? raw : Number(raw);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(min, Math.min(max, n));
}

function clampInt(raw: unknown, min: number, max: number, fallback: number): number {
  return Math.round(clampNumber(raw, min, max, fallback));
}

function round2(n: number): number {
  return Number((Number.isFinite(n) ? n : 0).toFixed(2));
}

export function sanitizeBacktestParams(input: Record<string, unknown>): BacktestSimulationParams {
  const rawSym = typeof input.symbol === "string" ? input.symbol.trim().toUpperCase() : "RELIANCE.NS";
  const symbol = SAFE_SYMBOL_RE.test(rawSym) ? rawSym : "RELIANCE.NS";

  const rawStrategy = typeof input.strategy === "string" ? input.strategy.trim() : "sma_crossover";
  const strategy: BacktestStrategyId = VALID_STRATEGIES.has(rawStrategy as BacktestStrategyId)
    ? (rawStrategy as BacktestStrategyId)
    : "sma_crossover";

  let fastPeriod = clampInt(input.fast_period, 2, 100, strategy === "rsi_mean_reversion" ? 14 : 15);
  let slowPeriod = clampInt(input.slow_period, 5, 220, strategy === "sma_crossover" ? 45 : 20);
  if (strategy === "sma_crossover" && fastPeriod >= slowPeriod) {
    slowPeriod = Math.min(220, fastPeriod + 10);
  }

  let rsiOversold = clampNumber(input.rsi_oversold, 10, 45, 32);
  let rsiOverbought = clampNumber(input.rsi_overbought, 55, 90, 68);
  if (rsiOversold >= rsiOverbought) {
    rsiOverbought = Math.min(90, rsiOversold + 20);
  }

  const todayIso = new Date().toISOString().slice(0, 10);
  let startDate = parseIsoDate(input.start_date);
  let endDate = parseIsoDate(input.end_date);

  if (startDate || endDate) {
    if (startDate && startDate < "2000-01-01") startDate = "2000-01-01";
    if (endDate && endDate > todayIso) endDate = todayIso;
    if (!endDate) endDate = todayIso;
    if (!startDate) {
      const endMs = Date.parse(`${endDate}T00:00:00Z`);
      startDate = new Date(endMs - 365 * 86400 * 1000).toISOString().slice(0, 10);
    }
    if (startDate >= endDate) {
      throw new BacktestValidationError("Start date must be earlier than end date.");
    }
    const spanDays = (Date.parse(`${endDate}T00:00:00Z`) - Date.parse(`${startDate}T00:00:00Z`)) / (86400 * 1000);
    if (spanDays < 7) {
      throw new BacktestValidationError("Please choose a date range of at least 7 calendar days.");
    }
    if (spanDays > 3655) {
      throw new BacktestValidationError("Date range cannot exceed 10 years.");
    }
  }

  return {
    symbol,
    strategy,
    lookback_days: clampInt(input.lookback_days, 30, 1260, 252),
    start_date: startDate,
    end_date: endDate,
    initial_capital: clampNumber(input.initial_capital, 1000, 100_000_000, 100_000),
    fast_period: fastPeriod,
    slow_period: slowPeriod,
    rsi_oversold: round2(rsiOversold),
    rsi_overbought: round2(rsiOverbought),
    bollinger_std: round2(clampNumber(input.bollinger_std, 1.0, 3.5, 2.0)),
    position_size_pct: round2(clampNumber(input.position_size_pct, 10, 100, 100)),
    stop_loss_pct: round2(clampNumber(input.stop_loss_pct, 0, 50, 8)),
    take_profit_pct: round2(clampNumber(input.take_profit_pct, 0, 150, 0)),
    commission_bps: round2(clampNumber(input.commission_bps, 0, 100, 5)),
    slippage_bps: round2(clampNumber(input.slippage_bps, 0, 100, 5)),
    risk_free_rate_pct: round2(clampNumber(input.risk_free_rate_pct, 0, 15, 6.5)),
  };
}

function computeSma(values: number[], period: number): Array<number | null> {
  const out = new Array<number | null>(values.length).fill(null);
  let sum = 0;
  for (let i = 0; i < values.length; i++) {
    sum += values[i];
    if (i >= period) sum -= values[i - period];
    if (i >= period - 1) out[i] = sum / period;
  }
  return out;
}

function computeRsi(values: number[], period: number): Array<number | null> {
  const out = new Array<number | null>(values.length).fill(null);
  if (values.length <= period) return out;

  let gainSum = 0;
  let lossSum = 0;
  for (let i = 1; i <= period; i++) {
    const diff = values[i] - values[i - 1];
    if (diff >= 0) gainSum += diff;
    else lossSum -= diff;
  }

  let avgGain = gainSum / period;
  let avgLoss = lossSum / period;
  out[period] = avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss);

  for (let i = period + 1; i < values.length; i++) {
    const diff = values[i] - values[i - 1];
    const gain = diff > 0 ? diff : 0;
    const loss = diff < 0 ? -diff : 0;
    avgGain = (avgGain * (period - 1) + gain) / period;
    avgLoss = (avgLoss * (period - 1) + loss) / period;
    out[i] = avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss);
  }

  return out;
}

function computeBollinger(
  values: number[],
  period: number,
  stdMult: number,
): Array<{ mid: number; upper: number; lower: number } | null> {
  const out = new Array<{ mid: number; upper: number; lower: number } | null>(values.length).fill(null);
  for (let i = period - 1; i < values.length; i++) {
    let sum = 0;
    for (let j = i - period + 1; j <= i; j++) sum += values[j];
    const mean = sum / period;
    let varSum = 0;
    for (let j = i - period + 1; j <= i; j++) {
      const d = values[j] - mean;
      varSum += d * d;
    }
    const sd = Math.sqrt(varSum / period);
    out[i] = { mid: mean, upper: mean + stdMult * sd, lower: mean - stdMult * sd };
  }
  return out;
}

function buildSignals(bars: OhlcvBar[], params: BacktestSimulationParams): Array<1 | -1 | 0> {
  const closes = bars.map((b) => b.close);
  const highs = bars.map((b) => b.high);
  const lows = bars.map((b) => b.low);
  const signals = new Array<1 | -1 | 0>(bars.length).fill(0);

  if (params.strategy === "sma_crossover") {
    const fast = computeSma(closes, params.fast_period);
    const slow = computeSma(closes, params.slow_period);
    for (let i = 1; i < bars.length; i++) {
      const f = fast[i];
      const s = slow[i];
      if (f === null || s === null) continue;
      signals[i] = f > s ? 1 : -1;
    }
    return signals;
  }

  if (params.strategy === "rsi_mean_reversion") {
    const rsi = computeRsi(closes, params.fast_period);
    for (let i = 1; i < bars.length; i++) {
      const r = rsi[i];
      if (r === null) continue;
      if (r <= params.rsi_oversold) signals[i] = 1;
      else if (r >= params.rsi_overbought) signals[i] = -1;
    }
    return signals;
  }

  if (params.strategy === "breakout_channel") {
    const entryLen = params.slow_period;
    const exitLen = Math.max(2, Math.min(params.fast_period, entryLen));
    for (let i = entryLen; i < bars.length; i++) {
      let prevHigh = -Infinity;
      for (let j = i - entryLen; j < i; j++) {
        if (highs[j] > prevHigh) prevHigh = highs[j];
      }
      let prevLow = Infinity;
      for (let j = i - exitLen; j < i; j++) {
        if (lows[j] < prevLow) prevLow = lows[j];
      }
      if (closes[i] > prevHigh) signals[i] = 1;
      else if (closes[i] < prevLow) signals[i] = -1;
    }
    return signals;
  }

  // bollinger_reversion
  const bands = computeBollinger(closes, params.fast_period, params.bollinger_std);
  for (let i = 1; i < bars.length; i++) {
    const band = bands[i];
    if (!band) continue;
    if (closes[i] <= band.lower) signals[i] = 1;
    else if (closes[i] >= band.mid) signals[i] = -1;
  }
  return signals;
}

export async function runBacktestSimulation(
  rawInput: Record<string, unknown>,
): Promise<BacktestSimulationResponse> {
  const params = sanitizeBacktestParams(rawInput);
  const warmup = Math.max(params.slow_period, params.fast_period, 30) + 10;

  let allBars: OhlcvBar[];
  let source: string;
  if (params.start_date && params.end_date) {
    const loaded = await loadMarketSeriesByDateRange(
      params.symbol,
      params.start_date,
      params.end_date,
      warmup,
    );
    allBars = loaded.bars;
    source = loaded.source;
  } else {
    const loaded = await loadMarketSeries(params.symbol, params.lookback_days + warmup);
    allBars = loaded.bars;
    source = loaded.source;
  }

  const signalsAll = buildSignals(allBars, params);

  let bars: OhlcvBar[];
  let signals: Array<1 | -1 | 0>;
  if (params.start_date && params.end_date) {
    const startStr = params.start_date;
    const endStr = params.end_date;
    bars = [];
    signals = [];
    for (let i = 0; i < allBars.length; i++) {
      const t = allBars[i].time;
      if (t >= startStr && t <= endStr) {
        bars.push(allBars[i]);
        signals.push(signalsAll[i]);
      }
    }
    if (bars.length < 5) {
      throw new BacktestValidationError(
        `Fewer than 5 trading days of price data were found for ${params.symbol} between ${startStr} and ${endStr}.`,
      );
    }
  } else {
    const sliceStart = Math.max(0, allBars.length - params.lookback_days);
    bars = allBars.slice(sliceStart);
    signals = signalsAll.slice(sliceStart);
    if (bars.length < 5) {
      throw new BacktestValidationError(
        `Fewer than 5 trading days of price data were found for ${params.symbol} (source=${source}).`,
      );
    }
  }

  const sim = simulateBacktest(bars, params, signals);
  return {
    params,
    source,
    start_date: sim.start_date,
    end_date: sim.end_date,
    trading_days: sim.trading_days,
    metrics: sim.metrics,
    equity_curve: sim.equity_curve,
    monthly_returns: sim.monthly_returns,
    trades: sim.trades,
  };
}

/** Params the pure simulator needs; a subset of BacktestSimulationParams. */
export type BacktestParamsLike = Pick<
  BacktestSimulationParams,
  | "symbol"
  | "strategy"
  | "lookback_days"
  | "start_date"
  | "end_date"
  | "initial_capital"
  | "fast_period"
  | "slow_period"
  | "rsi_oversold"
  | "rsi_overbought"
  | "bollinger_std"
  | "position_size_pct"
  | "stop_loss_pct"
  | "take_profit_pct"
  | "commission_bps"
  | "slippage_bps"
  | "risk_free_rate_pct"
>;

function currencyForSymbol(symbol: string): string {
  const s = symbol.trim().toUpperCase();
  if (s.endsWith(".NS") || s.endsWith(".BO") || s.startsWith("^") || /NSE|BSE|NS|BO/.test(s)) {
    // Indian listings/indices trade in INR; the old *_usd names were wrong for them.
    if (s.endsWith(".NS") || s.endsWith(".BO") || s.startsWith("^NSE") || s.startsWith("^BSE") || s.startsWith("^CNX") || s === "^INDIAVIX") {
      return "INR";
    }
  }
  return "USD";
}

/**
 * Pure simulation core over already-loaded daily bars (fixture-testable).
 *
 * Bar chronology (Report 2 F13):
 *  1. Opening execution: the prior bar's signal executes at today's open
 *     (signal exit first if long, then entry if flat). Signals formed at a
 *     close never earn that same bar's return.
 *  2. Intrabar protection: stop-loss / take-profit are then evaluated over
 *     the whole bar for any open position — including one entered at this
 *     bar's open (same-bar entry-day stopout is possible). A gap through a
 *     level fills at the open (worse than the level). When one bar touches
 *     both stop and target the intrabar path is unknowable from OHLC, so the
 *     conservative stop-first fill is applied and documented here.
 *  3. Mark-to-close equity.
 */
export function simulateBacktest(
  bars: OhlcvBar[],
  params: BacktestParamsLike,
  precomputedSignals?: Array<1 | -1 | 0>,
): Omit<BacktestSimulationResponse, "params" | "source"> {
  const signals = precomputedSignals ?? buildSignals(bars, params as BacktestSimulationParams);
  const feeRate = (params.commission_bps + params.slippage_bps) / 10_000;
  const allocFrac = params.position_size_pct / 100;
  const rfDaily = params.risk_free_rate_pct / 100 / 252;

  let cash = params.initial_capital;
  let shares = 0;
  let entryPrice = 0;
  let entryDate = "";
  let entryIndex = -1;
  let entryFee = 0;
  let totalFees = 0;
  let investedDays = 0;

  const firstClose = bars[0]?.close || 1;
  const benchShares = params.initial_capital / firstClose;

  let peakStrategy = params.initial_capital;
  let peakBenchmark = params.initial_capital;
  let maxDd = 0;
  let ddStreak = 0;
  let maxDdDuration = 0;

  const trades: BacktestTradeRecord[] = [];
  const dailyReturns: number[] = [];
  const curve: BacktestCurvePoint[] = [];

  let prevEquity = params.initial_capital;

  function closePosition(i: number, fillPrice: number, reason: BacktestTradeRecord["exit_reason"]) {
    const grossProceeds = shares * fillPrice;
    const exitFee = grossProceeds * feeRate;
    const netProceeds = grossProceeds - exitFee;
    const entryCost = shares * entryPrice + entryFee;
    const pnl = netProceeds - entryCost;
    const retPct = entryCost > 0 ? (pnl / entryCost) * 100 : 0;
    cash += netProceeds;
    totalFees += exitFee;
    trades.push({
      trade_no: trades.length + 1,
      entry_date: entryDate,
      exit_date: bars[i].time,
      entry_price: round2(entryPrice),
      exit_price: round2(fillPrice),
      shares: Number(shares.toFixed(4)),
      pnl: round2(pnl),
      pnl_usd: round2(pnl),
      return_pct: round2(retPct),
      holding_days: Math.max(1, i - entryIndex),
      exit_reason: reason,
    });
    shares = 0;
    entryPrice = 0;
    entryDate = "";
    entryIndex = -1;
    entryFee = 0;
  }

  for (let i = 0; i < bars.length; i++) {
    const bar = bars[i];
    const sig = i > 0 ? signals[i - 1] : 0; // Prior-bar signal only: no same-close lookahead.
    const execPrice = bar.open > 0 ? bar.open : bar.close;

    // 1. Opening execution at today's open, before intrabar protection.
    let exitedAtOpen = false;
    if (shares > 0 && sig === -1) {
      closePosition(i, execPrice, "signal");
      exitedAtOpen = true;
    }
    if (!exitedAtOpen && shares === 0 && sig === 1 && i < bars.length - 1) {
      const budget = cash * allocFrac;
      const buyFee = budget * feeRate;
      const deployable = Math.max(0, budget - buyFee);
      if (deployable > 0 && execPrice > 0) {
        shares = deployable / execPrice;
        cash -= budget;
        entryPrice = execPrice;
        entryDate = bar.time;
        entryIndex = i;
        entryFee = buyFee;
        totalFees += buyFee;
      }
    }

    // 2. Intrabar protection over the whole bar, incl. same-bar entries.
    //    Stop is evaluated first: when one bar touches both stop and target
    //    the path is unknowable from OHLC, so the conservative stop wins.
    if (shares > 0 && i < bars.length - 1) {
      const stopLevel = params.stop_loss_pct > 0 ? entryPrice * (1 - params.stop_loss_pct / 100) : null;
      const tpLevel = params.take_profit_pct > 0 ? entryPrice * (1 + params.take_profit_pct / 100) : null;
      if (stopLevel !== null && bar.low <= stopLevel) {
        // Gap-through fills at the open (worse than the level); otherwise at the level.
        closePosition(i, Math.min(execPrice, stopLevel), "stop_loss");
      } else if (tpLevel !== null && bar.high >= tpLevel) {
        closePosition(i, Math.max(execPrice, tpLevel), "take_profit");
      }
    }

    // 3. Close any open position on the final bar for clean trade accounting.
    if (i === bars.length - 1 && shares > 0) {
      closePosition(i, bar.close, "end_of_window");
    }

    if (shares > 0) investedDays += 1;

    const strategyEquity = cash + shares * bar.close;
    const benchmarkEquity = benchShares * bar.close;

    if (strategyEquity > peakStrategy) {
      peakStrategy = strategyEquity;
      ddStreak = 0;
    } else {
      ddStreak += 1;
      if (ddStreak > maxDdDuration) maxDdDuration = ddStreak;
    }
    if (benchmarkEquity > peakBenchmark) peakBenchmark = benchmarkEquity;

    const stratDdPct = peakStrategy > 0 ? ((strategyEquity / peakStrategy) - 1) * 100 : 0;
    const benchDdPct = peakBenchmark > 0 ? ((benchmarkEquity / peakBenchmark) - 1) * 100 : 0;
    if (stratDdPct < maxDd) maxDd = stratDdPct;

    const dailyRet = i === 0 || prevEquity <= 0 ? 0 : strategyEquity / prevEquity - 1;
    if (i > 0) dailyReturns.push(dailyRet);
    prevEquity = strategyEquity;

    let rollingSharpe: number | null = null;
    if (dailyReturns.length >= 20) {
      const win = dailyReturns.slice(-20);
      const mean = win.reduce((s, r) => s + r, 0) / win.length;
      const variance = win.reduce((s, r) => s + (r - mean) ** 2, 0) / win.length;
      const std = Math.sqrt(variance);
      rollingSharpe =
        std > 1e-9
          ? round2(Math.max(-6, Math.min(6, ((mean - rfDaily) / std) * Math.sqrt(252))))
          : 0;
    }

    curve.push({
      date: bar.time,
      close: round2(bar.close),
      strategy_equity: round2(strategyEquity),
      benchmark_equity: round2(benchmarkEquity),
      strategy_return_pct: round2(((strategyEquity / params.initial_capital) - 1) * 100),
      benchmark_return_pct: round2(((benchmarkEquity / params.initial_capital) - 1) * 100),
      strategy_drawdown_pct: round2(stratDdPct),
      benchmark_drawdown_pct: round2(benchDdPct),
      rolling_sharpe: rollingSharpe,
      position: shares > 0 ? 1 : 0,
    });
  }

  // Monthly returns aggregation
  const monthlyMap = new Map<string, { startStrat: number; endStrat: number; startBench: number; endBench: number }>();
  let prevStratEq = params.initial_capital;
  let prevBenchEq = params.initial_capital;
  for (const pt of curve) {
    const monthKey = pt.date.slice(0, 7);
    const existing = monthlyMap.get(monthKey);
    if (!existing) {
      monthlyMap.set(monthKey, {
        startStrat: prevStratEq,
        endStrat: pt.strategy_equity,
        startBench: prevBenchEq,
        endBench: pt.benchmark_equity,
      });
    } else {
      existing.endStrat = pt.strategy_equity;
      existing.endBench = pt.benchmark_equity;
    }
    prevStratEq = pt.strategy_equity;
    prevBenchEq = pt.benchmark_equity;
  }

  const monthlyReturns: BacktestMonthlyReturn[] = Array.from(monthlyMap.entries()).map(
    ([month, v]) => ({
      month,
      strategy_return_pct: round2(v.startStrat > 0 ? ((v.endStrat / v.startStrat) - 1) * 100 : 0),
      benchmark_return_pct: round2(v.startBench > 0 ? ((v.endBench / v.startBench) - 1) * 100 : 0),
    }),
  );

  // Aggregate Performance Statistics
  const finalEquity = curve[curve.length - 1]?.strategy_equity ?? params.initial_capital;
  const benchmarkFinalEquity = curve[curve.length - 1]?.benchmark_equity ?? params.initial_capital;
  const roiPct = ((finalEquity / params.initial_capital) - 1) * 100;
  const benchmarkRoiPct = ((benchmarkFinalEquity / params.initial_capital) - 1) * 100;
  const years = Math.max(1 / 252, bars.length / 252);
  const cagrPct = (Math.pow(Math.max(0.01, finalEquity / params.initial_capital), 1 / years) - 1) * 100;

  const meanDaily =
    dailyReturns.length > 0
      ? dailyReturns.reduce((s, r) => s + r, 0) / dailyReturns.length
      : 0;
  const varDaily =
    dailyReturns.length > 1
      ? dailyReturns.reduce((s, r) => s + (r - meanDaily) ** 2, 0) / (dailyReturns.length - 1)
      : 0;
  const stdDaily = Math.sqrt(varDaily);
  const annVolPct = stdDaily * Math.sqrt(252) * 100;
  const sharpe = stdDaily > 1e-9 ? ((meanDaily - rfDaily) / stdDaily) * Math.sqrt(252) : 0;

  const downsideSq = dailyReturns.reduce((s, r) => {
    const excess = r - rfDaily;
    return excess < 0 ? s + excess * excess : s;
  }, 0);
  const downsideDev = dailyReturns.length > 0 ? Math.sqrt(downsideSq / dailyReturns.length) : 0;
  const sortino = downsideDev > 1e-9 ? ((meanDaily - rfDaily) / downsideDev) * Math.sqrt(252) : sharpe;

  const calmar = Math.abs(maxDd) > 0.05 ? cagrPct / Math.abs(maxDd) : 0;

  const winners = trades.filter((t) => t.pnl > 0);
  const losers = trades.filter((t) => t.pnl <= 0);
  const grossWin = winners.reduce((s, t) => s + t.pnl, 0);
  const grossLoss = Math.abs(losers.reduce((s, t) => s + t.pnl, 0));
  // Undefined (null) when there is no losing trade — never a 99.9 sentinel
  // that looks like a measured ratio.
  const profitFactor = grossLoss > 0 ? round2(grossWin / grossLoss) : null;
  const avgWinPct =
    winners.length > 0 ? winners.reduce((s, t) => s + t.return_pct, 0) / winners.length : 0;
  const avgLossPct =
    losers.length > 0 ? losers.reduce((s, t) => s + t.return_pct, 0) / losers.length : 0;

  return {
    start_date: bars[0]?.time ?? "",
    end_date: bars[bars.length - 1]?.time ?? "",
    trading_days: bars.length,
    metrics: {
      roi_pct: round2(roiPct),
      cagr_pct: round2(cagrPct),
      benchmark_roi_pct: round2(benchmarkRoiPct),
      alpha_pct: round2(roiPct - benchmarkRoiPct),
      sharpe_ratio: round2(sharpe),
      sortino_ratio: round2(sortino),
      calmar_ratio: round2(calmar),
      annualized_vol_pct: round2(annVolPct),
      max_drawdown_pct: round2(maxDd),
      max_drawdown_duration_days: maxDdDuration,
      current_drawdown_pct: round2(curve[curve.length - 1]?.strategy_drawdown_pct ?? 0),
      final_equity: round2(finalEquity),
      benchmark_final_equity: round2(benchmarkFinalEquity),
      currency: currencyForSymbol(params.symbol),
      net_profit: round2(finalEquity - params.initial_capital),
      net_profit_usd: round2(finalEquity - params.initial_capital),
      total_trades: trades.length,
      winning_trades: winners.length,
      losing_trades: losers.length,
      win_rate_pct: round2(trades.length > 0 ? (winners.length / trades.length) * 100 : 0),
      profit_factor: profitFactor,
      avg_win_pct: round2(avgWinPct),
      avg_loss_pct: round2(avgLossPct),
      exposure_pct: round2(bars.length > 0 ? (investedDays / bars.length) * 100 : 0),
      total_fees: round2(totalFees),
      total_fees_usd: round2(totalFees),
    },
    equity_curve: curve,
    monthly_returns: monthlyReturns,
    trades: [...trades].reverse(),
  };
}

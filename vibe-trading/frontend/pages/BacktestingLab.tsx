import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  AlertCircle,
  Calendar,
  Play,
  RotateCcw,
  SlidersHorizontal,
  TrendingDown,
  TrendingUp,
} from "lucide-react";
import {
  api,
  type BacktestSimulationParams,
  type BacktestSimulationResponse,
  type BacktestStrategyId,
} from "@/lib/api";
import { cn } from "@/lib/utils";
import {
  DrawdownRechart,
  EquityCurveRechart,
  MonthlyReturnsRechart,
  RollingSharpeRechart,
  type EquityDisplayMode,
} from "@/components/backtest/BacktestCharts";

const DEFAULT_PARAMS: BacktestSimulationParams = {
  symbol: "RELIANCE.NS",
  strategy: "sma_crossover",
  lookback_days: 252,
  initial_capital: 100_000,
  fast_period: 12,
  slow_period: 36,
  rsi_oversold: 32,
  rsi_overbought: 68,
  bollinger_std: 2.0,
  position_size_pct: 100,
  stop_loss_pct: 8,
  take_profit_pct: 0,
  commission_bps: 5,
  slippage_bps: 5,
  risk_free_rate_pct: 6.5,
};

const QUICK_SYMBOLS = ["^NSEI", "^NSEBANK", "RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "ICICIBANK.NS", "INFY.NS"];

const LOOKBACK_OPTIONS = [
  { label: "6M", days: 126 },
  { label: "1Y", days: 252 },
  { label: "2Y", days: 504 },
];

const MIN_BACKTEST_DATE = "2000-01-01";

function getTodayIsoDate(): string {
  return new Date().toISOString().slice(0, 10);
}

function getYtdStartIsoDate(): string {
  return `${new Date().getFullYear()}-01-01`;
}

const STRATEGY_META: Record<
  BacktestStrategyId,
  { label: string; shortLabel: string; description: string }
> = {
  sma_crossover: {
    label: "SMA Crossover",
    shortLabel: "Trend SMA",
    description: "Long when fast moving average crosses above slow moving average.",
  },
  rsi_mean_reversion: {
    label: "RSI Mean Reversion",
    shortLabel: "RSI Reversion",
    description: "Buy oversold RSI dips and exit when RSI reaches overbought threshold.",
  },
  breakout_channel: {
    label: "Donchian Breakout",
    shortLabel: "Breakout",
    description: "Enter on N-day high breakout and exit on M-day low breakdown.",
  },
  bollinger_reversion: {
    label: "Bollinger Reversion",
    shortLabel: "Bollinger",
    description: "Enter on lower Bollinger Band touch and exit at middle mean band.",
  },
};

const PRESETS: Array<{ id: BacktestStrategyId; patch: Partial<BacktestSimulationParams> }> = [
  {
    id: "sma_crossover",
    patch: { strategy: "sma_crossover", fast_period: 12, slow_period: 36, stop_loss_pct: 8, take_profit_pct: 0 },
  },
  {
    id: "rsi_mean_reversion",
    patch: { strategy: "rsi_mean_reversion", fast_period: 14, rsi_oversold: 32, rsi_overbought: 68, stop_loss_pct: 7, take_profit_pct: 16 },
  },
  {
    id: "breakout_channel",
    patch: { strategy: "breakout_channel", slow_period: 20, fast_period: 10, stop_loss_pct: 8, take_profit_pct: 0 },
  },
  {
    id: "bollinger_reversion",
    patch: { strategy: "bollinger_reversion", fast_period: 20, bollinger_std: 2.0, stop_loss_pct: 6, take_profit_pct: 12 },
  },
];

function formatInr(value: number): string {
  if (!Number.isFinite(value)) return "—";
  return value.toLocaleString("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 0,
  });
}

function formatPrice(value: number): string {
  if (!Number.isFinite(value)) return "—";
  return `₹${value.toLocaleString("en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

function formatSignedPct(value: number, decimals = 2): string {
  if (!Number.isFinite(value)) return "—";
  const sign = value > 0 ? "+" : "";
  return `${sign}${value.toFixed(decimals)}%`;
}

function formatExitReason(reason: string): string {
  switch (reason) {
    case "stop_loss":
      return "Stop-Loss";
    case "take_profit":
      return "Take-Profit";
    case "end_of_window":
      return "Window Close";
    default:
      return "Signal";
  }
}

export function BacktestingLab() {
  const [params, setParams] = useState<BacktestSimulationParams>(DEFAULT_PARAMS);
  const [customSymbol, setCustomSymbol] = useState(DEFAULT_PARAMS.symbol);
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [rangeMode, setRangeMode] = useState<"preset" | "custom">("preset");
  const [dateError, setDateError] = useState<string | null>(null);
  const [equityMode, setEquityMode] = useState<EquityDisplayMode>("return_pct");
  const [secondaryTab, setSecondaryTab] = useState<"monthly" | "sharpe">("monthly");

  const [result, setResult] = useState<BacktestSimulationResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const todayIso = getTodayIsoDate();

  const validateDateRange = useCallback((start: string, end: string): string | null => {
    if (!start && !end) return null;
    if (!start || !end) return "Select both a start date and an end date.";
    if (start < MIN_BACKTEST_DATE) return `Start date must be on or after ${MIN_BACKTEST_DATE}.`;
    if (end > todayIso) return "End date cannot be in the future.";
    if (start >= end) return "Start date must be earlier than end date.";
    const diffDays = (Date.parse(`${end}T00:00:00Z`) - Date.parse(`${start}T00:00:00Z`)) / 86_400_000;
    if (diffDays < 7) return "Date range must span at least 7 calendar days.";
    if (diffDays > 3650) return "Date range cannot exceed 10 years.";
    return null;
  }, [todayIso]);

  const executeSimulation = useCallback(async (nextParams: BacktestSimulationParams) => {
    setLoading(true);
    setError(null);
    try {
      const response = await api.runBacktestSimulation(nextParams);
      setResult(response);
      setParams(response.params);
      setCustomSymbol(response.params.symbol);
      setStartDate(response.params.start_date ?? response.start_date);
      setEndDate(response.params.end_date ?? response.end_date);
      setRangeMode(response.params.start_date && response.params.end_date ? "custom" : "preset");
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to run backtest simulation");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void executeSimulation(DEFAULT_PARAMS);
  }, [executeSimulation]);

  const withActiveWindow = (base: BacktestSimulationParams): BacktestSimulationParams => {
    if (rangeMode === "custom" && startDate && endDate) {
      return { ...base, start_date: startDate, end_date: endDate };
    }
    return { ...base, start_date: null, end_date: null };
  };

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (rangeMode === "custom") {
      const validationMsg = validateDateRange(startDate, endDate);
      setDateError(validationMsg);
      if (validationMsg) return;
    } else {
      setDateError(null);
    }
    const cleanedSymbol = customSymbol.trim().toUpperCase() || params.symbol;
    const next = withActiveWindow({ ...params, symbol: cleanedSymbol });
    void executeSimulation(next);
  };

  const handleApplyPreset = (presetPatch: Partial<BacktestSimulationParams>) => {
    const next = withActiveWindow({ ...params, ...presetPatch });
    setParams(next);
    void executeSimulation(next);
  };

  const handleReset = () => {
    setRangeMode("preset");
    setDateError(null);
    setParams(DEFAULT_PARAMS);
    setCustomSymbol(DEFAULT_PARAMS.symbol);
    void executeSimulation({ ...DEFAULT_PARAMS, start_date: null, end_date: null });
  };

  const handleQuickSymbol = (sym: string) => {
    setCustomSymbol(sym);
    const next = withActiveWindow({ ...params, symbol: sym });
    setParams(next);
    void executeSimulation(next);
  };

  const handleLookback = (days: number) => {
    setRangeMode("preset");
    setDateError(null);
    const next: BacktestSimulationParams = {
      ...params,
      lookback_days: days,
      start_date: null,
      end_date: null,
    };
    setParams(next);
    void executeSimulation(next);
  };

  const handleYtdPreset = () => {
    const ytdStart = getYtdStartIsoDate();
    const ytdEnd = getTodayIsoDate();
    const validationMsg = validateDateRange(ytdStart, ytdEnd);
    setDateError(validationMsg);
    if (validationMsg) return;
    setRangeMode("custom");
    setStartDate(ytdStart);
    setEndDate(ytdEnd);
    const next: BacktestSimulationParams = {
      ...params,
      start_date: ytdStart,
      end_date: ytdEnd,
    };
    setParams(next);
    void executeSimulation(next);
  };

  const handleStartDateChange = (value: string) => {
    setStartDate(value);
    setRangeMode("custom");
    setDateError(validateDateRange(value, endDate));
  };

  const handleEndDateChange = (value: string) => {
    setEndDate(value);
    setRangeMode("custom");
    setDateError(validateDateRange(startDate, value));
  };

  const metrics = result?.metrics;
  const activeStrategyInfo = STRATEGY_META[params.strategy];

  return (
    <div className="mx-auto max-w-[1520px] space-y-5 px-4 py-5 sm:px-6 lg:px-8">
      {/* Header Bar */}
      <header className="flex flex-col gap-3 border-b border-border/70 pb-4 sm:flex-row sm:items-end sm:justify-between">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <SlidersHorizontal className="h-5 w-5 text-primary shrink-0" aria-hidden="true" />
            <h1 className="text-xl font-semibold tracking-tight text-foreground sm:text-2xl">
              Backtesting Lab
            </h1>
          </div>
          <p className="mt-1 text-xs text-muted-foreground font-mono tabular-nums">
            {result ? (
              <>
                <span className="font-semibold text-foreground">{result.params.symbol}</span>
                <span className="mx-2 text-border">·</span>
                <span className="font-sans">{STRATEGY_META[result.params.strategy].label}</span>
                <span className="mx-2 text-border">·</span>
                <span>
                  {result.start_date} to {result.end_date} ({result.trading_days}d)
                </span>
                <span className="mx-2 text-border">·</span>
                <span>Data: {result.source === "yahoo" ? "Yahoo Finance" : "Simulated"}</span>
              </>
            ) : (
              <span>Configure strategy parameters and visualize ROI, Sharpe ratio, and drawdown</span>
            )}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div
            role="group"
            aria-label="Strategy presets"
            className="inline-flex items-center rounded-md border border-border/70 bg-card p-0.5"
          >
            {PRESETS.map((preset) => (
              <button
                key={preset.id}
                type="button"
                onClick={() => handleApplyPreset(preset.patch)}
                aria-pressed={params.strategy === preset.id}
                className={cn(
                  "rounded px-2.5 py-1 text-xs font-medium transition-colors whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
                  params.strategy === preset.id
                    ? "bg-primary text-primary-foreground"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                {STRATEGY_META[preset.id].shortLabel}
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={handleReset}
            className="inline-flex items-center gap-1.5 rounded-md border border-border/70 bg-card px-2.5 py-1.5 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground whitespace-nowrap shrink-0"
          >
            <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Reset</span>
          </button>
        </div>
      </header>

      {/* Error Alert */}
      {error && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-danger/40 bg-danger/5 px-4 py-3 text-sm text-foreground"
        >
          <div className="flex items-center gap-2">
            <AlertCircle className="h-4 w-4 text-danger shrink-0" aria-hidden="true" />
            <span>{error}</span>
          </div>
          <button
            type="button"
            onClick={() => void executeSimulation(params)}
            className="rounded-md border border-border bg-card px-3 py-1 text-xs font-medium hover:bg-muted"
          >
            Retry
          </button>
        </div>
      )}

      {/* Main Two-Column Workbench */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12 items-start">
        {/* Left: Strategy Parameters Form */}
        <form
          onSubmit={handleSubmit}
          aria-label="Strategy parameters"
          className="rounded-lg border border-border/70 bg-card p-4 lg:col-span-4 xl:col-span-3 lg:sticky lg:top-5 space-y-4"
        >
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-foreground">Strategy Parameters</h2>
            <span className="text-[11px] font-mono text-muted-foreground">Daily OHLCV</span>
          </div>

          {/* Section 1: Symbol & Lookback */}
          <div className="space-y-2.5 border-t border-border/60 pt-3">
            <div>
              <label htmlFor="bt-symbol" className="block text-[11px] font-medium text-muted-foreground">
                Instrument Ticker
              </label>
              <input
                id="bt-symbol"
                type="text"
                value={customSymbol}
                onChange={(e) => setCustomSymbol(e.target.value.toUpperCase())}
                placeholder="RELIANCE.NS, TCS.NS, ^NSEI..."
                maxLength={14}
                className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs text-foreground focus:border-primary focus:outline-none focus:ring-2 focus:ring-primary/25"
              />
              <div className="mt-1.5 flex flex-wrap gap-1">
                {QUICK_SYMBOLS.map((sym) => (
                  <button
                    key={sym}
                    type="button"
                    onClick={() => handleQuickSymbol(sym)}
                    className={cn(
                      "rounded px-2 py-0.5 font-mono text-[11px] transition-colors",
                      params.symbol === sym
                        ? "bg-primary/15 text-primary font-semibold"
                        : "bg-muted/60 text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {sym}
                  </button>
                ))}
              </div>
            </div>

            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <span className="flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground">
                  <Calendar className="h-3 w-3 text-muted-foreground/80" aria-hidden="true" />
                  <span>Historical Window</span>
                </span>
                {rangeMode === "custom" && (
                  <span className="font-mono text-[10px] font-medium text-primary">Custom</span>
                )}
              </div>
              <div className="grid grid-cols-4 gap-1">
                {LOOKBACK_OPTIONS.map((opt) => {
                  const isActive = rangeMode === "preset" && params.lookback_days === opt.days;
                  return (
                    <button
                      key={opt.days}
                      type="button"
                      onClick={() => handleLookback(opt.days)}
                      aria-pressed={isActive}
                      className={cn(
                        "rounded-md border px-2 py-1 font-mono text-xs transition-colors",
                        isActive
                          ? "border-primary/50 bg-primary/10 text-primary font-semibold"
                          : "border-border/70 bg-background text-muted-foreground hover:text-foreground",
                      )}
                    >
                      {opt.label}
                    </button>
                  );
                })}
                <button
                  type="button"
                  onClick={handleYtdPreset}
                  aria-pressed={
                    rangeMode === "custom" &&
                    startDate === getYtdStartIsoDate() &&
                    endDate === todayIso
                  }
                  className={cn(
                    "rounded-md border px-2 py-1 font-mono text-xs transition-colors",
                    rangeMode === "custom" &&
                      startDate === getYtdStartIsoDate() &&
                      endDate === todayIso
                      ? "border-primary/50 bg-primary/10 text-primary font-semibold"
                      : "border-border/70 bg-background text-muted-foreground hover:text-foreground",
                  )}
                >
                  YTD
                </button>
              </div>

              <div className="grid grid-cols-2 gap-2 pt-0.5">
                <div>
                  <label htmlFor="bt-start-date" className="block text-[11px] text-muted-foreground">
                    Start Date
                  </label>
                  <input
                    id="bt-start-date"
                    type="date"
                    min={MIN_BACKTEST_DATE}
                    max={endDate || todayIso}
                    value={startDate}
                    onChange={(e) => handleStartDateChange(e.target.value)}
                    className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1.5 font-mono text-[11px] tabular-nums text-foreground focus:border-primary focus:outline-none focus:ring-2 focus:ring-primary/25"
                  />
                </div>
                <div>
                  <label htmlFor="bt-end-date" className="block text-[11px] text-muted-foreground">
                    End Date
                  </label>
                  <input
                    id="bt-end-date"
                    type="date"
                    min={startDate || MIN_BACKTEST_DATE}
                    max={todayIso}
                    value={endDate}
                    onChange={(e) => handleEndDateChange(e.target.value)}
                    className="mt-1 w-full rounded-md border border-border bg-background px-2 py-1.5 font-mono text-[11px] tabular-nums text-foreground focus:border-primary focus:outline-none focus:ring-2 focus:ring-primary/25"
                  />
                </div>
              </div>

              {dateError && (
                <p role="alert" className="text-[11px] leading-snug text-danger">
                  {dateError}
                </p>
              )}
            </div>
          </div>

          {/* Section 2: Strategy Logic */}
          <div className="space-y-3 border-t border-border/60 pt-3">
            <div>
              <label htmlFor="bt-strategy" className="block text-[11px] font-medium text-muted-foreground">
                Signal Model
              </label>
              <select
                id="bt-strategy"
                value={params.strategy}
                onChange={(e) => {
                  const strat = e.target.value as BacktestStrategyId;
                  const preset = PRESETS.find((p) => p.id === strat);
                  setParams((prev) => ({ ...prev, ...(preset?.patch ?? { strategy: strat }) }));
                }}
                className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 text-xs text-foreground focus:border-primary focus:outline-none focus:ring-2 focus:ring-primary/25"
              >
                {(Object.keys(STRATEGY_META) as BacktestStrategyId[]).map((key) => (
                  <option key={key} value={key}>
                    {STRATEGY_META[key].label}
                  </option>
                ))}
              </select>
              <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
                {activeStrategyInfo.description}
              </p>
            </div>

            {params.strategy === "sma_crossover" && (
              <div className="grid grid-cols-2 gap-2.5">
                <div>
                  <label htmlFor="bt-fast" className="block text-[11px] text-muted-foreground">
                    Fast SMA (d)
                  </label>
                  <input
                    id="bt-fast"
                    type="number"
                    min={2}
                    max={90}
                    value={params.fast_period}
                    onChange={(e) =>
                      setParams((p) => ({ ...p, fast_period: Number(e.target.value) || 10 }))
                    }
                    className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums focus:border-primary focus:outline-none"
                  />
                </div>
                <div>
                  <label htmlFor="bt-slow" className="block text-[11px] text-muted-foreground">
                    Slow SMA (d)
                  </label>
                  <input
                    id="bt-slow"
                    type="number"
                    min={5}
                    max={200}
                    value={params.slow_period}
                    onChange={(e) =>
                      setParams((p) => ({ ...p, slow_period: Number(e.target.value) || 30 }))
                    }
                    className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums focus:border-primary focus:outline-none"
                  />
                </div>
              </div>
            )}

            {params.strategy === "rsi_mean_reversion" && (
              <div className="space-y-2.5">
                <div>
                  <label htmlFor="bt-rsi-len" className="block text-[11px] text-muted-foreground">
                    RSI Period (days)
                  </label>
                  <input
                    id="bt-rsi-len"
                    type="number"
                    min={4}
                    max={50}
                    value={params.fast_period}
                    onChange={(e) =>
                      setParams((p) => ({ ...p, fast_period: Number(e.target.value) || 14 }))
                    }
                    className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums focus:border-primary focus:outline-none"
                  />
                </div>
                <div className="grid grid-cols-2 gap-2.5">
                  <div>
                    <label htmlFor="bt-rsi-low" className="block text-[11px] text-muted-foreground">
                      Oversold Entry
                    </label>
                    <input
                      id="bt-rsi-low"
                      type="number"
                      min={10}
                      max={45}
                      value={params.rsi_oversold}
                      onChange={(e) =>
                        setParams((p) => ({ ...p, rsi_oversold: Number(e.target.value) || 30 }))
                      }
                      className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums focus:border-primary focus:outline-none"
                    />
                  </div>
                  <div>
                    <label htmlFor="bt-rsi-high" className="block text-[11px] text-muted-foreground">
                      Overbought Exit
                    </label>
                    <input
                      id="bt-rsi-high"
                      type="number"
                      min={55}
                      max={90}
                      value={params.rsi_overbought}
                      onChange={(e) =>
                        setParams((p) => ({ ...p, rsi_overbought: Number(e.target.value) || 70 }))
                      }
                      className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums focus:border-primary focus:outline-none"
                    />
                  </div>
                </div>
              </div>
            )}

            {params.strategy === "breakout_channel" && (
              <div className="grid grid-cols-2 gap-2.5">
                <div>
                  <label htmlFor="bt-bo-entry" className="block text-[11px] text-muted-foreground">
                    Entry High (d)
                  </label>
                  <input
                    id="bt-bo-entry"
                    type="number"
                    min={5}
                    max={120}
                    value={params.slow_period}
                    onChange={(e) =>
                      setParams((p) => ({ ...p, slow_period: Number(e.target.value) || 20 }))
                    }
                    className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums focus:border-primary focus:outline-none"
                  />
                </div>
                <div>
                  <label htmlFor="bt-bo-exit" className="block text-[11px] text-muted-foreground">
                    Exit Low (d)
                  </label>
                  <input
                    id="bt-bo-exit"
                    type="number"
                    min={2}
                    max={60}
                    value={params.fast_period}
                    onChange={(e) =>
                      setParams((p) => ({ ...p, fast_period: Number(e.target.value) || 10 }))
                    }
                    className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums focus:border-primary focus:outline-none"
                  />
                </div>
              </div>
            )}

            {params.strategy === "bollinger_reversion" && (
              <div className="grid grid-cols-2 gap-2.5">
                <div>
                  <label htmlFor="bt-bb-period" className="block text-[11px] text-muted-foreground">
                    Band Period (d)
                  </label>
                  <input
                    id="bt-bb-period"
                    type="number"
                    min={5}
                    max={100}
                    value={params.fast_period}
                    onChange={(e) =>
                      setParams((p) => ({ ...p, fast_period: Number(e.target.value) || 20 }))
                    }
                    className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums focus:border-primary focus:outline-none"
                  />
                </div>
                <div>
                  <label htmlFor="bt-bb-std" className="block text-[11px] text-muted-foreground">
                    Std Dev (σ)
                  </label>
                  <input
                    id="bt-bb-std"
                    type="number"
                    step="0.1"
                    min={1.0}
                    max={3.5}
                    value={params.bollinger_std}
                    onChange={(e) =>
                      setParams((p) => ({ ...p, bollinger_std: Number(e.target.value) || 2.0 }))
                    }
                    className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums focus:border-primary focus:outline-none"
                  />
                </div>
              </div>
            )}
          </div>

          {/* Section 3: Capital & Risk */}
          <div className="space-y-2.5 border-t border-border/60 pt-3">
            <div className="grid grid-cols-2 gap-2.5">
              <div>
                <label htmlFor="bt-capital" className="block text-[11px] text-muted-foreground">
                  Initial Capital (₹)
                </label>
                <input
                  id="bt-capital"
                  type="number"
                  step={5000}
                  min={1000}
                  max={100000000}
                  value={params.initial_capital}
                  onChange={(e) =>
                    setParams((p) => ({ ...p, initial_capital: Number(e.target.value) || 100000 }))
                  }
                  className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums focus:border-primary focus:outline-none"
                />
              </div>
              <div>
                <label htmlFor="bt-size" className="block text-[11px] text-muted-foreground">
                  Position Size (%)
                </label>
                <input
                  id="bt-size"
                  type="number"
                  min={10}
                  max={100}
                  value={params.position_size_pct}
                  onChange={(e) =>
                    setParams((p) => ({ ...p, position_size_pct: Number(e.target.value) || 100 }))
                  }
                  className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums focus:border-primary focus:outline-none"
                />
              </div>
            </div>

            <div className="grid grid-cols-2 gap-2.5">
              <div>
                <label htmlFor="bt-sl" className="block text-[11px] text-muted-foreground">
                  Stop-Loss (%)
                </label>
                <input
                  id="bt-sl"
                  type="number"
                  step="0.5"
                  min={0}
                  max={50}
                  value={params.stop_loss_pct}
                  onChange={(e) =>
                    setParams((p) => ({ ...p, stop_loss_pct: Math.max(0, Number(e.target.value)) }))
                  }
                  className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums focus:border-primary focus:outline-none"
                />
              </div>
              <div>
                <label htmlFor="bt-tp" className="block text-[11px] text-muted-foreground">
                  Take-Profit (%)
                </label>
                <input
                  id="bt-tp"
                  type="number"
                  step="0.5"
                  min={0}
                  max={150}
                  value={params.take_profit_pct}
                  onChange={(e) =>
                    setParams((p) => ({ ...p, take_profit_pct: Math.max(0, Number(e.target.value)) }))
                  }
                  className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums focus:border-primary focus:outline-none"
                />
              </div>
            </div>
          </div>

          {/* Section 4: Costs & Risk-Free Rate */}
          <div className="space-y-2.5 border-t border-border/60 pt-3">
            <div className="grid grid-cols-2 gap-2.5">
              <div>
                <label htmlFor="bt-comm" className="block text-[11px] text-muted-foreground">
                  Commission (bps)
                </label>
                <input
                  id="bt-comm"
                  type="number"
                  min={0}
                  max={100}
                  value={params.commission_bps}
                  onChange={(e) =>
                    setParams((p) => ({ ...p, commission_bps: Math.max(0, Number(e.target.value)) }))
                  }
                  className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums focus:border-primary focus:outline-none"
                />
              </div>
              <div>
                <label htmlFor="bt-slip" className="block text-[11px] text-muted-foreground">
                  Slippage (bps)
                </label>
                <input
                  id="bt-slip"
                  type="number"
                  min={0}
                  max={100}
                  value={params.slippage_bps}
                  onChange={(e) =>
                    setParams((p) => ({ ...p, slippage_bps: Math.max(0, Number(e.target.value)) }))
                  }
                  className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums focus:border-primary focus:outline-none"
                />
              </div>
            </div>
          </div>

          <button
            type="submit"
            disabled={loading}
            className="flex w-full items-center justify-center gap-2 rounded-md bg-primary px-3.5 py-2 text-xs font-medium text-primary-foreground transition-opacity hover:opacity-90 disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
          >
            <Play className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{loading ? "Simulating…" : "Run Backtest"}</span>
          </button>
        </form>

        {/* Right: Metrics & Recharts Analytics */}
        <div className="min-w-0 space-y-5 lg:col-span-8 xl:col-span-9">
          {/* KPI Performance Strip */}
          <section aria-label="Backtest performance metrics">
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 xl:grid-cols-6">
              {loading && !metrics ? (
                Array.from({ length: 6 }).map((_, idx) => (
                  <div
                    key={idx}
                    className="h-[92px] animate-pulse rounded-lg border border-border/70 bg-card p-3.5"
                  >
                    <div className="h-3 w-16 rounded bg-muted" />
                    <div className="mt-3 h-6 w-20 rounded bg-muted" />
                    <div className="mt-2 h-3 w-24 rounded bg-muted/70" />
                  </div>
                ))
              ) : metrics ? (
                <>
                  {/* ROI */}
                  <div className="rounded-lg border border-border/70 bg-card p-3.5">
                    <div className="text-[11px] text-muted-foreground">Total ROI</div>
                    <div
                      className={cn(
                        "mt-1 flex items-center gap-1 text-lg font-semibold font-mono tabular-nums",
                        metrics.roi_pct >= 0 ? "text-success" : "text-danger",
                      )}
                    >
                      {metrics.roi_pct >= 0 ? (
                        <TrendingUp className="h-4 w-4 shrink-0" aria-hidden="true" />
                      ) : (
                        <TrendingDown className="h-4 w-4 shrink-0" aria-hidden="true" />
                      )}
                      <span>{formatSignedPct(metrics.roi_pct)}</span>
                    </div>
                    <div className="mt-1 text-[11px] font-mono tabular-nums text-muted-foreground">
                      Alpha{" "}
                      <span className={metrics.alpha_pct >= 0 ? "text-success" : "text-danger"}>
                        {formatSignedPct(metrics.alpha_pct, 1)}
                      </span>
                    </div>
                  </div>

                  {/* Sharpe Ratio */}
                  <div className="rounded-lg border border-border/70 bg-card p-3.5">
                    <div className="text-[11px] text-muted-foreground">Sharpe Ratio</div>
                    <div
                      className={cn(
                        "mt-1 text-lg font-semibold font-mono tabular-nums",
                        metrics.sharpe_ratio >= 1
                          ? "text-success"
                          : metrics.sharpe_ratio < 0
                            ? "text-danger"
                            : "text-foreground",
                      )}
                    >
                      {metrics.sharpe_ratio.toFixed(2)}
                    </div>
                    <div className="mt-1 text-[11px] font-mono tabular-nums text-muted-foreground">
                      Sortino {metrics.sortino_ratio.toFixed(2)}
                    </div>
                  </div>

                  {/* Max Drawdown */}
                  <div className="rounded-lg border border-border/70 bg-card p-3.5">
                    <div className="text-[11px] text-muted-foreground">Max Drawdown</div>
                    <div className="mt-1 text-lg font-semibold font-mono tabular-nums text-danger">
                      {formatSignedPct(metrics.max_drawdown_pct)}
                    </div>
                    <div className="mt-1 text-[11px] font-mono tabular-nums text-muted-foreground">
                      {metrics.max_drawdown_duration_days}d · Calmar {metrics.calmar_ratio.toFixed(2)}
                    </div>
                  </div>

                  {/* Final Equity */}
                  <div className="rounded-lg border border-border/70 bg-card p-3.5">
                    <div className="text-[11px] text-muted-foreground">Final Equity</div>
                    <div className="mt-1 text-lg font-semibold font-mono tabular-nums text-foreground">
                      {formatInr(metrics.final_equity)}
                    </div>
                    <div className="mt-1 text-[11px] font-mono tabular-nums text-muted-foreground">
                      P&amp;L{" "}
                      <span className={metrics.net_profit_usd >= 0 ? "text-success" : "text-danger"}>
                        {metrics.net_profit_usd >= 0 ? "+" : ""}
                        {formatInr(metrics.net_profit_usd)}
                      </span>
                    </div>
                  </div>

                  {/* Win Rate & Trades */}
                  <div className="rounded-lg border border-border/70 bg-card p-3.5">
                    <div className="text-[11px] text-muted-foreground">Win Rate</div>
                    <div className="mt-1 text-lg font-semibold font-mono tabular-nums text-foreground">
                      {metrics.win_rate_pct.toFixed(1)}%
                    </div>
                    <div className="mt-1 text-[11px] font-mono tabular-nums text-muted-foreground">
                      {metrics.total_trades} trades · PF{" "}
                      {metrics.profit_factor !== null ? metrics.profit_factor.toFixed(2) : "—"}
                    </div>
                  </div>

                  {/* Volatility & Exposure */}
                  <div className="rounded-lg border border-border/70 bg-card p-3.5">
                    <div className="text-[11px] text-muted-foreground">Ann. Volatility</div>
                    <div className="mt-1 text-lg font-semibold font-mono tabular-nums text-foreground">
                      {metrics.annualized_vol_pct.toFixed(1)}%
                    </div>
                    <div className="mt-1 text-[11px] font-mono tabular-nums text-muted-foreground">
                      Exp {metrics.exposure_pct.toFixed(0)}% · Fees {formatInr(metrics.total_fees_usd)}
                    </div>
                  </div>
                </>
              ) : null}
            </div>
          </section>

          {/* Primary Equity Curve Panel (Recharts) */}
          <section className="rounded-lg border border-border/70 bg-card p-4">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2 className="text-sm font-semibold text-foreground">
                  Equity Curve vs Buy &amp; Hold
                </h2>
                <p className="mt-0.5 text-xs text-muted-foreground">
                  Strategy cumulative performance compared against passive {params.symbol} benchmark
                </p>
              </div>
              <div
                role="group"
                aria-label="Equity display scale"
                className="inline-flex items-center rounded-md border border-border/70 bg-background p-0.5"
              >
                <button
                  type="button"
                  onClick={() => setEquityMode("return_pct")}
                  aria-pressed={equityMode === "return_pct"}
                  className={cn(
                    "rounded px-2.5 py-0.5 text-xs font-medium transition-colors whitespace-nowrap shrink-0",
                    equityMode === "return_pct"
                      ? "bg-card text-foreground shadow-sm"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  % Return
                </button>
                <button
                  type="button"
                  onClick={() => setEquityMode("equity")}
                  aria-pressed={equityMode === "equity"}
                  className={cn(
                    "rounded px-2.5 py-0.5 text-xs font-medium transition-colors whitespace-nowrap shrink-0",
                    equityMode === "equity"
                      ? "bg-card text-foreground shadow-sm"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  ₹ Equity
                </button>
              </div>
            </div>

            <div className="mt-3">
              {loading && !result ? (
                <div className="h-[310px] animate-pulse rounded bg-muted/40" />
              ) : result ? (
                <EquityCurveRechart
                  data={result.equity_curve}
                  mode={equityMode}
                  initialCapital={result.params.initial_capital}
                  symbol={result.params.symbol}
                  height={310}
                />
              ) : null}
            </div>

            {metrics && result && (
              <div className="mt-2 flex flex-wrap items-center gap-x-6 gap-y-1 border-t border-border/60 pt-2.5 text-xs text-muted-foreground font-mono tabular-nums">
                <span>
                  CAGR{" "}
                  <span
                    className={cn(
                      "font-semibold",
                      metrics.cagr_pct >= 0 ? "text-success" : "text-danger",
                    )}
                  >
                    {formatSignedPct(metrics.cagr_pct)}
                  </span>
                </span>
                <span>
                  Buy &amp; Hold ({result.params.symbol}){" "}
                  <span className="font-semibold text-foreground">
                    {formatSignedPct(metrics.benchmark_roi_pct)}
                  </span>
                </span>
                <span>
                  Avg Win{" "}
                  <span className="font-semibold text-success">
                    {formatSignedPct(metrics.avg_win_pct)}
                  </span>
                </span>
                <span>
                  Avg Loss{" "}
                  <span className="font-semibold text-danger">
                    {formatSignedPct(metrics.avg_loss_pct)}
                  </span>
                </span>
              </div>
            )}
          </section>

          {/* Secondary Recharts Row: Drawdown + Monthly Returns / Rolling Sharpe */}
          <section className="grid grid-cols-1 gap-4 xl:grid-cols-2">
            {/* Underwater Drawdown */}
            <div className="rounded-lg border border-border/70 bg-card p-4">
              <div className="flex items-baseline justify-between gap-2">
                <div>
                  <h2 className="text-sm font-semibold text-foreground">Underwater Drawdown</h2>
                  <p className="mt-0.5 text-xs text-muted-foreground">
                    Peak-to-trough decline (%) for strategy vs {params.symbol}
                  </p>
                </div>
                {metrics && (
                  <span className="font-mono text-xs tabular-nums text-danger font-medium">
                    Max {formatSignedPct(metrics.max_drawdown_pct)}
                  </span>
                )}
              </div>
              <div className="mt-3">
                {loading && !result ? (
                  <div className="h-[228px] animate-pulse rounded bg-muted/40" />
                ) : result ? (
                  <DrawdownRechart
                    data={result.equity_curve}
                    symbol={result.params.symbol}
                    height={228}
                  />
                ) : null}
              </div>
            </div>

            {/* Monthly Returns or Rolling Sharpe */}
            <div className="rounded-lg border border-border/70 bg-card p-4">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <h2 className="text-sm font-semibold text-foreground">
                    {secondaryTab === "monthly" ? "Monthly Returns" : "Rolling 20D Sharpe"}
                  </h2>
                  <p className="mt-0.5 text-xs text-muted-foreground">
                    {secondaryTab === "monthly"
                      ? `Calendar month strategy return vs ${params.symbol}`
                      : "Annualized 20-day rolling risk-adjusted return"}
                  </p>
                </div>
                <div
                  role="group"
                  aria-label="Secondary chart view"
                  className="inline-flex items-center rounded-md border border-border/70 bg-background p-0.5"
                >
                  <button
                    type="button"
                    onClick={() => setSecondaryTab("monthly")}
                    aria-pressed={secondaryTab === "monthly"}
                    className={cn(
                      "rounded px-2 py-0.5 text-xs font-medium transition-colors whitespace-nowrap shrink-0",
                      secondaryTab === "monthly"
                        ? "bg-card text-foreground shadow-sm"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    Monthly
                  </button>
                  <button
                    type="button"
                    onClick={() => setSecondaryTab("sharpe")}
                    aria-pressed={secondaryTab === "sharpe"}
                    className={cn(
                      "rounded px-2 py-0.5 text-xs font-medium transition-colors whitespace-nowrap shrink-0",
                      secondaryTab === "sharpe"
                        ? "bg-card text-foreground shadow-sm"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    Rolling Sharpe
                  </button>
                </div>
              </div>

              <div className="mt-3">
                {loading && !result ? (
                  <div className="h-[228px] animate-pulse rounded bg-muted/40" />
                ) : result ? (
                  secondaryTab === "monthly" ? (
                    <MonthlyReturnsRechart
                      data={result.monthly_returns}
                      symbol={result.params.symbol}
                      height={228}
                    />
                  ) : (
                    <RollingSharpeRechart data={result.equity_curve} height={228} />
                  )
                ) : null}
              </div>
            </div>
          </section>

          {/* Executed Trades Log */}
          <section className="rounded-lg border border-border/70 bg-card p-4">
            <div className="flex items-baseline justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold text-foreground">Executed Trade Log</h2>
                <p className="mt-0.5 text-xs text-muted-foreground">
                  Round-trip fills with commission and slippage applied
                </p>
              </div>
              {metrics && (
                <span className="font-mono text-xs tabular-nums text-muted-foreground">
                  {metrics.winning_trades}W / {metrics.losing_trades}L ({metrics.total_trades} total)
                </span>
              )}
            </div>

            <div className="mt-3 overflow-x-auto">
              {!result || result.trades.length === 0 ? (
                <div className="py-8 text-center text-xs text-muted-foreground">
                  No trades triggered with the current signal thresholds. Try widening the lookback window or adjusting signal parameters.
                </div>
              ) : (
                <table className="w-full border-collapse text-xs">
                  <thead>
                    <tr className="border-b border-border/70 text-[11px] text-muted-foreground">
                      <th className="py-2 text-left font-medium">#</th>
                      <th className="py-2 text-left font-medium">Entry</th>
                      <th className="py-2 text-left font-medium">Exit</th>
                      <th className="py-2 text-right font-medium">Entry Price</th>
                      <th className="py-2 text-right font-medium">Exit Price</th>
                      <th className="py-2 text-right font-medium">Net P&amp;L</th>
                      <th className="py-2 text-right font-medium">Return</th>
                      <th className="py-2 text-right font-medium">Days</th>
                      <th className="py-2 text-right font-medium">Exit Reason</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/50 font-mono tabular-nums">
                    {result.trades.slice(0, 18).map((trade) => {
                      const isWin = trade.pnl_usd >= 0;
                      return (
                        <tr key={trade.trade_no} className="hover:bg-muted/40 transition-colors">
                          <td className="py-2 pr-2 text-muted-foreground">{trade.trade_no}</td>
                          <td className="py-2 pr-3 text-foreground whitespace-nowrap">
                            {trade.entry_date}
                          </td>
                          <td className="py-2 pr-3 text-foreground whitespace-nowrap">
                            {trade.exit_date}
                          </td>
                          <td className="py-2 text-right text-muted-foreground">
                            {formatPrice(trade.entry_price)}
                          </td>
                          <td className="py-2 text-right text-foreground">
                            {formatPrice(trade.exit_price)}
                          </td>
                          <td
                            className={cn(
                              "py-2 text-right font-medium",
                              isWin ? "text-success" : "text-danger",
                            )}
                          >
                            {isWin ? "+" : ""}
                            {formatInr(trade.pnl_usd)}
                          </td>
                          <td
                            className={cn(
                              "py-2 text-right font-medium",
                              isWin ? "text-success" : "text-danger",
                            )}
                          >
                            {formatSignedPct(trade.return_pct)}
                          </td>
                          <td className="py-2 text-right text-muted-foreground">
                            {trade.holding_days}
                          </td>
                          <td className="py-2 text-right font-sans text-muted-foreground whitespace-nowrap">
                            {formatExitReason(trade.exit_reason)}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}

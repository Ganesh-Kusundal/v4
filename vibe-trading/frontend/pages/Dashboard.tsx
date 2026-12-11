import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { Link } from "react-router";
import {
  AlertCircle,
  ArrowUpRight,
  Bot,
  Globe,
  Newspaper,
  RefreshCw,
  RotateCcw,
  Search,
  TrendingDown,
  TrendingUp,
} from "lucide-react";
import {
  api,
  type MarketIndexSummary,
  type MarketOverviewRange,
  type MarketOverviewResponse,
  type MarketScope,
  type PortfolioSnapshot,
  type RunListItem,
  type SectorPerformanceItem,
  type YahooQuoteSummary,
} from "@/lib/api";
import { cn } from "@/lib/utils";
import { IndexSparkline } from "@/components/dashboard/IndexSparkline";
import {
  IndicesPerformanceChart,
  type PerformanceScaleMode,
} from "@/components/dashboard/IndicesPerformanceChart";
import {
  SectorPerformanceChart,
  type SectorMetricMode,
} from "@/components/dashboard/SectorPerformanceChart";
import { VolatilityRegimeChart } from "@/components/dashboard/VolatilityRegimeChart";
import { VolatilityTrendChart } from "@/components/charts/VolatilityTrendChart";
import { MarketSentimentSidebar } from "@/components/dashboard/MarketSentimentSidebar";
import { GlobalMarketNewsSection } from "@/components/dashboard/GlobalMarketNewsSection";
import { formatInr } from "@/lib/intradayEdge";
import { useLiveQuotes } from "@/hooks/useLiveQuotes";
import {
  dashboardOverviewPollMs,
  gatewayLiveIndexId,
  overlayLiveIndex,
} from "@/lib/liveIndices";
import {
  isSyntheticMarketRow,
  liveText,
  provenanceLabel,
  UNAVAILABLE_TEXT,
  UNKNOWN_TEXT,
} from "../../shared/format.ts";
import { rankSectorExtremes } from "../../shared/marketView.ts";
import { isIndianDisplaySymbol, toDisplaySymbol } from "../../shared/symbols.ts";

const RANGES: MarketOverviewRange[] = ["1M", "3M", "6M", "1Y"];
const IN_HEADLINE_SYMBOLS = ["NIFTY", "BANKNIFTY", "SENSEX", "INDIAVIX"];
const IN_DEFAULT_ACTIVE_SYMBOLS = ["NIFTY", "BANKNIFTY", "SENSEX", "NIFTY IT", "GOLDBEES", "USDINR=X"];
const GLOBAL_HEADLINE_SYMBOLS = ["^GSPC", "^IXIC", "^FTSE", "^VIX"];
const GLOBAL_DEFAULT_ACTIVE_SYMBOLS = ["^GSPC", "^IXIC", "^DJI", "^FTSE", "^N225", "GC=F"];

const WORKSPACE_LINKS = [
  { label: "Intraday Edge", to: "/intraday-edge" },
  { label: "Backtesting Lab", to: "/backtesting-lab" },
  { label: "Portfolio", to: "/portfolio" },
  { label: "Options Lab", to: "/options" },
  { label: "Alpha Zoo", to: "/alpha-zoo" },
  { label: "Correlation", to: "/correlation" },
] as const;

function formatPrice(value: number, unit?: string, symbol?: string): string {
  if (!Number.isFinite(value)) return "—";
  const isInr = unit === "INR" || isIndianDisplaySymbol(symbol);
  const isUsd = unit === "USD";
  const decimals = value >= 1000 ? 0 : 2;
  if (isInr) {
    return `₹${value.toLocaleString("en-IN", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    })}`;
  }
  if (isUsd) {
    return `$${value.toLocaleString("en-US", {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    })}`;
  }
  return value.toLocaleString("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

function formatSignedPct(value: number | null, decimals = 2): string {
  if (value == null || !Number.isFinite(value)) return "—";
  const sign = value > 0 ? "+" : "";
  return `${sign}${value.toFixed(decimals)}%`;
}

function formatRunReturn(value: number | undefined): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  const pct = Math.abs(value) <= 3 ? value * 100 : value;
  return formatSignedPct(pct, 1);
}

function formatShortDate(iso: string | undefined): string {
  if (!iso) return "—";
  return iso.slice(0, 10);
}

export function Dashboard() {
  const [marketScope, setMarketScope] = useState<MarketScope>("IN");
  const [range, setRange] = useState<MarketOverviewRange>("3M");
  const [scaleMode, setScaleMode] = useState<PerformanceScaleMode>("return_pct");
  const [sectorMetric, setSectorMetric] = useState<SectorMetricMode>("period");
  const [activeSymbols, setActiveSymbols] = useState<string[]>(IN_DEFAULT_ACTIVE_SYMBOLS);
  const [focusedSymbol, setFocusedSymbol] = useState<string | null>(null);
  const [sentimentOpen, setSentimentOpen] = useState(true);

  const [market, setMarket] = useState<MarketOverviewResponse | null>(null);
  const [runs, setRuns] = useState<RunListItem[]>([]);
  const [portfolio, setPortfolio] = useState<PortfolioSnapshot | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [refreshNonce, setRefreshNonce] = useState(0);

  const [quoteInput, setQuoteInput] = useState("");
  const [quoteLoading, setQuoteLoading] = useState(false);
  const [quoteError, setQuoteError] = useState<string | null>(null);
  const [quoteResult, setQuoteResult] = useState<YahooQuoteSummary | null>(null);

  const defaultSymbolsForScope =
    marketScope === "GLOBAL" ? GLOBAL_DEFAULT_ACTIVE_SYMBOLS : IN_DEFAULT_ACTIVE_SYMBOLS;
  const headlineSymbolsForScope =
    marketScope === "GLOBAL" ? GLOBAL_HEADLINE_SYMBOLS : IN_HEADLINE_SYMBOLS;

  const headlineLiveIds = useMemo(
    () =>
      headlineSymbolsForScope
        .map((sym) => gatewayLiveIndexId(sym))
        .filter((id): id is string => id !== null),
    [headlineSymbolsForScope],
  );
  const { quotes: liveQuotes, status: liveStatus } = useLiveQuotes(headlineLiveIds, {
    enabled: marketScope === "IN",
  });

  // Fallback polling (spec 0007 P5): while the tick socket is not live, the
  // REST overview refreshes on the poll cadence instead of going stale.
  useEffect(() => {
    if (marketScope !== "IN") return;
    const ms = dashboardOverviewPollMs(liveStatus);
    if (!ms) return;
    const id = setInterval(() => setRefreshNonce((n) => n + 1), ms);
    return () => clearInterval(id);
  }, [liveStatus, marketScope]);

  const handleChangeMarketScope = useCallback((nextScope: MarketScope) => {
    setMarketScope(nextScope);
    setActiveSymbols(
      nextScope === "GLOBAL" ? GLOBAL_DEFAULT_ACTIVE_SYMBOLS : IN_DEFAULT_ACTIVE_SYMBOLS,
    );
    setFocusedSymbol(null);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const isInitial = market === null;
    if (isInitial) {
      setLoading(true);
    } else {
      setRefreshing(true);
    }
    setError(null);

    const fetchMarket = api.getMarketOverview(range, marketScope, controller.signal);
    const fetchRuns = api.listRuns(5).catch(() => [] as RunListItem[]);
    const fetchPortfolio =
      api
        .getPortfolio()
        .then((res) => res.snapshot ?? null)
        .catch(() => null);

    Promise.all([fetchMarket, fetchRuns, fetchPortfolio])
      .then(([marketRes, runsRes, portfolioRes]) => {
        if (controller.signal.aborted) return;
        setMarket(marketRes);
        setRuns(Array.isArray(runsRes) ? runsRes.slice(0, 5) : []);
        setPortfolio(portfolioRes);
        setLoading(false);
        setRefreshing(false);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        const message = err instanceof Error ? err.message : "Failed to load market overview";
        setError(message);
        setLoading(false);
        setRefreshing(false);
      });

    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [range, marketScope, refreshNonce]);

  const headlineIndices = useMemo(() => {
    if (!market) return [];
    const bySym = new Map(market.indices.map((i) => [i.symbol, i]));
    const picked = headlineSymbolsForScope
      .map((s) => bySym.get(s))
      .filter((x): x is MarketIndexSummary => Boolean(x));
    const base = picked.length > 0 ? picked : market.indices.slice(0, 4);
    return base.map((item) => {
      if (isSyntheticMarketRow(item)) return item;
      const gid = gatewayLiveIndexId(item.symbol);
      return gid ? overlayLiveIndex(item, liveQuotes[gid]) : item;
    });
  }, [market, headlineSymbolsForScope, liveQuotes]);

  // The sector panel's summary line ranks the sector list, never the benchmark
  // list: `breadth.top_performer`/`breadth.laggard` are benchmark extremes and
  // printed a gold ETF as the sector "Laggard" under a Nifty-sectoral heading.
  // It follows the panel's own metric toggle.
  const sectorExtremes = useMemo(
    () =>
      rankSectorExtremes(
        (market?.sectors ?? []).filter((s) => !isSyntheticMarketRow(s)),
        sectorMetric,
      ),
    [market, sectorMetric],
  );
  const sectorReturnPct = (row: SectorPerformanceItem | null) =>
    row === null ? null : sectorMetric === "period" ? row.return_period_pct : row.return_5d_pct;

  const handleToggleSymbol = useCallback((symbol: string) => {
    setActiveSymbols((prev) => {
      if (prev.includes(symbol)) {
        if (prev.length <= 1) return prev;
        return prev.filter((s) => s !== symbol);
      }
      return [...prev, symbol];
    });
    setFocusedSymbol((prev) => (prev === symbol ? null : prev));
  }, []);

  const handleFocusSymbol = useCallback((symbol: string) => {
    setActiveSymbols((prev) => (prev.includes(symbol) ? prev : [...prev, symbol]));
    setFocusedSymbol((prev) => (prev === symbol ? null : symbol));
  }, []);

  const handleResetSelection = useCallback(() => {
    setActiveSymbols(defaultSymbolsForScope);
    setFocusedSymbol(null);
  }, [defaultSymbolsForScope]);

  const isCustomSelection = useMemo(() => {
    if (focusedSymbol !== null) return true;
    if (activeSymbols.length !== defaultSymbolsForScope.length) return true;
    return defaultSymbolsForScope.some((s) => !activeSymbols.includes(s));
  }, [activeSymbols, focusedSymbol, defaultSymbolsForScope]);

  const handleLookupQuote = async (e: FormEvent) => {
    e.preventDefault();
    const sym = quoteInput.trim().toUpperCase();
    if (!sym) return;
    setQuoteLoading(true);
    setQuoteError(null);
    try {
      const res = await api.getYahooQuote(sym, marketScope);
      setQuoteResult(res);
    } catch (err: unknown) {
      setQuoteError(err instanceof Error ? err.message : "Unable to fetch Yahoo Finance quote");
    } finally {
      setQuoteLoading(false);
    }
  };

  const topHoldings = useMemo(() => {
    if (!portfolio) return [];
    const total = portfolio.totals?.inr || 0;
    const raw = (portfolio.positions || [])
      .filter((p) => typeof p.market_value === "number")
      .map((p) => ({
        symbol: p.symbol,
        valueInr: p.market_value ?? 0,
      }));

    return [...raw]
      .sort((a, b) => b.valueInr - a.valueInr)
      .slice(0, 4)
      .map((item) => ({
        ...item,
        weightPct: total > 0 ? (item.valueInr / total) * 100 : 0,
      }));
  }, [portfolio]);

  const totalUnrealizedPnl = useMemo(() => {
    if (!portfolio) return null;
    const items = portfolio.positions || [];
    const priced = items.filter((p) => typeof p.unrealized_pnl === "number");
    if (!priced.length) return null;
    return priced.reduce((sum, p) => sum + (p.unrealized_pnl || 0), 0);
  }, [portfolio]);

  /** True when the gateway is down or every broker failed: show unavailable, not ₹0. */
  const portfolioDegraded = useMemo(() => {
    if (!portfolio) return false;
    const accounts = portfolio.accounts || [];
    return accounts.length > 0 && accounts.every((a) => a.status === "error");
  }, [portfolio]);

  const benchmarkSymbols = useMemo(
    () => (market ? market.indices.map((i) => i.symbol) : headlineSymbolsForScope),
    [market, headlineSymbolsForScope],
  );

  const isGlobalView = marketScope === "GLOBAL";

  return (
    <div className="mx-auto max-w-[1640px] space-y-5 px-4 py-5 sm:px-6 lg:px-8">
      {/* Header Bar */}
      <header className="flex flex-col gap-3 border-b border-border/70 pb-4 sm:flex-row sm:items-end sm:justify-between">
        <div className="min-w-0">
          <h1 className="text-xl font-semibold tracking-tight text-foreground sm:text-2xl">
            {isGlobalView ? "Global Market Overview (Yahoo Finance)" : "Indian Market Overview"}
          </h1>
          <p className="mt-1 text-xs text-muted-foreground font-mono tabular-nums">
            {market ? (
              <>
                <span>As of {market.as_of}</span>
                <span className="mx-2 text-border">·</span>
                <span>
                  {market.indices.length}{" "}
                  {isGlobalView ? "Global Benchmarks (Yahoo Finance)" : "NSE/BSE Benchmarks"}
                </span>
                <span className="mx-2 text-border">·</span>
                <span>
                  Regime:{" "}
                  <span
                    className={cn(
                      "font-sans font-medium",
                      market.breadth.regime === "Risk-On"
                        ? "text-success"
                        : market.breadth.regime === "Defensive"
                          ? "text-danger"
                          : "text-foreground",
                    )}
                  >
                    {market.breadth.regime ?? "—"}
                  </span>
                </span>
              </>
            ) : (
              <span>
                {isGlobalView
                  ? "Loading S&P 500, Nasdaq, FTSE, Nikkei, commodities, and global volatility…"
                  : "Loading NSE/BSE benchmarks, sector rotation, and India volatility regime…"}
              </span>
            )}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Market Scope Segmented Control */}
          <div
            role="group"
            aria-label="Market scope"
            className="inline-flex items-center rounded-md border border-border/70 bg-card p-0.5"
          >
            <button
              type="button"
              onClick={() => handleChangeMarketScope("IN")}
              aria-pressed={marketScope === "IN"}
              className={cn(
                "inline-flex items-center gap-1 rounded px-2.5 py-1 text-xs font-medium transition-colors whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
                marketScope === "IN"
                  ? "bg-primary text-primary-foreground"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              <span>India (NSE)</span>
            </button>
            <button
              type="button"
              onClick={() => handleChangeMarketScope("GLOBAL")}
              aria-pressed={marketScope === "GLOBAL"}
              className={cn(
                "inline-flex items-center gap-1 rounded px-2.5 py-1 text-xs font-medium transition-colors whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
                marketScope === "GLOBAL"
                  ? "bg-primary text-primary-foreground"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              <Globe className="h-3 w-3" aria-hidden="true" />
              <span>Global (Yahoo)</span>
            </button>
          </div>

          {/* Time Range Segmented Control */}
          <div
            role="group"
            aria-label="Performance timeframe"
            className="inline-flex items-center rounded-md border border-border/70 bg-card p-0.5"
          >
            {RANGES.map((item) => (
              <button
                key={item}
                type="button"
                onClick={() => setRange(item)}
                aria-pressed={range === item}
                className={cn(
                  "rounded px-2.5 py-1 text-xs font-medium font-mono tabular-nums transition-colors whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
                  range === item
                    ? "bg-primary text-primary-foreground"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                {item}
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={() => setRefreshNonce((n) => n + 1)}
            disabled={refreshing}
            aria-label="Refresh market data"
            className="inline-flex items-center gap-1.5 rounded-md border border-border/70 bg-card px-2.5 py-1.5 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground disabled:opacity-50 whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", refreshing && "animate-spin")} aria-hidden="true" />
            <span className="hidden sm:inline">Refresh</span>
          </button>

          <button
            type="button"
            onClick={() => setSentimentOpen((open) => !open)}
            aria-pressed={sentimentOpen}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs font-medium transition-colors whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
              sentimentOpen
                ? "border-primary/40 bg-primary/10 text-primary"
                : "border-border/70 bg-card text-muted-foreground hover:bg-muted/60 hover:text-foreground",
            )}
          >
            <Newspaper className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Sentiment</span>
          </button>

          <Link
            to="/agent"
            className="inline-flex items-center gap-1.5 rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground transition-opacity hover:opacity-90 whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
          >
            <Bot className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Ask Assistant</span>
          </Link>
        </div>
      </header>

      {/* Main Content + Market Sentiment Sidebar */}
      <div
        className={cn(
          "grid grid-cols-1 gap-5 items-start",
          sentimentOpen && "xl:grid-cols-[minmax(0,1fr)_356px]",
        )}
      >
        <div className="min-w-0 space-y-5">

      {/* Error State */}
      {error && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-danger/40 bg-danger/5 px-4 py-3 text-sm text-foreground"
        >
          <div className="flex items-center gap-2">
            <AlertCircle className="h-4 w-4 shrink-0 text-danger" aria-hidden="true" />
            <span>{error}</span>
          </div>
          <button
            type="button"
            onClick={() => setRefreshNonce((n) => n + 1)}
            className="rounded-md border border-border bg-card px-3 py-1 text-xs font-medium text-foreground hover:bg-muted"
          >
            Retry
          </button>
        </div>
      )}

      {/* Row 1: Headline Benchmark KPI Strip */}
      <section aria-label="Headline benchmarks">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
          {loading && !market
            ? Array.from({ length: 4 }).map((_, idx) => (
                <div
                  key={idx}
                  className="h-[132px] animate-pulse rounded-lg border border-border/70 bg-card p-4"
                >
                  <div className="h-3 w-28 rounded bg-muted" />
                  <div className="mt-3 h-7 w-24 rounded bg-muted" />
                  <div className="mt-4 h-8 w-full rounded bg-muted/70" />
                </div>
              ))
            : headlineIndices.map((item) => {
                const isPeriodUp = item.change_period_pct >= 0;
                const isDayUp = item.change_1d_pct >= 0;
                const isFocused = focusedSymbol === item.symbol;
                // A synthetic row is the app's own filler: the card blanks to "—"
                // and says so, instead of printing a made-up level as a live one.
                const synthetic = isSyntheticMarketRow(item);

                return (
                  <button
                    key={item.symbol}
                    type="button"
                    onClick={() => handleFocusSymbol(item.symbol)}
                    aria-pressed={isFocused}
                    className={cn(
                      "group flex flex-col justify-between rounded-lg border bg-card p-4 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
                      isFocused
                        ? "border-primary/70 bg-primary/[0.03]"
                        : "border-border/70 hover:border-border",
                    )}
                  >
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <span
                            className="h-2 w-2 rounded-full shrink-0"
                            style={{ backgroundColor: item.color }}
                            aria-hidden="true"
                          />
                          <span className="truncate text-xs font-medium text-muted-foreground">
                            {item.name}
                          </span>
                        </div>
                        <div className="mt-1.5 flex items-baseline gap-2">
                          <span className="text-xl font-semibold tracking-tight text-foreground font-mono tabular-nums">
                            {liveText(item, formatPrice(item.last, item.unit, item.symbol))}
                          </span>
                          <span className="text-[11px] font-mono text-muted-foreground">
                            {item.symbol}
                          </span>
                          {synthetic && (
                            <span className="rounded border border-border/70 px-1 py-px text-[9px] uppercase tracking-wide text-muted-foreground">
                              {UNAVAILABLE_TEXT}
                            </span>
                          )}
                          {!synthetic &&
                            liveStatus === "live" &&
                            gatewayLiveIndexId(item.symbol) &&
                            liveQuotes[gatewayLiveIndexId(item.symbol) ?? ""] && (
                              <span className="rounded border border-success/40 bg-success/10 px-1 py-px text-[9px] uppercase tracking-wide text-success">
                                Live
                              </span>
                            )}
                        </div>
                      </div>

                      <div className="text-right font-mono tabular-nums shrink-0">
                        <div
                          className={cn(
                            "inline-flex items-center gap-1 text-xs font-semibold",
                            synthetic
                              ? "text-muted-foreground"
                              : isPeriodUp
                                ? "text-success"
                                : "text-danger",
                          )}
                        >
                          {!synthetic &&
                            (isPeriodUp ? (
                              <TrendingUp className="h-3.5 w-3.5" aria-hidden="true" />
                            ) : (
                              <TrendingDown className="h-3.5 w-3.5" aria-hidden="true" />
                            ))}
                          <span>{liveText(item, formatSignedPct(item.change_period_pct, 2))}</span>
                        </div>
                        <div className="mt-0.5 text-[11px] text-muted-foreground">
                          1D{" "}
                          <span className={synthetic ? "text-muted-foreground" : isDayUp ? "text-success" : "text-danger"}>
                            {liveText(item, formatSignedPct(item.change_1d_pct, 2))}
                          </span>
                        </div>
                      </div>
                    </div>

                    <div className="mt-2">
                      {synthetic ? (
                        // No sparkline: a plausible curve is the convincing part.
                        <div className="flex h-[42px] items-center text-[11px] text-muted-foreground">
                          No live series for {item.symbol}
                        </div>
                      ) : (
                        <IndexSparkline points={item.sparkline} positive={isPeriodUp} height={42} />
                      )}
                    </div>
                  </button>
                );
              })}
        </div>
      </section>

      {/* Row 2: Focal Multi-Index Performance Chart + Benchmarks Watchlist */}
      <section aria-label="Major indices performance" className="grid grid-cols-1 gap-4 lg:grid-cols-12 items-stretch">
        {/* Primary ECharts Indices Performance */}
        <div className="flex flex-col rounded-lg border border-border/70 bg-card p-4 lg:col-span-8">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
            <div>
              <h2 className="text-sm font-semibold text-foreground">
                {isGlobalView ? "Global Benchmarks Performance" : "Major Indian Benchmarks Performance"}
              </h2>
              <p className="mt-0.5 text-xs text-muted-foreground">
                {isGlobalView
                  ? `Normalized ${range} cumulative performance across US, UK, Japan indices, gold & crude via Yahoo Finance`
                  : `Normalized ${range} cumulative performance across Nifty, Sensex, sector indices, gold ETF, and USD/INR`}
              </p>
            </div>

            <div className="flex items-center gap-2 self-start">
              {isCustomSelection && (
                <button
                  type="button"
                  onClick={handleResetSelection}
                  className="inline-flex items-center gap-1 rounded px-2 py-1 text-xs text-muted-foreground transition-colors hover:bg-muted hover:text-foreground whitespace-nowrap shrink-0"
                >
                  <RotateCcw className="h-3 w-3" aria-hidden="true" />
                  <span>Reset</span>
                </button>
              )}
              <div
                role="group"
                aria-label="Chart scale mode"
                className="inline-flex items-center rounded-md border border-border/70 bg-background p-0.5"
              >
                <button
                  type="button"
                  onClick={() => setScaleMode("return_pct")}
                  aria-pressed={scaleMode === "return_pct"}
                  className={cn(
                    "rounded px-2 py-0.5 text-xs font-medium transition-colors whitespace-nowrap shrink-0",
                    scaleMode === "return_pct"
                      ? "bg-card text-foreground shadow-sm"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  % Return
                </button>
                <button
                  type="button"
                  onClick={() => setScaleMode("rebased_100")}
                  aria-pressed={scaleMode === "rebased_100"}
                  className={cn(
                    "rounded px-2 py-0.5 text-xs font-medium transition-colors whitespace-nowrap shrink-0",
                    scaleMode === "rebased_100"
                      ? "bg-card text-foreground shadow-sm"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  Base 100
                </button>
              </div>
            </div>
          </div>

          {/* Interactive Series Toggles */}
          {market && (
            <div className="mt-3 flex flex-wrap items-center gap-x-2 gap-y-1.5 border-y border-border/60 py-2">
              {market.indices.map((item) => {
                const isActive = activeSymbols.includes(item.symbol);
                const isFocused = focusedSymbol === item.symbol;
                return (
                  <button
                    key={item.symbol}
                    type="button"
                    onClick={() => handleToggleSymbol(item.symbol)}
                    aria-pressed={isActive}
                    className={cn(
                      "inline-flex items-center gap-1.5 rounded px-2 py-1 text-xs transition-colors whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
                      isFocused
                        ? "bg-primary/10 text-foreground font-medium"
                        : isActive
                          ? "bg-muted/70 text-foreground font-medium hover:bg-muted"
                          : "text-muted-foreground/65 hover:bg-muted/40 hover:text-foreground",
                    )}
                  >
                    <span
                      className="h-2 w-2 rounded-full shrink-0"
                      style={{
                        backgroundColor: item.color,
                        opacity: isActive ? 1 : 0.35,
                      }}
                      aria-hidden="true"
                    />
                    <span className="font-mono">{item.symbol}</span>
                    <span className="hidden xl:inline text-[11px] text-muted-foreground font-normal">
                      {item.name}
                    </span>
                  </button>
                );
              })}
            </div>
          )}

          {/* Chart Canvas */}
          <div className="mt-2 flex-1">
            {loading && !market ? (
              <div className="h-[356px] animate-pulse rounded bg-muted/40" />
            ) : market ? (
              <IndicesPerformanceChart
                dates={market.performance_series.dates}
                series={market.performance_series.series}
                indices={market.indices}
                activeSymbols={activeSymbols}
                scaleMode={scaleMode}
                focusedSymbol={focusedSymbol}
                height={356}
              />
            ) : null}
          </div>
        </div>

        {/* Right: Benchmarks Watchlist Table */}
        <div className="flex flex-col rounded-lg border border-border/70 bg-card p-4 lg:col-span-4">
          <div className="flex items-baseline justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-foreground">Benchmarks</h2>
              <p className="mt-0.5 text-xs text-muted-foreground">
                Click a row to highlight on chart
              </p>
            </div>
            <span className="text-[11px] font-mono text-muted-foreground">
              {range} Window
            </span>
          </div>

          <div className="mt-3 flex-1 overflow-x-auto">
            {loading && !market ? (
              <div className="space-y-2">
                {Array.from({ length: 7 }).map((_, idx) => (
                  <div key={idx} className="h-10 animate-pulse rounded bg-muted/40" />
                ))}
              </div>
            ) : market ? (
              <table className="w-full border-collapse text-xs">
                <thead>
                  <tr className="border-b border-border/70 text-[11px] text-muted-foreground">
                    <th className="py-2 text-left font-medium">Index</th>
                    <th className="py-2 text-right font-medium">Last</th>
                    <th className="py-2 text-right font-medium">1D</th>
                    <th className="py-2 text-right font-medium">{range}</th>
                    <th className="py-2 text-right font-medium">Vol</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/50">
                  {market.indices.map((item) => {
                    const isFocused = focusedSymbol === item.symbol;
                    const isIncluded = activeSymbols.includes(item.symbol);
                    const synthetic = isSyntheticMarketRow(item);
                    return (
                      <tr
                        key={item.symbol}
                        onClick={() => handleFocusSymbol(item.symbol)}
                        className={cn(
                          "cursor-pointer transition-colors",
                          isFocused
                            ? "bg-primary/[0.06]"
                            : "hover:bg-muted/50",
                          !isIncluded && "opacity-60",
                        )}
                      >
                        <td className="py-2.5 pr-2">
                          <div className="flex items-center gap-2">
                            <span
                              className="h-2 w-2 rounded-full shrink-0"
                              style={{ backgroundColor: item.color }}
                              aria-hidden="true"
                            />
                            <div className="min-w-0">
                              <div className="font-mono font-semibold text-foreground leading-tight">
                                {item.symbol}
                              </div>
                              <div className="truncate text-[11px] text-muted-foreground max-w-[112px]">
                                {item.name}
                              </div>
                              {synthetic && (
                                // The row is the app's own synthetic series: the
                                // numbers blank and the cell says why.
                                <div className="text-[10px] uppercase tracking-wide text-muted-foreground">
                                  {UNAVAILABLE_TEXT}
                                </div>
                              )}
                            </div>
                          </div>
                        </td>
                        <td className="py-2.5 text-right font-mono tabular-nums text-foreground">
                          {liveText(item, formatPrice(item.last, item.unit, item.symbol))}
                        </td>
                        <td
                          className={cn(
                            "py-2.5 text-right font-mono tabular-nums",
                            synthetic
                              ? "text-muted-foreground"
                              : item.change_1d_pct >= 0
                                ? "text-success"
                                : "text-danger",
                          )}
                        >
                          {liveText(item, formatSignedPct(item.change_1d_pct, 1))}
                        </td>
                        <td
                          className={cn(
                            "py-2.5 text-right font-mono tabular-nums font-medium",
                            synthetic
                              ? "text-muted-foreground"
                              : item.change_period_pct >= 0
                                ? "text-success"
                                : "text-danger",
                          )}
                        >
                          {liveText(item, formatSignedPct(item.change_period_pct, 1))}
                        </td>
                        <td className="py-2.5 text-right font-mono tabular-nums text-muted-foreground">
                          {liveText(item, `${item.ann_vol_pct.toFixed(1)}%`)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            ) : null}
          </div>

          {/* Live Yahoo Finance Global / NSE Ticker Lookup */}
          <div className="mt-3 border-t border-border/60 pt-3 space-y-2">
            <form onSubmit={handleLookupQuote} className="flex items-center gap-1.5">
              <div className="relative flex-1 min-w-0">
                <Search
                  className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground"
                  aria-hidden="true"
                />
                <input
                  type="text"
                  aria-label="Market ticker lookup"
                  value={quoteInput}
                  onChange={(e) => setQuoteInput(e.target.value)}
                  placeholder="Ticker (RELIANCE, TCS, NIFTY, AAPL, GC=F)"
                  className="w-full rounded-md border border-border bg-background pl-8 pr-2.5 py-1.5 font-mono text-[11px] focus:border-primary focus:outline-none"
                />
              </div>
              <button
                type="submit"
                disabled={quoteLoading || !quoteInput.trim()}
                className="rounded-md border border-border bg-background px-2.5 py-1.5 text-[11px] font-medium text-foreground hover:bg-muted disabled:opacity-50 whitespace-nowrap shrink-0"
              >
                {quoteLoading ? "…" : "Lookup"}
              </button>
            </form>

            {quoteError && <p className="text-[11px] text-danger">{quoteError}</p>}

            {quoteResult && (
              <div className="flex items-center justify-between gap-2 border-t border-border/40 pt-2 text-xs">
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5">
                    <span className="font-mono font-semibold text-foreground">
                      {toDisplaySymbol(quoteResult.symbol)}
                    </span>
                    <span className="text-[10px] text-muted-foreground">
                      {provenanceLabel(quoteResult.source)}
                    </span>
                  </div>
                  <div className="font-mono text-[11px] tabular-nums text-muted-foreground">
                    {liveText(quoteResult, formatPrice(quoteResult.last, quoteResult.unit, quoteResult.symbol))}{" "}
                    <span
                      className={
                        quoteResult.change_1d_pct == null || isSyntheticMarketRow(quoteResult)
                          ? "text-muted-foreground"
                          : quoteResult.change_1d_pct >= 0
                            ? "text-success"
                            : "text-danger"
                      }
                    >
                      ({liveText(quoteResult, formatSignedPct(quoteResult.change_1d_pct, 2))} 1D)
                    </span>{" "}
                    · 3M {liveText(quoteResult, formatSignedPct(quoteResult.change_period_pct, 1))} · Vol{" "}
                    {liveText(quoteResult, `${quoteResult.ann_vol_pct.toFixed(1)}%`)}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setFocusedSymbol(quoteResult.symbol)}
                  className="rounded border border-primary/40 bg-primary/10 px-2 py-1 text-[11px] font-medium text-primary hover:bg-primary/15 whitespace-nowrap shrink-0"
                >
                  Focus News
                </button>
              </div>
            )}
          </div>
        </div>
      </section>

      {/* Row 3: Sector Rotation & Volatility Regime */}
      <section aria-label="Sector rotation and volatility regime" className="grid grid-cols-1 gap-4 lg:grid-cols-12 items-stretch">
        {/* Sector Performance Horizontal Bar Chart */}
        <div className="flex flex-col rounded-lg border border-border/70 bg-card p-4 lg:col-span-7">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-foreground">
                {isGlobalView ? "Global Sector Performance (US ETFs)" : "NSE Sector Performance"}
              </h2>
              <p className="mt-0.5 text-xs text-muted-foreground">
                {isGlobalView
                  ? `Global SPDR sector ETFs ranked by ${sectorMetric === "period" ? `${range} return` : "5-day momentum"}`
                  : `Nifty sectoral indices ranked by ${sectorMetric === "period" ? `${range} return` : "5-day momentum"}`}
              </p>
            </div>
            <div
              role="group"
              aria-label="Sector timeframe"
              className="inline-flex items-center rounded-md border border-border/70 bg-background p-0.5"
            >
              <button
                type="button"
                onClick={() => setSectorMetric("period")}
                aria-pressed={sectorMetric === "period"}
                className={cn(
                  "rounded px-2 py-0.5 text-xs font-medium transition-colors whitespace-nowrap shrink-0",
                  sectorMetric === "period"
                    ? "bg-card text-foreground shadow-sm"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                {range} Return
              </button>
              <button
                type="button"
                onClick={() => setSectorMetric("5d")}
                aria-pressed={sectorMetric === "5d"}
                className={cn(
                  "rounded px-2 py-0.5 text-xs font-medium transition-colors whitespace-nowrap shrink-0",
                  sectorMetric === "5d"
                    ? "bg-card text-foreground shadow-sm"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                5D Momentum
              </button>
            </div>
          </div>

          <div className="mt-2 flex-1">
            {loading && !market ? (
              <div className="h-[256px] animate-pulse rounded bg-muted/40" />
            ) : market ? (
              <SectorPerformanceChart
                sectors={market.sectors}
                metric={sectorMetric}
                height={256}
              />
            ) : null}
          </div>

          {market && (
            <div className="mt-2 flex flex-wrap items-center gap-x-5 gap-y-1 border-t border-border/60 pt-3 text-xs text-muted-foreground">
              <span>
                Breadth{" "}
                <span className="font-mono tabular-nums font-medium text-foreground">
                  {market.breadth.advancers} / {market.breadth.total} advancing
                </span>
              </span>
              <span>
                Sector leader{" "}
                <span className="font-mono tabular-nums font-medium text-success">
                  {sectorExtremes.leader?.symbol ?? UNKNOWN_TEXT}{" "}
                  {formatSignedPct(sectorReturnPct(sectorExtremes.leader ?? null), 1)}
                </span>
              </span>
              <span>
                Sector laggard{" "}
                <span
                  className={cn(
                    "font-mono tabular-nums font-medium",
                    (sectorReturnPct(sectorExtremes.laggard ?? null) ?? 0) >= 0
                      ? "text-foreground"
                      : "text-danger",
                  )}
                >
                  {sectorExtremes.laggard?.symbol ?? UNKNOWN_TEXT}{" "}
                  {formatSignedPct(sectorReturnPct(sectorExtremes.laggard ?? null), 1)}
                </span>
              </span>
            </div>
          )}
        </div>

        {/* Rolling 20D Volatility Regime */}
        <div className="flex flex-col rounded-lg border border-border/70 bg-card p-4 lg:col-span-5">
          <div>
            <h2 className="text-sm font-semibold text-foreground">
              Realized Volatility Regime (20D)
            </h2>
            <p className="mt-0.5 text-xs text-muted-foreground">
              {isGlobalView
                ? "Annualized rolling volatility for S&P 500 and Nasdaq vs period median"
                : "Annualized rolling volatility for Nifty 50 and Bank Nifty vs period median"}
            </p>
          </div>

          <div className="mt-2 flex-1">
            {loading && !market ? (
              <div className="h-[256px] animate-pulse rounded bg-muted/40" />
            ) : market ? (
              <VolatilityRegimeChart
                dates={market.volatility_series.dates}
                niftyVol={market.volatility_series.nifty_vol_20d}
                bankNiftyVol={market.volatility_series.banknifty_vol_20d}
                medianVol={market.volatility_series.median_vol ?? 0}
                primaryLabel={market.volatility_series.primary_label}
                secondaryLabel={market.volatility_series.secondary_label}
                height={256}
              />
            ) : null}
          </div>

          {market && (
            <div className="mt-2 grid grid-cols-3 gap-3 border-t border-border/60 pt-3 text-xs">
              <div>
                <div className="text-[11px] text-muted-foreground">Avg Benchmark Vol</div>
                <div className="mt-0.5 font-mono tabular-nums font-semibold text-foreground">
                  {market.breadth.avg_vol_pct === null ? "—" : `${market.breadth.avg_vol_pct.toFixed(1)}%`}
                </div>
              </div>
              <div>
                <div className="text-[11px] text-muted-foreground">
                  {isGlobalView ? "S&P 500 Median Vol" : "Nifty 50 Median Vol"}
                </div>
                <div className="mt-0.5 font-mono tabular-nums font-semibold text-foreground">
                  {market.volatility_series.median_vol === null ? "—" : `${market.volatility_series.median_vol.toFixed(1)}%`}
                </div>
              </div>
              <div>
                <div className="text-[11px] text-muted-foreground">Market Regime</div>
                <div
                  className={cn(
                    "mt-0.5 font-semibold",
                    market.breadth.regime === "Risk-On"
                      ? "text-success"
                      : market.breadth.regime === "Defensive"
                        ? "text-danger"
                        : "text-foreground",
                  )}
                >
                  {market.breadth.regime ?? "—"}
                </div>
              </div>
            </div>
          )}
        </div>
      </section>

      {/* Row 3.5: Pre-Market Macro Prep (Crude Oil & DXY 30-Day Volatility History) */}
      <section aria-label="Pre-Market Macro Prep" className="rounded-lg border border-border/70 bg-card p-4 space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-2 border-b border-border/60 pb-3">
          <div>
            <h2 className="text-sm font-semibold text-foreground">
              Pre-Market Macro Prep
            </h2>
            <p className="mt-0.5 text-xs text-muted-foreground">
              Track 30-day Crude Oil &amp; US Dollar Index volatility alongside Indian macro benchmarks before NSE market open
            </p>
          </div>
          <Link
            to="/intraday-edge"
            className="inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline underline-offset-2 whitespace-nowrap shrink-0"
          >
            <span>Open Intraday Routine</span>
            <ArrowUpRight className="h-3.5 w-3.5" aria-hidden="true" />
          </Link>
        </div>

        <VolatilityTrendChart days={30} />
      </section>

      {/* Row 3.75: Global Market News (Indian Outlets & Major Global Wires) */}
      <GlobalMarketNewsSection onFocusSymbol={handleFocusSymbol} />

      {/* Row 4: Workspace Integration — Recent Backtests & Portfolio Snapshot */}
      <section aria-label="Workspace overview" className="grid grid-cols-1 gap-4 lg:grid-cols-12 items-stretch">
        {/* Recent Backtest Runs */}
        <div className="flex flex-col rounded-lg border border-border/70 bg-card p-4 lg:col-span-7">
          <div className="flex items-center justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-foreground">Recent Backtest Runs</h2>
              <p className="mt-0.5 text-xs text-muted-foreground">
                Latest strategy evaluations from your workspace
              </p>
            </div>
            <Link
              to="/reports"
              className="inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline underline-offset-2 whitespace-nowrap shrink-0"
            >
              <span>All reports</span>
              <ArrowUpRight className="h-3.5 w-3.5" aria-hidden="true" />
            </Link>
          </div>

          <div className="mt-3 flex-1 overflow-x-auto">
            {runs.length === 0 ? (
              <div className="flex h-36 flex-col items-center justify-center text-center text-xs text-muted-foreground">
                <p>No completed backtests yet.</p>
                <Link to="/agent" className="mt-2 font-medium text-primary hover:underline">
                  Launch a strategy backtest in Research Assistant
                </Link>
              </div>
            ) : (
              <table className="w-full border-collapse text-xs">
                <thead>
                  <tr className="border-b border-border/70 text-[11px] text-muted-foreground">
                    <th className="py-2 text-left font-medium">Strategy</th>
                    <th className="py-2 text-left font-medium">Universe</th>
                    <th className="py-2 text-right font-medium">Return</th>
                    <th className="py-2 text-right font-medium">Sharpe</th>
                    <th className="py-2 text-right font-medium">Date</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border/50">
                  {runs.map((run) => {
                    const retNum = typeof run.total_return === "number" ? run.total_return : null;
                    const universe = run.codes && run.codes.length > 0 ? run.codes.slice(0, 3).join(", ") : "—";
                    return (
                      <tr key={run.run_id} className="hover:bg-muted/40 transition-colors">
                        <td className="py-2.5 pr-3 max-w-[260px]">
                          <Link
                            to={`/runs/${encodeURIComponent(run.run_id)}`}
                            className="block truncate font-medium text-foreground hover:text-primary"
                            title={run.prompt || run.run_id}
                          >
                            {run.prompt || run.run_id}
                          </Link>
                        </td>
                        <td className="py-2.5 pr-3 font-mono text-[11px] text-muted-foreground whitespace-nowrap">
                          {universe}
                        </td>
                        <td
                          className={cn(
                            "py-2.5 text-right font-mono tabular-nums font-medium whitespace-nowrap",
                            retNum === null
                              ? "text-muted-foreground"
                              : retNum >= 0
                                ? "text-success"
                                : "text-danger",
                          )}
                        >
                          {formatRunReturn(run.total_return)}
                        </td>
                        <td className="py-2.5 text-right font-mono tabular-nums text-foreground whitespace-nowrap">
                          {typeof run.sharpe === "number" ? run.sharpe.toFixed(2) : "—"}
                        </td>
                        <td className="py-2.5 text-right font-mono tabular-nums text-muted-foreground whitespace-nowrap">
                          {formatShortDate(run.created_at)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>
        </div>

        {/* Portfolio Summary + Quick Workspace Tools */}
        <div className="flex flex-col justify-between rounded-lg border border-border/70 bg-card p-4 lg:col-span-5">
          <div>
            <div className="flex items-center justify-between gap-2">
              <div>
                <h2 className="text-sm font-semibold text-foreground">Portfolio Snapshot</h2>
                <p className="mt-0.5 text-xs text-muted-foreground">
                  Live holdings and F&amp;O positions through the TradeX gateway
                </p>
              </div>
              <Link
                to="/portfolio"
                className="inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline underline-offset-2 whitespace-nowrap shrink-0"
              >
                <span>Open</span>
                <ArrowUpRight className="h-3.5 w-3.5" aria-hidden="true" />
              </Link>
            </div>

            {portfolio && !portfolioDegraded ? (
              <div className="mt-3">
                <div className="flex items-baseline justify-between gap-3 border-b border-border/60 pb-3">
                  <div>
                    <div className="text-[11px] text-muted-foreground">Total Equity (INR)</div>
                    <div className="mt-0.5 text-2xl font-semibold tracking-tight font-mono tabular-nums text-foreground">
                      {formatInr(portfolio.totals.inr, 0)}
                    </div>
                    <div className="mt-0.5 text-[11px] font-mono tabular-nums text-muted-foreground">
                      {portfolio.positions.length} positions · {(portfolio.accounts || []).length} brokers
                    </div>
                  </div>
                  <div className="text-right font-mono tabular-nums">
                    {totalUnrealizedPnl !== null ? (
                      <>
                        <div className="text-[11px] text-muted-foreground font-sans">
                          Unrealized P&amp;L
                        </div>
                        <div
                          className={cn(
                            "mt-0.5 text-sm font-semibold",
                            totalUnrealizedPnl >= 0 ? "text-success" : "text-danger",
                          )}
                        >
                          {totalUnrealizedPnl >= 0 ? "+" : "-"}
                          {formatInr(Math.abs(totalUnrealizedPnl), 0)}
                        </div>
                      </>
                    ) : (
                      <div className="text-xs text-muted-foreground">
                        {portfolio.positions.length} positions
                      </div>
                    )}
                  </div>
                </div>

                {topHoldings.length > 0 && (
                  <div className="mt-3 space-y-2.5">
                    {topHoldings.map((holding) => (
                      <div key={holding.symbol} className="space-y-1">
                        <div className="flex items-center justify-between text-xs font-mono tabular-nums">
                          <span className="font-semibold text-foreground">{holding.symbol}</span>
                          <span className="text-muted-foreground">
                            {formatInr(holding.valueInr, 0)}{" "}
                            <span className="text-foreground font-medium">
                              ({holding.weightPct.toFixed(1)}%)
                            </span>
                          </span>
                        </div>
                        <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
                          <div
                            className="h-full rounded-full bg-primary/75"
                            style={{ width: `${Math.min(100, Math.max(4, holding.weightPct))}%` }}
                          />
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            ) : (
              <div className="mt-4 py-6 text-center text-xs text-muted-foreground">
                {portfolioDegraded
                  ? "Broker portfolio unavailable — the gateway could not be read. Retry from the Portfolio page."
                  : "Portfolio snapshot unavailable. Check that the TradeX gateway is running."}
              </div>
            )}
          </div>

          <div className="mt-4 border-t border-border/60 pt-3">
            <div className="text-[11px] font-medium text-muted-foreground">Research Workbenches</div>
            <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1.5">
              {WORKSPACE_LINKS.map((item) => (
                <Link
                  key={item.to}
                  to={item.to}
                  className="inline-flex items-center gap-0.5 text-xs font-medium text-foreground hover:text-primary transition-colors whitespace-nowrap"
                >
                  <span>{item.label}</span>
                  <ArrowUpRight className="h-3 w-3 text-muted-foreground" aria-hidden="true" />
                </Link>
              ))}
            </div>
          </div>
        </div>
      </section>
        </div>

        {sentimentOpen && (
          <MarketSentimentSidebar
            focusedSymbol={focusedSymbol}
            benchmarkSymbols={benchmarkSymbols}
            onSelectBenchmark={handleFocusSymbol}
            onClearFocusedSymbol={() => setFocusedSymbol(null)}
            onClose={() => setSentimentOpen(false)}
          />
        )}
      </div>
    </div>
  );
}

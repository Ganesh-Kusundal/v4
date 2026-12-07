import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CandlestickChart as CandlestickIcon, Database, RefreshCw, Wifi, X } from "lucide-react";
import { CandlestickChart } from "@/components/charts/CandlestickChart";
import { useLiveQuotes } from "@/hooks/useLiveQuotes";
import { useSmartPolling } from "@/hooks/useSmartPolling";
import type { PriceBar } from "@/lib/api";
import { formatInr } from "@/lib/intradayEdge";
import { cn } from "@/lib/utils";

type ChartInterval = "5m" | "15m" | "1d";
type IntradayRange = "1D" | "3D" | "5D" | "1M";
type DailyRange = "1M" | "3M" | "6M" | "1Y";

interface CandlesResponse {
  symbol: string;
  range: string;
  interval: string;
  source: string;
  bars: PriceBar[];
}

interface IntradayChartSidecarProps {
  symbol: string | null;
  onClose: () => void;
  liveEnabled?: boolean;
}

const IST_OFFSET_MS = 5.5 * 3600 * 1000;

function normalizeCleanSymbol(raw: string): string {
  return raw
    .trim()
    .toUpperCase()
    .replace(/^(NSE:|BSE:|IDX:)/, "")
    .replace(/\.(NS|BO)$/i, "");
}

function getIstBucketTime(tsRaw: number | undefined, interval: ChartInterval): string | null {
  if (interval === "1d") return null;
  const bucketMins = interval === "15m" ? 15 : 5;
  const rawMs = tsRaw && Number.isFinite(tsRaw) ? (tsRaw < 10_000_000_000 ? tsRaw * 1000 : tsRaw) : Date.now();
  const ist = new Date(rawMs + IST_OFFSET_MS);
  const day = ist.getUTCDay();
  if (day === 0 || day === 6) return null;
  const hh = ist.getUTCHours();
  const mm = ist.getUTCMinutes();
  const mins = hh * 60 + mm;
  if (mins < 9 * 60 + 15 || mins > 15 * 60 + 30) return null;

  const flooredMm = Math.floor(mm / bucketMins) * bucketMins;
  const y = ist.getUTCFullYear();
  const m = String(ist.getUTCMonth() + 1).padStart(2, "0");
  const d = String(ist.getUTCDate()).padStart(2, "0");
  return `${y}-${m}-${d} ${String(hh).padStart(2, "0")}:${String(flooredMm).padStart(2, "0")}`;
}

function sourceLabel(source: string): { label: string; tone: string } {
  switch (source) {
    case "gateway+datalake":
      return { label: "Live + Datalake", tone: "border-success/40 bg-success/10 text-success" };
    case "gateway":
      return { label: "Broker Live", tone: "border-success/40 bg-success/10 text-success" };
    case "datalake":
      return { label: "Parquet Datalake", tone: "border-primary/40 bg-primary/10 text-primary" };
    default:
      return { label: "Unavailable", tone: "border-border bg-muted/40 text-muted-foreground" };
  }
}

export function IntradayChartSidecar({
  symbol,
  onClose,
  liveEnabled = true,
}: IntradayChartSidecarProps) {
  const cleanSymbol = useMemo(() => (symbol ? normalizeCleanSymbol(symbol) : null), [symbol]);
  const [interval, setInterval] = useState<ChartInterval>("5m");
  const [intradayRange, setIntradayRange] = useState<IntradayRange>("5D");
  const [dailyRange, setDailyRange] = useState<DailyRange>("3M");
  const [bars, setBars] = useState<PriceBar[]>([]);
  const [source, setSource] = useState<string>("unavailable");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [lastFetchedAt, setLastFetchedAt] = useState<string | null>(null);
  const reqIdRef = useRef(0);

  const activeRange = interval === "1d" ? dailyRange : intradayRange;

  const fetchCandles = useCallback(async (opts: { background?: boolean } = {}) => {
    if (!cleanSymbol) return;
    const reqId = ++reqIdRef.current;
    if (!opts.background) setLoading(true);
    setError(null);
    try {
      const qs = new URLSearchParams({
        symbol: cleanSymbol,
        interval,
        range: activeRange,
      });
      const res = await fetch(`/api/market/candles?${qs.toString()}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const payload = (await res.json()) as CandlesResponse;
      if (reqId !== reqIdRef.current) return;
      setBars(Array.isArray(payload.bars) ? payload.bars : []);
      setSource(payload.source || "unavailable");
      setLastFetchedAt(
        new Date().toLocaleTimeString("en-IN", {
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
          hour12: false,
          timeZone: "Asia/Kolkata",
        }),
      );
    } catch (err) {
      if (reqId !== reqIdRef.current) return;
      if (!opts.background) {
        setError(err instanceof Error ? err.message : "Failed to fetch 5m candles");
      }
    } finally {
      if (reqId === reqIdRef.current && !opts.background) setLoading(false);
    }
  }, [cleanSymbol, interval, activeRange]);

  useEffect(() => {
    if (!cleanSymbol) {
      setBars([]);
      setError(null);
      return;
    }
    void fetchCandles();
  }, [cleanSymbol, fetchCandles]);

  // Poll completed 5m bars every 60s when open
  useSmartPolling(
    () => fetchCandles({ background: true }),
    60_000,
    { enabled: Boolean(cleanSymbol) && liveEnabled },
  );

  // Close on Escape
  useEffect(() => {
    if (!cleanSymbol) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [cleanSymbol, onClose]);

  const wsInstruments = useMemo(
    () => (cleanSymbol ? [`NSE:${cleanSymbol}`] : []),
    [cleanSymbol],
  );
  const { quotes: liveQuotes, status: wsStatus } = useLiveQuotes(wsInstruments, {
    enabled: Boolean(cleanSymbol) && liveEnabled,
  });

  const liveQuote = cleanSymbol ? liveQuotes[`NSE:${cleanSymbol}`] : undefined;

  // Merge live tick updates onto the forming 5m / 15m candle
  const mergedBars = useMemo<PriceBar[]>(() => {
    if (!cleanSymbol || !liveQuote || liveQuote.ltp <= 0 || interval === "1d") {
      return bars;
    }
    const bucket = getIstBucketTime(liveQuote.ts, interval);
    if (!bucket) return bars;

    const ltp = liveQuote.ltp;
    if (bars.length === 0) {
      return [{ time: bucket, open: ltp, high: ltp, low: ltp, close: ltp, volume: 0 }];
    }

    const last = bars[bars.length - 1];
    if (last.time === bucket) {
      const nextLast: PriceBar = {
        ...last,
        high: Math.max(last.high, ltp),
        low: Math.min(last.low, ltp),
        close: ltp,
      };
      return [...bars.slice(0, -1), nextLast];
    }

    if (bucket > last.time) {
      return [
        ...bars,
        { time: bucket, open: ltp, high: ltp, low: ltp, close: ltp, volume: 0 },
      ];
    }

    return bars;
  }, [bars, cleanSymbol, interval, liveQuote]);

  if (!cleanSymbol) return null;

  const latestBar = mergedBars[mergedBars.length - 1];
  const displayPrice = liveQuote?.ltp ?? latestBar?.close;
  const changePct = liveQuote?.changePct;
  const provenance = sourceLabel(source);

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end"
      role="dialog"
      aria-modal="true"
      aria-label={`${cleanSymbol} ${interval} candlestick chart`}
    >
      {/* Backdrop */}
      <div
        className="fixed inset-0 bg-black/45 backdrop-blur-[1px]"
        onClick={onClose}
        aria-hidden="true"
      />

      {/* Right-Hand Sidecar Drawer */}
      <aside className="relative z-10 flex h-full w-full max-w-2xl flex-col border-l border-border bg-background shadow-2xl">
        {/* Header */}
        <header className="flex flex-wrap items-center justify-between gap-3 border-b border-border/70 px-4 py-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <CandlestickIcon className="h-4 w-4 text-primary shrink-0" aria-hidden="true" />
              <h2 className="font-mono text-base font-bold text-foreground">{cleanSymbol}</h2>
              <span className="rounded border border-border/70 bg-muted/40 px-1.5 py-0.5 font-mono text-[10px] font-medium text-muted-foreground">
                NSE · {interval.toUpperCase()}
              </span>
              {typeof displayPrice === "number" && displayPrice > 0 && (
                <span className="font-mono text-sm font-semibold tabular-nums text-foreground">
                  {formatInr(displayPrice, 2)}
                </span>
              )}
              {typeof changePct === "number" && Number.isFinite(changePct) && (
                <span
                  className={cn(
                    "font-mono text-xs font-semibold tabular-nums",
                    changePct >= 0 ? "text-success" : "text-danger",
                  )}
                >
                  {changePct >= 0 ? "+" : ""}
                  {changePct.toFixed(2)}%
                </span>
              )}
            </div>

            <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
              <span className={cn("inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[10px]", provenance.tone)}>
                <Database className="h-2.5 w-2.5" aria-hidden="true" />
                <span>{provenance.label}</span>
              </span>
              <span
                className={cn(
                  "inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[10px]",
                  wsStatus === "live"
                    ? "border-success/40 bg-success/10 text-success"
                    : "border-border/70 bg-card text-muted-foreground",
                )}
              >
                <Wifi className="h-2.5 w-2.5" aria-hidden="true" />
                <span>{wsStatus === "live" ? "Live WS" : wsStatus === "connecting" ? "Connecting WS" : "60s Poll"}</span>
              </span>
              <span className="font-mono tabular-nums">
                {mergedBars.length} bars
                {latestBar ? ` · Last ${latestBar.time}` : ""}
                {lastFetchedAt ? ` · Synced ${lastFetchedAt} IST` : ""}
              </span>
            </div>
          </div>

          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => void fetchCandles()}
              disabled={loading}
              aria-label="Refresh candlestick data"
              className="inline-flex items-center gap-1 rounded-md border border-border bg-card px-2 py-1 text-xs font-medium text-foreground transition-colors hover:bg-muted disabled:opacity-50"
            >
              <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} aria-hidden="true" />
              <span>Refresh</span>
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close chart sidecar"
              className="inline-flex items-center justify-center rounded-md border border-border bg-card p-1.5 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
            >
              <X className="h-4 w-4" aria-hidden="true" />
            </button>
          </div>
        </header>

        {/* Timeframe & Range Toolbar */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border/60 bg-muted/20 px-4 py-2">
          <div className="flex items-center gap-1.5">
            <span className="text-[11px] font-medium text-muted-foreground">Candle:</span>
            {(["5m", "15m", "1d"] as const).map((tf) => (
              <button
                key={tf}
                type="button"
                onClick={() => setInterval(tf)}
                aria-pressed={interval === tf}
                className={cn(
                  "rounded px-2 py-0.5 font-mono text-xs transition-colors",
                  interval === tf
                    ? "bg-primary text-primary-foreground font-semibold"
                    : "border border-border/70 bg-card text-muted-foreground hover:text-foreground",
                )}
              >
                {tf === "1d" ? "1D" : tf}
              </button>
            ))}
          </div>

          <div className="flex items-center gap-1.5">
            <span className="text-[11px] font-medium text-muted-foreground">History:</span>
            {interval === "1d"
              ? (["1M", "3M", "6M", "1Y"] as const).map((r) => (
                  <button
                    key={r}
                    type="button"
                    onClick={() => setDailyRange(r)}
                    aria-pressed={dailyRange === r}
                    className={cn(
                      "rounded px-2 py-0.5 font-mono text-xs transition-colors",
                      dailyRange === r
                        ? "bg-primary/15 text-primary font-semibold border border-primary/40"
                        : "border border-border/70 bg-card text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {r}
                  </button>
                ))
              : (["1D", "3D", "5D", "1M"] as const).map((r) => (
                  <button
                    key={r}
                    type="button"
                    onClick={() => setIntradayRange(r)}
                    aria-pressed={intradayRange === r}
                    className={cn(
                      "rounded px-2 py-0.5 font-mono text-xs transition-colors",
                      intradayRange === r
                        ? "bg-primary/15 text-primary font-semibold border border-primary/40"
                        : "border border-border/70 bg-card text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {r}
                  </button>
                ))}
          </div>
        </div>

        {/* Chart Area */}
        <div className="flex-1 overflow-y-auto p-4">
          {loading && mergedBars.length === 0 ? (
            <div className="flex h-[480px] items-center justify-center rounded-lg border border-border/60 bg-card/40 text-xs text-muted-foreground">
              <RefreshCw className="mr-2 h-4 w-4 animate-spin text-primary" aria-hidden="true" />
              Loading {interval} historical &amp; live bars for {cleanSymbol}…
            </div>
          ) : error && mergedBars.length === 0 ? (
            <div className="flex h-[480px] flex-col items-center justify-center gap-2 rounded-lg border border-danger/40 bg-danger/5 p-6 text-center">
              <p className="text-sm font-medium text-foreground">Unable to load chart for {cleanSymbol}</p>
              <p className="text-xs text-muted-foreground">{error}</p>
              <button
                type="button"
                onClick={() => void fetchCandles()}
                className="mt-2 rounded-md border border-border bg-card px-3 py-1 text-xs font-medium text-foreground hover:bg-muted"
              >
                Retry
              </button>
            </div>
          ) : mergedBars.length === 0 ? (
            <div className="flex h-[480px] flex-col items-center justify-center gap-2 rounded-lg border border-border/60 bg-card/40 p-6 text-center">
              <p className="text-sm font-medium text-foreground">No {interval} candle data available for {cleanSymbol}</p>
              <p className="text-xs text-muted-foreground">
                Neither broker history nor the local DuckDB datalake returned bars for this range.
              </p>
            </div>
          ) : (
            <div className="rounded-lg border border-border/70 bg-card p-3">
              <CandlestickChart
                data={mergedBars}
                height={520}
                hideRangeSelector={interval !== "1d"}
              />
            </div>
          )}
        </div>
      </aside>
    </div>
  );
}

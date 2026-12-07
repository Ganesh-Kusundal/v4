import { useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  ExternalLink,
  Minus,
  Newspaper,
  RefreshCw,
  TrendingDown,
  TrendingUp,
  X,
} from "lucide-react";
import {
  api,
  type MarketSentimentResponse,
  type NewsTopic,
  type SentimentLabel,
} from "@/lib/api";
import { cn } from "@/lib/utils";

interface MarketSentimentSidebarProps {
  focusedSymbol: string | null;
  benchmarkSymbols: string[];
  onSelectBenchmark?: (symbol: string) => void;
  onClearFocusedSymbol?: () => void;
  onClose?: () => void;
}

const TOPICS: Array<{ id: NewsTopic; label: string }> = [
  { id: "all", label: "All" },
  { id: "equities", label: "Equities" },
  { id: "macro", label: "Macro" },
  { id: "crypto", label: "Crypto" },
  { id: "commodities", label: "Commodities" },
];

function isSafeExternalUrl(raw: string): boolean {
  try {
    const parsed = new URL(raw);
    return parsed.protocol === "https:" || parsed.protocol === "http:";
  } catch {
    return false;
  }
}

/** `null` means the feed did not say when: say so instead of guessing "Just now". */
function formatRelativeTime(iso: string | null): string {
  if (!iso) return "—";
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return "—";
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 60) return "Just now";
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  const days = Math.floor(hrs / 24);
  if (days < 7) return `${days}d ago`;
  return iso.slice(5, 10);
}

function sentimentTone(sentiment: SentimentLabel) {
  if (sentiment === "bullish") {
    return { label: "Bullish", className: "text-success" };
  }
  if (sentiment === "bearish") {
    return { label: "Bearish", className: "text-danger" };
  }
  return { label: "Neutral", className: "text-muted-foreground" };
}

export function MarketSentimentSidebar({
  focusedSymbol,
  benchmarkSymbols,
  onSelectBenchmark,
  onClearFocusedSymbol,
  onClose,
}: MarketSentimentSidebarProps) {
  const [topic, setTopic] = useState<NewsTopic>("all");
  const [sentimentFilter, setSentimentFilter] = useState<"all" | SentimentLabel>("all");
  const [data, setData] = useState<MarketSentimentResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);

  const benchmarkSet = useMemo(() => new Set(benchmarkSymbols), [benchmarkSymbols]);

  useEffect(() => {
    const controller = new AbortController();
    const isManualRefresh = refreshTick > 0;
    if (!data) {
      setLoading(true);
    } else {
      setRefreshing(true);
    }
    setError(null);

    api
      .getMarketSentiment(
        {
          symbol: focusedSymbol,
          topic: focusedSymbol ? "all" : topic,
          refresh: isManualRefresh,
        },
        controller.signal,
      )
      .then((res) => {
        if (controller.signal.aborted) return;
        setData(res);
        setLoading(false);
        setRefreshing(false);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setError(err instanceof Error ? err.message : "Unable to load financial headlines");
        setLoading(false);
        setRefreshing(false);
      });

    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusedSymbol, topic, refreshTick]);

  const visibleHeadlines = useMemo(() => {
    if (!data) return [];
    if (sentimentFilter === "all") return data.headlines;
    return data.headlines.filter((item) => item.sentiment === sentimentFilter);
  }, [data, sentimentFilter]);

  const summary = data?.summary;
  const isPositive = (summary?.score ?? 0) >= 8;
  const isNegative = (summary?.score ?? 0) <= -8;

  return (
    <aside
      aria-label="Market Sentiment"
      className="flex flex-col rounded-lg border border-border/70 bg-card xl:sticky xl:top-5 xl:max-h-[calc(100vh-2.5rem)]"
    >
      {/* Header */}
      <div className="flex items-start justify-between gap-2 border-b border-border/70 px-4 py-3.5">
        <div className="min-w-0">
          <div className="flex items-center gap-1.5">
            <Newspaper className="h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
            <h2 className="text-sm font-semibold text-foreground">Market Sentiment</h2>
          </div>
          <p className="mt-0.5 text-[11px] text-muted-foreground font-mono tabular-nums">
            {data ? (
              <>
                <span>{data.provider}</span>
                <span className="mx-1.5 text-border">·</span>
                <span>{data.summary.total_count} headlines</span>
              </>
            ) : (
              <span>Fetching live Indian &amp; global financial news…</span>
            )}
          </p>
        </div>

        <div className="flex items-center gap-1 shrink-0">
          <button
            type="button"
            onClick={() => setRefreshTick((n) => n + 1)}
            disabled={refreshing}
            aria-label="Refresh financial headlines"
            title="Refresh headlines"
            className="rounded p-1.5 text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
          >
            <RefreshCw className={cn("h-3.5 w-3.5", refreshing && "animate-spin")} aria-hidden="true" />
          </button>
          {onClose && (
            <button
              type="button"
              onClick={onClose}
              aria-label="Hide Market Sentiment sidebar"
              title="Hide sidebar"
              className="rounded p-1.5 text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
            >
              <X className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          )}
        </div>
      </div>

      {/* Aggregate Sentiment Meter */}
      <div className="border-b border-border/70 px-4 py-3.5">
        {loading && !summary ? (
          <div className="space-y-2.5 animate-pulse">
            <div className="h-6 w-32 rounded bg-muted" />
            <div className="h-2 w-full rounded-full bg-muted" />
            <div className="h-3 w-48 rounded bg-muted" />
          </div>
        ) : summary ? (
          <>
            <div className="flex items-baseline justify-between gap-2">
              <div className="flex items-center gap-1.5">
                {isPositive ? (
                  <TrendingUp className="h-4 w-4 text-success shrink-0" aria-hidden="true" />
                ) : isNegative ? (
                  <TrendingDown className="h-4 w-4 text-danger shrink-0" aria-hidden="true" />
                ) : (
                  <Minus className="h-4 w-4 text-muted-foreground shrink-0" aria-hidden="true" />
                )}
                <span
                  className={cn(
                    "text-base font-semibold tracking-tight",
                    isPositive
                      ? "text-success"
                      : isNegative
                        ? "text-danger"
                        : "text-foreground",
                  )}
                >
                  {summary.label}
                </span>
              </div>
              <div className="font-mono tabular-nums text-xs text-muted-foreground">
                Score{" "}
                <span
                  className={cn(
                    "font-semibold",
                    summary.score > 0
                      ? "text-success"
                      : summary.score < 0
                        ? "text-danger"
                        : "text-foreground",
                  )}
                >
                  {summary.score > 0 ? `+${summary.score}` : summary.score}
                </span>
              </div>
            </div>

            {/* Proportional 3-Segment Sentiment Bar */}
            <div
              className="mt-2.5 flex h-2 w-full overflow-hidden rounded-full bg-muted"
              role="img"
              aria-label={`Sentiment split: ${summary.bullish_pct}% bullish, ${summary.neutral_pct}% neutral, ${summary.bearish_pct}% bearish`}
            >
              {summary.bullish_pct > 0 && (
                <div
                  className="h-full bg-success transition-all duration-300"
                  style={{ width: `${summary.bullish_pct}%` }}
                />
              )}
              {summary.neutral_pct > 0 && (
                <div
                  className="h-full bg-muted-foreground/35 transition-all duration-300"
                  style={{ width: `${summary.neutral_pct}%` }}
                />
              )}
              {summary.bearish_pct > 0 && (
                <div
                  className="h-full bg-danger transition-all duration-300"
                  style={{ width: `${summary.bearish_pct}%` }}
                />
              )}
            </div>

            {/* Interactive Sentiment Tone Filter Counts */}
            <div className="mt-2.5 flex items-center justify-between gap-2 text-[11px] font-mono tabular-nums">
              <button
                type="button"
                onClick={() =>
                  setSentimentFilter((prev) => (prev === "bullish" ? "all" : "bullish"))
                }
                aria-pressed={sentimentFilter === "bullish"}
                className={cn(
                  "rounded px-1 py-0.5 transition-colors hover:bg-muted/60",
                  sentimentFilter === "bullish"
                    ? "bg-success/10 text-success font-semibold"
                    : "text-muted-foreground",
                )}
              >
                <span className="text-success font-medium">Bull</span> {summary.bullish_count}
              </button>
              <button
                type="button"
                onClick={() =>
                  setSentimentFilter((prev) => (prev === "neutral" ? "all" : "neutral"))
                }
                aria-pressed={sentimentFilter === "neutral"}
                className={cn(
                  "rounded px-1 py-0.5 transition-colors hover:bg-muted/60",
                  sentimentFilter === "neutral"
                    ? "bg-muted text-foreground font-semibold"
                    : "text-muted-foreground",
                )}
              >
                <span>Neutral</span> {summary.neutral_count}
              </button>
              <button
                type="button"
                onClick={() =>
                  setSentimentFilter((prev) => (prev === "bearish" ? "all" : "bearish"))
                }
                aria-pressed={sentimentFilter === "bearish"}
                className={cn(
                  "rounded px-1 py-0.5 transition-colors hover:bg-muted/60",
                  sentimentFilter === "bearish"
                    ? "bg-danger/10 text-danger font-semibold"
                    : "text-muted-foreground",
                )}
              >
                <span className="text-danger font-medium">Bear</span> {summary.bearish_count}
              </button>
            </div>
          </>
        ) : null}
      </div>

      {/* Topic or Active Benchmark Context Bar */}
      <div className="border-b border-border/70 px-4 py-2.5">
        {focusedSymbol ? (
          <div className="flex items-center justify-between gap-2 text-xs">
            <span className="text-muted-foreground">
              Context for{" "}
              <span className="font-mono font-semibold text-foreground">{focusedSymbol}</span>
            </span>
            {onClearFocusedSymbol && (
              <button
                type="button"
                onClick={onClearFocusedSymbol}
                className="text-xs font-medium text-primary hover:underline underline-offset-2 whitespace-nowrap shrink-0"
              >
                All market
              </button>
            )}
          </div>
        ) : (
          <div
            role="group"
            aria-label="Filter headlines by topic"
            className="flex items-center gap-1 overflow-x-auto"
          >
            {TOPICS.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => {
                  setTopic(item.id);
                  setSentimentFilter("all");
                }}
                aria-pressed={topic === item.id}
                className={cn(
                  "rounded px-2 py-1 text-[11px] font-medium transition-colors whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
                  topic === item.id
                    ? "bg-primary/10 text-primary"
                    : "text-muted-foreground hover:bg-muted/60 hover:text-foreground",
                )}
              >
                {item.label}
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Headlines Feed */}
      <div className="flex-1 overflow-y-auto px-4">
        {error ? (
          <div className="flex flex-col items-center justify-center py-10 text-center text-xs text-muted-foreground">
            <AlertCircle className="h-5 w-5 text-danger" aria-hidden="true" />
            <p className="mt-2 text-foreground">{error}</p>
            <button
              type="button"
              onClick={() => setRefreshTick((n) => n + 1)}
              className="mt-3 rounded-md border border-border bg-background px-3 py-1 text-xs font-medium text-foreground hover:bg-muted"
            >
              Retry
            </button>
          </div>
        ) : loading && !data ? (
          <div className="divide-y divide-border/50">
            {Array.from({ length: 6 }).map((_, idx) => (
              <div key={idx} className="space-y-2 py-3.5 animate-pulse">
                <div className="h-3 w-36 rounded bg-muted" />
                <div className="h-4 w-full rounded bg-muted" />
                <div className="h-4 w-4/5 rounded bg-muted/70" />
              </div>
            ))}
          </div>
        ) : visibleHeadlines.length === 0 ? (
          <div className="py-10 text-center text-xs text-muted-foreground">
            {/* A refusal says which source failed; the backend already named it
                ("Yahoo is unavailable" for a `YH:` feed) rather than blaming a
                broker for a feed no broker serves. */}
            <p>{data?.note ?? "No headlines match the current filter."}</p>
            {sentimentFilter !== "all" && (
              <button
                type="button"
                onClick={() => setSentimentFilter("all")}
                className="mt-2 font-medium text-primary hover:underline"
              >
                Show all sentiment tones
              </button>
            )}
          </div>
        ) : (
          <ul className="divide-y divide-border/60">
            {visibleHeadlines.map((item) => {
              const tone = sentimentTone(item.sentiment);
              const safeHref = isSafeExternalUrl(item.url) ? item.url : null;

              return (
                <li key={item.id} className="py-3">
                  <div className="flex items-center justify-between gap-2 text-[11px]">
                    <div className="flex min-w-0 items-center gap-1.5 truncate">
                      <span className={cn("font-medium shrink-0", tone.className)}>
                        {tone.label}
                      </span>
                      <span className="text-border" aria-hidden="true">
                        ·
                      </span>
                      <span className="truncate text-muted-foreground">{item.publisher}</span>
                    </div>
                    <time
                      // No stamp means no `dateTime` attribute at all: `dateTime=""`
                      // still claims the element carries a moment.
                      {...(item.published_at ? { dateTime: item.published_at } : {})}
                      className="shrink-0 font-mono tabular-nums text-[10px] text-muted-foreground"
                    >
                      {formatRelativeTime(item.published_at)}
                    </time>
                  </div>

                  {safeHref ? (
                    <a
                      href={safeHref}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="group mt-1 flex items-start justify-between gap-2 text-[13px] font-medium leading-snug text-foreground transition-colors hover:text-primary"
                    >
                      <span className="line-clamp-2">{item.title}</span>
                      <ExternalLink
                        className="mt-0.5 h-3.5 w-3.5 shrink-0 text-muted-foreground/50 opacity-0 transition-opacity group-hover:opacity-100"
                        aria-hidden="true"
                      />
                    </a>
                  ) : (
                    <p className="mt-1 line-clamp-2 text-[13px] font-medium leading-snug text-foreground">
                      {item.title}
                    </p>
                  )}

                  {item.related_tickers.length > 0 && (
                    <div className="mt-1.5 flex flex-wrap items-center gap-x-2.5 gap-y-1 font-mono text-[10px] text-muted-foreground">
                      {item.related_tickers.map((ticker) => {
                        const isBenchmark = benchmarkSet.has(ticker);
                        if (isBenchmark && onSelectBenchmark) {
                          return (
                            <button
                              key={ticker}
                              type="button"
                              onClick={() => onSelectBenchmark(ticker)}
                              title={`Highlight ${ticker} on performance chart`}
                              className={cn(
                                "transition-colors hover:text-primary hover:underline underline-offset-2",
                                focusedSymbol === ticker && "font-semibold text-primary",
                              )}
                            >
                              {ticker}
                            </button>
                          );
                        }
                        return <span key={ticker}>{ticker}</span>;
                      })}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </aside>
  );
}

import { useEffect, useMemo, useState } from "react";
import { AlertCircle, ExternalLink, Globe, RefreshCw } from "lucide-react";
import {
  api,
  type GlobalMarketNewsItem,
  type GlobalMarketNewsResponse,
  type NewsRegion,
  type NewsTopic,
  type SentimentLabel,
} from "@/lib/api";
import { cn } from "@/lib/utils";

interface GlobalMarketNewsSectionProps {
  onFocusSymbol?: (symbol: string) => void;
  onLogHeadline?: (item: GlobalMarketNewsItem) => void;
  compact?: boolean;
}

const REGIONS: Array<{ id: NewsRegion; label: string }> = [
  { id: "all", label: "All Wires" },
  { id: "india", label: "India Outlets" },
  { id: "global", label: "Global Outlets" },
];

const TOPICS: Array<{ id: NewsTopic; label: string }> = [
  { id: "all", label: "All Topics" },
  { id: "macro", label: "Macro" },
  { id: "equities", label: "Equities" },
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

function sentimentDisplay(sentiment: SentimentLabel) {
  if (sentiment === "bullish") return { label: "Bullish", className: "text-success" };
  if (sentiment === "bearish") return { label: "Bearish", className: "text-danger" };
  return { label: "Neutral", className: "text-muted-foreground" };
}

function NewsFeedRow({
  item,
  onFocusSymbol,
  onLogHeadline,
}: {
  item: GlobalMarketNewsItem;
  onFocusSymbol?: (symbol: string) => void;
  onLogHeadline?: (item: GlobalMarketNewsItem) => void;
}) {
  const safeHref = isSafeExternalUrl(item.url) ? item.url : null;
  const tone = sentimentDisplay(item.sentiment);

  return (
    <article className="py-2.5 first:pt-1 last:pb-1">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] font-mono tabular-nums text-muted-foreground">
          <span className="font-sans font-medium text-foreground">{item.publisher}</span>
          <span aria-hidden="true">·</span>
          <span>{item.region === "india" ? "India" : "Global"}</span>
          <span aria-hidden="true">·</span>
          <span>{formatRelativeTime(item.published_at)}</span>
          <span aria-hidden="true">·</span>
          <span className={cn("font-sans font-medium", tone.className)}>{tone.label}</span>
          {item.related_tickers.length > 0 && onFocusSymbol && (
            <>
              <span aria-hidden="true">·</span>
              <button
                type="button"
                onClick={() => onFocusSymbol(item.related_tickers[0])}
                className="font-mono text-[10px] text-primary hover:underline underline-offset-2 whitespace-nowrap shrink-0"
              >
                {item.related_tickers[0]}
              </button>
            </>
          )}
        </div>

        {onLogHeadline && (
          <button
            type="button"
            onClick={() => onLogHeadline(item)}
            className="text-[11px] font-medium text-primary hover:underline underline-offset-2 whitespace-nowrap shrink-0"
          >
            + Log
          </button>
        )}
      </div>

      {safeHref ? (
        <a
          href={safeHref}
          target="_blank"
          rel="noopener noreferrer"
          className="group mt-1 flex items-start justify-between gap-2 text-xs font-medium leading-snug text-foreground hover:text-primary transition-colors"
        >
          <span className="line-clamp-2">{item.title}</span>
          <ExternalLink
            className="mt-0.5 h-3 w-3 shrink-0 text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100"
            aria-hidden="true"
          />
        </a>
      ) : (
        <p className="mt-1 line-clamp-2 text-xs font-medium leading-snug text-foreground">
          {item.title}
        </p>
      )}
    </article>
  );
}

export function GlobalMarketNewsSection({
  onFocusSymbol,
  onLogHeadline,
  compact = false,
}: GlobalMarketNewsSectionProps) {
  const [region, setRegion] = useState<NewsRegion>("all");
  const [topic, setTopic] = useState<NewsTopic>("all");
  const [data, setData] = useState<GlobalMarketNewsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const isManual = refreshTick > 0;
    if (!data) {
      setLoading(true);
    } else {
      setRefreshing(true);
    }
    setError(null);

    api
      .getGlobalMarketNews({ region, topic, refresh: isManual }, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        setData(res);
        setLoading(false);
        setRefreshing(false);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setError(err instanceof Error ? err.message : "Failed to load global market news");
        setLoading(false);
        setRefreshing(false);
      });

    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [region, topic, refreshTick]);

  const indiaHeadlines = useMemo(
    () => (data ? data.headlines.filter((h) => h.region === "india").slice(0, 7) : []),
    [data],
  );
  const globalHeadlines = useMemo(
    () => (data ? data.headlines.filter((h) => h.region === "global").slice(0, 7) : []),
    [data],
  );

  const summary = data?.summary;
  const macroToneClass =
    summary && summary.score >= 8
      ? "text-success"
      : summary && summary.score <= -8
        ? "text-danger"
        : "text-foreground";

  const Wrapper = compact ? "div" : "section";

  return (
    <Wrapper
      aria-label="Global Market News"
      className={cn(
        compact
          ? "border-t border-border/60 pt-3.5 space-y-2.5"
          : "rounded-lg border border-border/70 bg-card p-4 space-y-3",
      )}
    >
      {/* Header & Controls */}
      <div className="flex flex-col gap-3 border-b border-border/60 pb-3 lg:flex-row lg:items-center lg:justify-between">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <Globe className="h-4 w-4 text-primary shrink-0" aria-hidden="true" />
            <h2 className={cn("font-semibold text-foreground", compact ? "text-xs" : "text-sm")}>
              Global Market News
            </h2>
            {summary && (
              <span className="text-xs text-muted-foreground font-mono tabular-nums">
                · Tone:{" "}
                <strong className={cn("font-sans font-semibold", macroToneClass)}>
                  {summary.label}
                </strong>{" "}
                ({summary.bullish_count} bullish / {summary.bearish_count} bearish)
              </span>
            )}
          </div>
          {!compact && (
            <p className="mt-0.5 text-xs text-muted-foreground">
              {data && data.providers.length > 0
                ? `Real-time headlines from ${data.providers.slice(0, 5).join(", ")}${
                    data.providers.length > 5 ? ` +${data.providers.length - 5} more` : ""
                  } for pre-market macro analysis`
                : "Real-time headlines from Indian financial outlets and major global wires for pre-market macro analysis"}
            </p>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Region Switch */}
          <div
            role="group"
            aria-label="News region filter"
            className="inline-flex items-center rounded-md border border-border/70 bg-background p-0.5"
          >
            {REGIONS.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => setRegion(item.id)}
                aria-pressed={region === item.id}
                className={cn(
                  "rounded px-2 py-1 text-[11px] font-medium transition-colors whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
                  region === item.id
                    ? "bg-card text-foreground shadow-sm"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                {item.label}
              </button>
            ))}
          </div>

          {/* Topic Filter (full view) */}
          {!compact && (
            <div
              role="group"
              aria-label="News topic filter"
              className="inline-flex items-center rounded-md border border-border/70 bg-background p-0.5"
            >
              {TOPICS.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  onClick={() => setTopic(item.id)}
                  aria-pressed={topic === item.id}
                  className={cn(
                    "rounded px-2 py-1 text-xs font-medium transition-colors whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40",
                    topic === item.id
                      ? "bg-card text-foreground shadow-sm"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  {item.label}
                </button>
              ))}
            </div>
          )}

          <button
            type="button"
            onClick={() => setRefreshTick((n) => n + 1)}
            disabled={refreshing || loading}
            aria-label="Refresh global market news"
            className="inline-flex items-center gap-1.5 rounded-md border border-border/70 bg-background px-2.5 py-1 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground disabled:opacity-50 whitespace-nowrap shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40"
          >
            <RefreshCw
              className={cn("h-3.5 w-3.5", (refreshing || loading) && "animate-spin")}
              aria-hidden="true"
            />
            <span>Refresh</span>
          </button>
        </div>
      </div>

      {/* Content */}
      {error ? (
        <div className="flex flex-wrap items-center justify-between gap-2 py-4 text-xs">
          <span className="flex items-center gap-2 text-danger">
            <AlertCircle className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{error}</span>
          </span>
          <button
            type="button"
            onClick={() => setRefreshTick((n) => n + 1)}
            className="rounded border border-border bg-background px-2.5 py-1 text-xs font-medium text-foreground hover:bg-muted whitespace-nowrap shrink-0"
          >
            Retry
          </button>
        </div>
      ) : loading && !data ? (
        <div className={cn("grid grid-cols-1 gap-4", !compact && "lg:grid-cols-2 lg:gap-6")}>
          {Array.from({ length: compact ? 1 : 2 }).map((_, col) => (
            <div key={col} className="space-y-3">
              {Array.from({ length: compact ? 3 : 4 }).map((__, row) => (
                <div key={row} className="h-12 animate-pulse rounded bg-muted/40" />
              ))}
            </div>
          ))}
        </div>
      ) : !data || data.headlines.length === 0 ? (
        <p className="py-6 text-center text-xs text-muted-foreground">
          No live market headlines available for this filter right now. Click Refresh to poll outlets again.
        </p>
      ) : compact ? (
        <div className="divide-y divide-border/50">
          {data.headlines.slice(0, 5).map((item) => (
            <NewsFeedRow
              key={item.id}
              item={item}
              onFocusSymbol={onFocusSymbol}
              onLogHeadline={onLogHeadline}
            />
          ))}
        </div>
      ) : region === "all" ? (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          {/* Indian Financial Outlets */}
          <div className="min-w-0">
            <div className="mb-2 flex items-baseline justify-between gap-2 border-b border-border/50 pb-1.5">
              <h3 className="text-xs font-semibold text-foreground">
                Indian Financial Outlets
              </h3>
              <span className="font-mono text-[11px] tabular-nums text-muted-foreground">
                {indiaHeadlines.length} stories · Economic Times, Mint, Moneycontrol
              </span>
            </div>
            {indiaHeadlines.length === 0 ? (
              <p className="py-4 text-xs text-muted-foreground">
                No Indian outlet headlines matched this topic filter.
              </p>
            ) : (
              <div className="divide-y divide-border/50">
                {indiaHeadlines.map((item) => (
                  <NewsFeedRow
                    key={item.id}
                    item={item}
                    onFocusSymbol={onFocusSymbol}
                    onLogHeadline={onLogHeadline}
                  />
                ))}
              </div>
            )}
          </div>

          {/* Major Global Outlets */}
          <div className="min-w-0 lg:border-l lg:border-border/60 lg:pl-6">
            <div className="mb-2 flex items-baseline justify-between gap-2 border-b border-border/50 pb-1.5">
              <h3 className="text-xs font-semibold text-foreground">
                Major Global Outlets
              </h3>
              <span className="font-mono text-[11px] tabular-nums text-muted-foreground">
                {globalHeadlines.length} stories · CNBC, MarketWatch, BBC, Yahoo
              </span>
            </div>
            {globalHeadlines.length === 0 ? (
              <p className="py-4 text-xs text-muted-foreground">
                No global outlet headlines matched this topic filter.
              </p>
            ) : (
              <div className="divide-y divide-border/50">
                {globalHeadlines.map((item) => (
                  <NewsFeedRow
                    key={item.id}
                    item={item}
                    onFocusSymbol={onFocusSymbol}
                    onLogHeadline={onLogHeadline}
                  />
                ))}
              </div>
            )}
          </div>
        </div>
      ) : (
        <div className="divide-y divide-border/50">
          {data.headlines.slice(0, 12).map((item) => (
            <NewsFeedRow
              key={item.id}
              item={item}
              onFocusSymbol={onFocusSymbol}
              onLogHeadline={onLogHeadline}
            />
          ))}
        </div>
      )}
    </Wrapper>
  );
}

import { useMemo, useState } from "react";
import {
  Activity,
  ArrowUpRight,
  CandlestickChart as CandlestickIcon,
  Check,
  Filter,
  Flame,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  TrendingDown,
  TrendingUp,
} from "lucide-react";
import { GlobalMarketNewsSection } from "@/components/dashboard/GlobalMarketNewsSection";
import type { LiveTickQuote } from "@/hooks/useLiveQuotes";
import {
  formatIndianNumber,
  formatInr,
  type IndianMarketHeatmapResponse,
  type IndianScreenerItem,
  type IndianScreenerResponse,
  type IntradayMarketBreadthSnapshot,
} from "@/lib/intradayEdge";
import { cn } from "@/lib/utils";
import { toDisplaySymbol } from "../../../shared/symbols.ts";

interface LiveDeskViewProps {
  screener: IndianScreenerResponse | null;
  screenerLoading: boolean;
  screenerError: string | null;
  onRefreshScreener: () => void;
  heatmap: IndianMarketHeatmapResponse | null;
  heatmapBenchmarks: IndianMarketHeatmapResponse["benchmarks"] | null;
  syncingHeatmap: boolean;
  onSyncHeatmap: () => void;
  marketBreadth: IntradayMarketBreadthSnapshot | null;
  liveQuotes: Record<string, LiveTickQuote>;
  watchlistSymbols: Set<string>;
  pinnedBusySymbol: string | null;
  watchlistCount: number;
  maxWatchlistCap: number;
  onQuickWatchlist: (item: IndianScreenerItem) => void;
  onOpenChart: (symbol: string) => void;
  onOpenWatchlist: () => void;
}

type DeskQuickFilter =
  | "ALL"
  | "QUALIFIED"
  | "Top Gainers"
  | "Top Losers"
  | "Volume Shockers"
  | "Gap-Up / Gap-Down"
  | "52W High / Low";

type SectorRow = IndianMarketHeatmapResponse["sectors"][number];

interface QualifiedSetup {
  item: IndianScreenerItem;
  cleanSymbol: string;
  direction: "LONG" | "SHORT";
  score: number;
  criteria: {
    liquidity: boolean;
    volatility: boolean;
    move: boolean;
    volume: boolean;
    alignment: boolean;
  };
  sectorStatus: "Strong" | "Mixed" | "Weak" | null;
  effectiveVolumeRatio: number;
  stopLoss: number;
  target: number;
}

const SECTOR_KEYWORDS: Record<string, string[]> = {
  banking: ["bank", "financial"],
  it: ["it ", "it services", "software", "tech"],
  pharma: ["pharma", "health"],
  auto: ["auto"],
  fmcg: ["fmcg", "consumer", "staples"],
  metals: ["metal", "mining", "steel"],
  energy: ["energy", "power", "oil", "telecom", "infra"],
  realty: ["realty", "real estate"],
};

function signedPct(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;
}

function resolveSectorForItem(
  cleanSymbol: string,
  itemSector: string,
  sectors: SectorRow[],
): SectorRow | null {
  for (const sec of sectors) {
    if (sec.liquidPeers.some((p) => toDisplaySymbol(p) === cleanSymbol)) {
      return sec;
    }
  }
  const lower = itemSector.trim().toLowerCase();
  if (!lower) return null;
  for (const sec of sectors) {
    const secKey = sec.sector.trim().toLowerCase();
    if (lower.includes(secKey)) return sec;
    const hints = SECTOR_KEYWORDS[secKey];
    if (hints?.some((h) => lower.includes(h))) return sec;
  }
  return null;
}

function matchesHeatmapSector(
  cleanSymbol: string,
  itemSector: string,
  selectedSector: SectorRow,
): boolean {
  if (selectedSector.liquidPeers.some((p) => toDisplaySymbol(p) === cleanSymbol)) {
    return true;
  }
  const secKey = selectedSector.sector.trim().toLowerCase();
  const lower = itemSector.trim().toLowerCase();
  if (lower.includes(secKey)) return true;
  const hints = SECTOR_KEYWORDS[secKey];
  return Boolean(hints?.some((h) => lower.includes(h)));
}

/**
 * Evaluates every screener row on 5 deterministic intraday gates and overlays
 * real-time WebSocket tick updates so setups stay live without manual clicks.
 */
function scoreScreenerItem(
  rawItem: IndianScreenerItem,
  liveQuotes: Record<string, LiveTickQuote>,
  sectors: SectorRow[],
): QualifiedSetup {
  const cleanSymbol = toDisplaySymbol(rawItem.symbol);
  const tick = liveQuotes[`NSE:${cleanSymbol}`] ?? liveQuotes[cleanSymbol];
  const lastPrice =
    tick && tick.ltp > 0 ? Number(tick.ltp.toFixed(2)) : rawItem.lastPrice;
  const dayChangePct =
    tick && tick.changePct !== undefined && Number.isFinite(tick.changePct)
      ? Number(tick.changePct.toFixed(2))
      : rawItem.dayChangePct;

  const item: IndianScreenerItem =
    tick && tick.ltp > 0
      ? {
          ...rawItem,
          symbol: cleanSymbol,
          yahooSymbol: cleanSymbol,
          lastPrice,
          formattedPrice: formatInr(lastPrice, 2),
          dayChangePct,
          volume: tick.volume ?? undefined,
        } as IndianScreenerItem
      : {
          ...rawItem,
          symbol: cleanSymbol,
          yahooSymbol: cleanSymbol,
        };

  const matchedSector = resolveSectorForItem(cleanSymbol, item.sector, sectors);
  const sectorStatus = matchedSector?.status ?? null;
  const effectiveVolumeRatio = Number(
    (item.paceRatio ?? item.volumeRatio ?? 0).toFixed(2),
  );
  const direction: "LONG" | "SHORT" = dayChangePct >= 0 ? "LONG" : "SHORT";

  const criteria = {
    liquidity: item.avgDailyVolume >= 500_000 && lastPrice >= 100,
    volatility: item.atrPctOfPrice >= 1.2 && item.atrPctOfPrice <= 5.5,
    move: Math.abs(dayChangePct) >= 1.0 || Math.abs(item.gapPct) >= 0.8,
    volume: effectiveVolumeRatio >= 1.3,
    alignment:
      (direction === "LONG" && sectorStatus === "Strong") ||
      (direction === "SHORT" && sectorStatus === "Weak") ||
      item.near52WeekExtreme,
  };

  const score =
    (criteria.liquidity ? 1 : 0) +
    (criteria.volatility ? 1 : 0) +
    (criteria.move ? 1 : 0) +
    (criteria.volume ? 1 : 0) +
    (criteria.alignment ? 1 : 0);

  const atrStep = Math.max(0.5, item.atr14 || lastPrice * 0.015);
  const stopLoss = Number(
    (direction === "LONG"
      ? Math.max(0.5, lastPrice - atrStep)
      : lastPrice + atrStep
    ).toFixed(2),
  );
  const target = Number(
    (direction === "LONG"
      ? lastPrice + atrStep * 2
      : Math.max(0.5, lastPrice - atrStep * 2)
    ).toFixed(2),
  );

  return {
    item,
    cleanSymbol,
    direction,
    score,
    criteria,
    sectorStatus,
    effectiveVolumeRatio,
    stopLoss,
    target,
  };
}

function classifyRegime(
  niftyChg: number | null | undefined,
  breadth: IntradayMarketBreadthSnapshot | null,
): {
  label: string;
  cue: string;
  toneClass: string;
} {
  const chg = niftyChg ?? 0;
  const ad = breadth?.adRatio ?? null;
  if ((chg >= 0.3 && (ad ?? 1) >= 1.15) || (ad !== null && ad >= 1.35)) {
    return {
      label: "Risk-On · Long Bias",
      cue: "Broad NSE participation — prioritize breakout longs in Strong sectors.",
      toneClass: "border-success/40 bg-success/10 text-success",
    };
  }
  if ((chg <= -0.3 && (ad ?? 1) <= 0.85) || (ad !== null && ad <= 0.7)) {
    return {
      label: "Risk-Off · Short Bias",
      cue: "Negative breadth — favor breakdown shorts in Weak sectors or stay selective.",
      toneClass: "border-danger/40 bg-danger/10 text-danger",
    };
  }
  return {
    label: "Selective · Two-Way",
    cue: "Mixed index flow — focus strictly on 4+/5 stocks with relative volume.",
    toneClass: "border-warning/40 bg-warning/10 text-warning",
  };
}

export function LiveDeskView({
  screener,
  screenerLoading,
  screenerError,
  onRefreshScreener,
  heatmap,
  heatmapBenchmarks,
  syncingHeatmap,
  onSyncHeatmap,
  marketBreadth,
  liveQuotes,
  watchlistSymbols,
  pinnedBusySymbol,
  watchlistCount,
  maxWatchlistCap,
  onQuickWatchlist,
  onOpenChart,
  onOpenWatchlist,
}: LiveDeskViewProps) {
  const [searchQuery, setSearchQuery] = useState("");
  const [quickFilter, setQuickFilter] = useState<DeskQuickFilter>("ALL");
  const [selectedSectorName, setSelectedSectorName] = useState<string | null>(null);
  const [rowLimit, setRowLimit] = useState<25 | 50 | 100 | 500>(50);

  const sectors = heatmap?.sectors ?? [];
  const nifty = heatmapBenchmarks?.nifty50 ?? screener?.benchmarks?.nifty50 ?? null;
  const sensex = heatmapBenchmarks?.sensex ?? screener?.benchmarks?.sensex ?? null;

  const scoredAll = useMemo(() => {
    const raw = screener?.items ?? [];
    return raw
      .map((item) => scoreScreenerItem(item, liveQuotes, sectors))
      .sort((a, b) => {
        if (b.score !== a.score) return b.score - a.score;
        const absDiff = Math.abs(b.item.dayChangePct) - Math.abs(a.item.dayChangePct);
        if (Math.abs(absDiff) > 0.05) return absDiff;
        return b.effectiveVolumeRatio - a.effectiveVolumeRatio;
      });
  }, [screener?.items, liveQuotes, sectors]);

  const fiveOfFiveCount = useMemo(
    () => scoredAll.filter((s) => s.score === 5).length,
    [scoredAll],
  );
  const fourPlusCount = useMemo(
    () => scoredAll.filter((s) => s.score >= 4).length,
    [scoredAll],
  );

  const topSetups = useMemo(() => {
    const strongSetups = scoredAll.filter((s) => s.score >= 4);
    if (strongSetups.length >= 3) return strongSetups.slice(0, 6);
    return scoredAll.filter((s) => s.score >= 3).slice(0, 6);
  }, [scoredAll]);

  const selectedSector = useMemo(
    () => sectors.find((s) => s.sector === selectedSectorName) ?? null,
    [sectors, selectedSectorName],
  );

  const sectorLeader = useMemo(() => {
    const priced = sectors.filter((s) => s.changePct !== null);
    if (priced.length === 0) return { strongest: null as SectorRow | null, weakest: null as SectorRow | null };
    const sorted = [...priced].sort((a, b) => (b.changePct ?? 0) - (a.changePct ?? 0));
    return { strongest: sorted[0], weakest: sorted[sorted.length - 1] };
  }, [sectors]);

  const filteredRows = useMemo(() => {
    const q = searchQuery.trim().toUpperCase();
    return scoredAll.filter((entry) => {
      if (selectedSector && !matchesHeatmapSector(entry.cleanSymbol, entry.item.sector, selectedSector)) {
        return false;
      }
      if (quickFilter === "QUALIFIED" && entry.score < 4) return false;
      if (
        quickFilter !== "ALL" &&
        quickFilter !== "QUALIFIED" &&
        entry.item.bucket !== quickFilter
      ) {
        return false;
      }
      if (q) {
        return (
          entry.cleanSymbol.includes(q) ||
          entry.item.sector.toUpperCase().includes(q) ||
          entry.item.name.toUpperCase().includes(q)
        );
      }
      return true;
    });
  }, [scoredAll, selectedSector, quickFilter, searchQuery]);

  const visibleRows = filteredRows.slice(0, rowLimit);
  const regime = classifyRegime(nifty?.changePct ?? null, marketBreadth);

  const evaluatedCount = screener?.evaluatedSymbols ?? scoredAll.length;
  const universeTotal = screener?.universeCount ?? marketBreadth?.universeCount ?? 501;

  return (
    <div className="space-y-4">
      {/* Row 1: Automated Market Regime, Breadth, Setups & Sector Leaders */}
      <section className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <div className="rounded-lg border border-border/70 bg-card p-3.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
              Session Regime
            </span>
            <span
              className={cn(
                "rounded border px-2 py-0.5 text-[11px] font-semibold",
                regime.toneClass,
              )}
            >
              {regime.label}
            </span>
          </div>
          <div className="mt-2 flex flex-wrap items-baseline gap-x-3 gap-y-1 font-mono text-xs tabular-nums">
            <span>
              <strong className="text-foreground">NIFTY</strong>{" "}
              {nifty && nifty.last > 0 ? nifty.last.toLocaleString("en-IN", { maximumFractionDigits: 2 }) : "—"}{" "}
              <span
                className={
                  (nifty?.changePct ?? 0) >= 0 ? "text-success" : "text-danger"
                }
              >
                {signedPct(nifty?.changePct)}
              </span>
            </span>
            <span>
              <strong className="text-foreground">SENSEX</strong>{" "}
              {sensex && sensex.last > 0 ? sensex.last.toLocaleString("en-IN", { maximumFractionDigits: 2 }) : "—"}{" "}
              <span
                className={
                  (sensex?.changePct ?? 0) >= 0 ? "text-success" : "text-danger"
                }
              >
                {signedPct(sensex?.changePct)}
              </span>
            </span>
          </div>
          <p className="mt-1.5 text-[11px] leading-snug text-muted-foreground">{regime.cue}</p>
        </div>

        <div className="rounded-lg border border-border/70 bg-card p-3.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
              Nifty 500 Breadth
            </span>
            <span className="font-mono text-[11px] tabular-nums text-muted-foreground">
              A/D {marketBreadth?.adRatio !== null && marketBreadth?.adRatio !== undefined ? marketBreadth.adRatio.toFixed(2) : "—"}
            </span>
          </div>
          <div className="mt-2 flex items-baseline gap-3 font-mono text-sm font-semibold tabular-nums">
            <span className="text-success">
              {marketBreadth?.advances ?? 0} Adv
            </span>
            <span className="text-danger">
              {marketBreadth?.declines ?? 0} Dec
            </span>
            <span className="ml-auto text-xs text-foreground">
              {marketBreadth?.pctAboveSma20 != null
                ? `${marketBreadth.pctAboveSma20.toFixed(1)}% > 20-DMA`
                : "20-DMA —"}
            </span>
          </div>
          <p className="mt-1.5 font-mono text-[11px] text-muted-foreground">
            Lake As-Of: {marketBreadth?.as_of ?? "—"} · {marketBreadth?.evaluatedSymbols ?? evaluatedCount}/{universeTotal} stocks
          </p>
        </div>

        <div className="rounded-lg border border-border/70 bg-card p-3.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
              Auto-Qualified Funnel
            </span>
            <button
              type="button"
              onClick={onOpenWatchlist}
              className="font-mono text-[11px] font-medium text-primary hover:underline"
            >
              Watchlist {watchlistCount}/{maxWatchlistCap} →
            </button>
          </div>
          <div className="mt-2 flex items-baseline gap-3 font-mono tabular-nums">
            <span className="text-lg font-bold text-success">{fiveOfFiveCount}</span>
            <span className="text-xs text-muted-foreground">5/5 setups</span>
            <span className="ml-auto text-xs font-semibold text-foreground">
              {fourPlusCount} at 4+/5
            </span>
          </div>
          <p className="mt-1.5 font-mono text-[11px] text-muted-foreground">
            Scanned {evaluatedCount}/{universeTotal} NSE equities internally
          </p>
        </div>

        <div className="rounded-lg border border-border/70 bg-card p-3.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
              Sector Rotation
            </span>
            <span className="font-mono text-[11px] text-muted-foreground">
              {sectors.length} NSE indices
            </span>
          </div>
          <div className="mt-2 space-y-1 text-xs font-mono tabular-nums">
            <div className="flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1 text-success font-sans font-medium">
                <TrendingUp className="h-3.5 w-3.5" aria-hidden="true" />
                {sectorLeader.strongest?.sector ?? "—"}
              </span>
              <span className="text-success font-semibold">
                {signedPct(sectorLeader.strongest?.changePct)}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1 text-danger font-sans font-medium">
                <TrendingDown className="h-3.5 w-3.5" aria-hidden="true" />
                {sectorLeader.weakest?.sector ?? "—"}
              </span>
              <span className="text-danger font-semibold">
                {signedPct(sectorLeader.weakest?.changePct)}
              </span>
            </div>
          </div>
        </div>
      </section>

      {/* Row 2: Top Automated Trade Setups */}
      <section className="rounded-lg border border-border/70 bg-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border/60 pb-2.5">
          <div className="flex items-center gap-2">
            <Sparkles className="h-4 w-4 text-primary" aria-hidden="true" />
            <h2 className="text-sm font-semibold text-foreground">
              Top Qualified Setups
            </h2>
            <span className="rounded bg-primary/10 px-2 py-0.5 font-mono text-[10px] font-medium text-primary">
              Auto-Scored 5/5 · Liq · ATR · Move · Vol · Sector
            </span>
          </div>
          <button
            type="button"
            disabled={screenerLoading}
            onClick={onRefreshScreener}
            className="inline-flex items-center gap-1.5 rounded border border-border/70 bg-background px-2.5 py-1 text-[11px] font-medium text-muted-foreground transition-colors hover:text-foreground disabled:opacity-50"
          >
            <RefreshCw className={cn("h-3 w-3", screenerLoading && "animate-spin")} aria-hidden="true" />
            <span>{screenerLoading ? "Scanning…" : "Rescan 500"}</span>
          </button>
        </div>

        {screenerLoading && topSetups.length === 0 ? (
          <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
            {Array.from({ length: 3 }).map((_, idx) => (
              <div key={idx} className="h-32 animate-pulse rounded-md border border-border/60 bg-muted/30" />
            ))}
          </div>
        ) : screenerError && topSetups.length === 0 ? (
          <div className="mt-3 flex items-center justify-between rounded-md border border-danger/40 bg-danger/10 px-3 py-2 text-xs text-danger">
            <span>{screenerError}</span>
            <button
              type="button"
              onClick={onRefreshScreener}
              className="rounded border border-danger/40 bg-background px-2 py-0.5 text-[11px] font-medium text-foreground"
            >
              Retry
            </button>
          </div>
        ) : topSetups.length === 0 ? (
          <p className="py-5 text-center text-xs text-muted-foreground">
            No stocks meet 3+/5 intraday qualification criteria on the current scan. Check the full scanner below.
          </p>
        ) : (
          <div className="mt-3 grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
            {topSetups.map((setup) => {
              const inWatchlist = watchlistSymbols.has(setup.cleanSymbol);
              const busy = pinnedBusySymbol === setup.cleanSymbol;
              return (
                <div
                  key={setup.cleanSymbol}
                  className="flex flex-col justify-between rounded-md border border-border/70 bg-background/60 p-3 transition-colors hover:border-primary/40"
                >
                  <div>
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => onOpenChart(setup.cleanSymbol)}
                            className="font-mono text-sm font-bold text-foreground hover:text-primary hover:underline"
                          >
                            {setup.cleanSymbol}
                          </button>
                          <span
                            className={cn(
                              "rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold",
                              setup.direction === "LONG"
                                ? "bg-success/15 text-success"
                                : "bg-danger/15 text-danger",
                            )}
                          >
                            {setup.direction}
                          </span>
                          <span
                            className={cn(
                              "rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold",
                              setup.score === 5
                                ? "bg-primary/15 text-primary"
                                : "bg-muted text-foreground",
                            )}
                          >
                            {setup.score}/5
                          </span>
                        </div>
                        <p className="mt-0.5 truncate text-[11px] text-muted-foreground">
                          {setup.item.sector}
                          {setup.sectorStatus ? ` · ${setup.sectorStatus}` : ""}
                        </p>
                      </div>

                      <div className="text-right font-mono tabular-nums">
                        <div className="text-sm font-bold text-foreground">
                          {formatInr(setup.item.lastPrice, 2)}
                        </div>
                        <div
                          className={cn(
                            "text-[11px] font-semibold",
                            setup.item.dayChangePct >= 0 ? "text-success" : "text-danger",
                          )}
                        >
                          {signedPct(setup.item.dayChangePct)}
                        </div>
                      </div>
                    </div>

                    {/* Compact 5-point pass pills */}
                    <div className="mt-2 flex flex-wrap gap-1 font-mono text-[10px]">
                      {(
                        [
                          ["Liq", setup.criteria.liquidity],
                          ["ATR", setup.criteria.volatility],
                          ["Move", setup.criteria.move],
                          ["Vol", setup.criteria.volume],
                          ["Sec", setup.criteria.alignment],
                        ] as const
                      ).map(([tag, ok]) => (
                        <span
                          key={tag}
                          className={cn(
                            "rounded border px-1.5 py-0.5",
                            ok
                              ? "border-success/40 bg-success/10 text-success"
                              : "border-border/60 bg-muted/30 text-muted-foreground",
                          )}
                        >
                          {ok ? "✓" : "·"} {tag}
                        </span>
                      ))}
                    </div>

                    <div className="mt-2 grid grid-cols-3 gap-1.5 rounded bg-muted/30 px-2 py-1.5 font-mono text-[11px] tabular-nums">
                      <div>
                        <span className="block text-[9px] uppercase text-muted-foreground">Vol× / ATR</span>
                        <span className="font-semibold text-foreground">
                          {setup.effectiveVolumeRatio.toFixed(1)}× · {setup.item.atrPctOfPrice.toFixed(1)}%
                        </span>
                      </div>
                      <div>
                        <span className="block text-[9px] uppercase text-muted-foreground">ATR SL</span>
                        <span className="font-semibold text-danger">{formatInr(setup.stopLoss, 2)}</span>
                      </div>
                      <div>
                        <span className="block text-[9px] uppercase text-muted-foreground">2R Target</span>
                        <span className="font-semibold text-success">{formatInr(setup.target, 2)}</span>
                      </div>
                    </div>
                  </div>

                  <div className="mt-2.5 flex items-center justify-between gap-2">
                    <button
                      type="button"
                      onClick={() => onOpenChart(setup.cleanSymbol)}
                      className="inline-flex items-center gap-1 rounded border border-border/70 bg-card px-2 py-1 text-[11px] font-medium text-foreground hover:border-primary/50 hover:text-primary"
                    >
                      <CandlestickIcon className="h-3.5 w-3.5" aria-hidden="true" />
                      <span>5m Chart</span>
                    </button>

                    <button
                      type="button"
                      disabled={busy || inWatchlist}
                      onClick={() => onQuickWatchlist(setup.item)}
                      className={cn(
                        "inline-flex items-center gap-1 rounded px-2.5 py-1 text-[11px] font-semibold transition-colors",
                        inWatchlist
                          ? "bg-success/15 text-success"
                          : "bg-primary text-primary-foreground hover:bg-primary/90 disabled:opacity-50",
                      )}
                    >
                      {inWatchlist ? (
                        <>
                          <Check className="h-3.5 w-3.5" aria-hidden="true" />
                          <span>In Watchlist</span>
                        </>
                      ) : (
                        <>
                          <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                          <span>{busy ? "Adding…" : "Watchlist"}</span>
                        </>
                      )}
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Row 3: Live NSE Sector Heatmap */}
      <section className="rounded-lg border border-border/70 bg-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border/60 pb-2.5">
          <div className="flex items-center gap-2">
            <Flame className="h-4 w-4 text-primary" aria-hidden="true" />
            <h2 className="text-sm font-semibold text-foreground">NSE Sector Heatmap</h2>
            {selectedSector && (
              <button
                type="button"
                onClick={() => setSelectedSectorName(null)}
                className="rounded-full bg-primary/15 px-2 py-0.5 text-[11px] font-medium text-primary hover:bg-primary/25"
              >
                Filtering: {selectedSector.sector} ×
              </button>
            )}
          </div>
          <button
            type="button"
            disabled={syncingHeatmap}
            onClick={onSyncHeatmap}
            className="inline-flex items-center gap-1 rounded border border-border/70 bg-background px-2.5 py-1 text-[11px] font-medium text-muted-foreground hover:text-foreground disabled:opacity-50"
          >
            <RefreshCw className={cn("h-3 w-3", syncingHeatmap && "animate-spin")} aria-hidden="true" />
            <span>Sync Sectors</span>
          </button>
        </div>

        <div className="mt-3 grid grid-cols-2 gap-2.5 sm:grid-cols-4 xl:grid-cols-8">
          {sectors.map((sec) => {
            const selected = selectedSectorName === sec.sector;
            const chg = sec.changePct;
            return (
              <div
                key={sec.sector}
                className={cn(
                  "rounded-md border p-2.5 transition-colors",
                  selected
                    ? "border-primary bg-primary/10"
                    : "border-border/70 bg-background/60 hover:border-primary/40",
                )}
              >
                <button
                  type="button"
                  onClick={() =>
                    setSelectedSectorName((prev) => (prev === sec.sector ? null : sec.sector))
                  }
                  className="w-full text-left"
                >
                  <div className="flex items-center justify-between gap-1">
                    <span className="truncate text-xs font-semibold text-foreground">
                      {sec.sector}
                    </span>
                    <span
                      className={cn(
                        "rounded px-1 py-0.5 text-[9px] font-semibold",
                        sec.status === "Strong"
                          ? "bg-success/15 text-success"
                          : sec.status === "Weak"
                            ? "bg-danger/15 text-danger"
                            : "bg-muted text-muted-foreground",
                      )}
                    >
                      {sec.status}
                    </span>
                  </div>
                  <div className="mt-1 flex items-baseline justify-between gap-1 font-mono tabular-nums">
                    <span
                      className={cn(
                        "text-sm font-bold",
                        chg === null
                          ? "text-muted-foreground"
                          : chg >= 0
                            ? "text-success"
                            : "text-danger",
                      )}
                    >
                      {signedPct(chg)}
                    </span>
                    <span className="truncate text-[10px] text-muted-foreground">
                      {toDisplaySymbol(sec.indexSymbol)}
                    </span>
                  </div>
                </button>
                <div className="mt-2 flex flex-wrap gap-1">
                  {sec.liquidPeers.slice(0, 3).map((peer) => {
                    const cleanPeer = toDisplaySymbol(peer);
                    return (
                      <button
                        key={peer}
                        type="button"
                        onClick={() => onOpenChart(cleanPeer)}
                        title={`Open 5m chart for ${cleanPeer}`}
                        className="rounded border border-border/60 bg-card px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground hover:border-primary/50 hover:text-primary"
                      >
                        {cleanPeer}
                      </button>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      </section>

      {/* Row 4: Full Live Nifty 500 Scanner + Live Market Wire */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
        <section className="rounded-lg border border-border/70 bg-card p-4 xl:col-span-8">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border/60 pb-3">
            <div className="flex items-center gap-2">
              <Filter className="h-4 w-4 text-primary" aria-hidden="true" />
              <h2 className="text-sm font-semibold text-foreground">
                Nifty 500 Live Scanner
              </h2>
              <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
                Showing {visibleRows.length} of {filteredRows.length}
              </span>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <div className="relative">
                <Search className="pointer-events-none absolute left-2 top-1.5 h-3.5 w-3.5 text-muted-foreground" />
                <input
                  type="text"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="Search symbol or sector..."
                  className="h-7 rounded border border-border/70 bg-background pl-7 pr-2.5 text-xs text-foreground placeholder:text-muted-foreground focus:border-primary focus:outline-none"
                />
              </div>

              <select
                aria-label="Rows to display"
                value={rowLimit}
                onChange={(e) => setRowLimit(Number(e.target.value) as 25 | 50 | 100 | 500)}
                className="h-7 rounded border border-border/70 bg-background px-2 font-mono text-[11px] text-foreground"
              >
                <option value={25}>25 rows</option>
                <option value={50}>50 rows</option>
                <option value={100}>100 rows</option>
                <option value={500}>All ({filteredRows.length})</option>
              </select>
            </div>
          </div>

          {/* Quick Bucket Filter Bar */}
          <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
            {(
              [
                ["ALL", "All"],
                ["QUALIFIED", `Qualified 4+/5 (${fourPlusCount})`],
                ["Top Gainers", "Top Gainers"],
                ["Top Losers", "Top Losers"],
                ["Volume Shockers", "Volume Shockers"],
                ["Gap-Up / Gap-Down", "Gap"],
                ["52W High / Low", "52W"],
              ] as Array<[DeskQuickFilter, string]>
            ).map(([id, label]) => (
              <button
                key={id}
                type="button"
                onClick={() => setQuickFilter(id)}
                className={cn(
                  "rounded-md border px-2 py-1 text-[11px] font-medium transition-colors",
                  quickFilter === id
                    ? "border-primary/50 bg-primary/15 text-primary"
                    : "border-border/60 bg-background text-muted-foreground hover:text-foreground",
                )}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="mt-3 overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-border/70 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
                  <th className="py-2 pr-3">Symbol</th>
                  <th className="py-2 pr-3 text-right">LTP</th>
                  <th className="py-2 pr-3 text-right">Chg %</th>
                  <th className="py-2 pr-3 text-right">Gap %</th>
                  <th className="py-2 pr-3 text-right">Vol×</th>
                  <th className="py-2 pr-3 text-right">ATR %</th>
                  <th className="py-2 pr-3 text-right">Avg Vol</th>
                  <th className="py-2 pr-3 text-center">Gate</th>
                  <th className="py-2 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/50 font-mono tabular-nums">
                {visibleRows.length === 0 ? (
                  <tr>
                    <td colSpan={9} className="py-8 text-center font-sans text-xs text-muted-foreground">
                      {screenerLoading ? "Scanning Nifty 500 equities…" : "No matching NSE equities."}
                    </td>
                  </tr>
                ) : (
                  visibleRows.map((entry) => {
                    const { item, cleanSymbol, score, direction, effectiveVolumeRatio } = entry;
                    const inWatchlist = watchlistSymbols.has(cleanSymbol);
                    const busy = pinnedBusySymbol === cleanSymbol;
                    return (
                      <tr key={cleanSymbol} className="hover:bg-muted/30">
                        <td className="py-2 pr-3 font-sans">
                          <div className="flex items-center gap-1.5">
                            <button
                              type="button"
                              onClick={() => onOpenChart(cleanSymbol)}
                              className="inline-flex items-center gap-1 font-mono text-xs font-semibold text-foreground hover:text-primary hover:underline"
                            >
                              <span>{cleanSymbol}</span>
                              <ArrowUpRight className="h-3 w-3 opacity-50" aria-hidden="true" />
                            </button>
                            <span
                              className={cn(
                                "rounded px-1 text-[9px] font-mono font-semibold",
                                direction === "LONG"
                                  ? "bg-success/10 text-success"
                                  : "bg-danger/10 text-danger",
                              )}
                            >
                              {direction === "LONG" ? "L" : "S"}
                            </span>
                          </div>
                          <div className="truncate text-[10px] text-muted-foreground max-w-[160px]">
                            {item.sector}
                          </div>
                        </td>
                        <td className="py-2 pr-3 text-right font-semibold text-foreground">
                          {formatInr(item.lastPrice, 2)}
                        </td>
                        <td
                          className={cn(
                            "py-2 pr-3 text-right font-semibold",
                            item.dayChangePct >= 0 ? "text-success" : "text-danger",
                          )}
                        >
                          {signedPct(item.dayChangePct)}
                        </td>
                        <td
                          className={cn(
                            "py-2 pr-3 text-right",
                            item.gapPct >= 0 ? "text-success" : "text-danger",
                          )}
                        >
                          {signedPct(item.gapPct)}
                        </td>
                        <td
                          className={cn(
                            "py-2 pr-3 text-right",
                            effectiveVolumeRatio >= 1.5 ? "font-semibold text-primary" : "text-foreground",
                          )}
                        >
                          {effectiveVolumeRatio.toFixed(2)}×
                        </td>
                        <td className="py-2 pr-3 text-right text-foreground">
                          {item.atrPctOfPrice.toFixed(2)}%
                        </td>
                        <td className="py-2 pr-3 text-right text-muted-foreground">
                          {formatIndianNumber(item.avgDailyVolume)}
                        </td>
                        <td className="py-2 pr-3 text-center">
                          <span
                            className={cn(
                              "inline-block rounded px-1.5 py-0.5 text-[10px] font-semibold",
                              score >= 4
                                ? "bg-success/15 text-success"
                                : score === 3
                                  ? "bg-warning/15 text-warning"
                                  : "bg-muted text-muted-foreground",
                            )}
                          >
                            {score}/5
                          </span>
                        </td>
                        <td className="py-2 text-right font-sans">
                          <div className="inline-flex items-center gap-1">
                            <button
                              type="button"
                              onClick={() => onOpenChart(cleanSymbol)}
                              title={`Open 5m chart for ${cleanSymbol}`}
                              className="rounded border border-border/70 bg-background p-1 text-muted-foreground hover:border-primary/50 hover:text-primary"
                            >
                              <CandlestickIcon className="h-3.5 w-3.5" aria-hidden="true" />
                            </button>
                            <button
                              type="button"
                              disabled={busy || inWatchlist}
                              onClick={() => onQuickWatchlist(item)}
                              title={inWatchlist ? "In Watchlist" : `Add ${cleanSymbol} to Watchlist`}
                              className={cn(
                                "inline-flex items-center gap-0.5 rounded px-2 py-1 text-[10px] font-semibold",
                                inWatchlist
                                  ? "bg-success/15 text-success"
                                  : "border border-primary/40 bg-primary/10 text-primary hover:bg-primary hover:text-primary-foreground disabled:opacity-50",
                              )}
                            >
                              {inWatchlist ? (
                                <Check className="h-3 w-3" aria-hidden="true" />
                              ) : (
                                <Plus className="h-3 w-3" aria-hidden="true" />
                              )}
                              <span>{inWatchlist ? "Added" : "Add"}</span>
                            </button>
                          </div>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </section>

        <div className="xl:col-span-4">
          <div className="rounded-lg border border-border/70 bg-card p-4">
            <div className="mb-2 flex items-center gap-2 border-b border-border/60 pb-2">
              <Activity className="h-4 w-4 text-primary" aria-hidden="true" />
              <h2 className="text-sm font-semibold text-foreground">Live Market Catalysts</h2>
            </div>
            <GlobalMarketNewsSection compact onFocusSymbol={onOpenChart} />
          </div>
        </div>
      </div>
    </div>
  );
}

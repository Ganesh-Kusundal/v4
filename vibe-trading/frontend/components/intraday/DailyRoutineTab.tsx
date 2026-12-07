import { useState, type FormEvent } from "react";
import {
  ArrowRight,
  CandlestickChart as CandlestickIcon,
  CheckCircle2,
  Circle,
  Clock,
  Flame,
  Newspaper,
  Plus,
  RefreshCw,
  ShieldCheck,
  TrendingDown,
  TrendingUp,
} from "lucide-react";
import type {
  GiftNiftyBias,
  IndianMarketHeatmapResponse,
  IntradayComputedPayload,
  IntradayEdgeState,
  IntradayMarketBreadthSnapshot,
  MacroContext,
  NewsEventItem,
  RoutineProgress,
  SectorPerformance,
  TrendDirection,
} from "@/lib/intradayEdge";
import { VolatilityTrendChart } from "@/components/charts/VolatilityTrendChart";
import { GlobalMarketNewsSection } from "@/components/dashboard/GlobalMarketNewsSection";
import { cn } from "@/lib/utils";

interface DailyRoutineTabProps {
  state: IntradayEdgeState;
  computed: IntradayComputedPayload;
  heatmapBenchmarks?: IndianMarketHeatmapResponse["benchmarks"] | null;
  marketBreadth?: IntradayMarketBreadthSnapshot | null;
  syncingHeatmap?: boolean;
  importingSymbol?: string | null;
  onSyncHeatmap?: () => void;
  onUpdateMacro: (next: MacroContext) => void;
  onToggleStep: (key: keyof RoutineProgress) => void;
  onAddNewsEvent: (item: Omit<NewsEventItem, "id" | "loggedAt">) => void;
  onDeleteNewsEvent: (id: string) => void;
  onAddSectorPeer: (symbol: string, sector: string, sectorChangePct: number | null) => void;
  onToggleManualNoTrade: () => void;
  onNavigateTab: (tab: "routine" | "filter" | "watchlist" | "journal") => void;
  onSelectChartSymbol?: (symbol: string) => void;
}

/**
 * Signed percent for a heatmap tile. `null` means the gateway gave no
 * session-correct baseline, and that must not read as a flat "+0.00%" session.
 */
function signedPct(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "—";
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;
}

const ROUTINE_STEPS: Array<{
  key: keyof RoutineProgress;
  stepNo: number;
  title: string;
  windowLabel: string;
  detail: string;
  targetTab?: "filter" | "watchlist";
}> = [
  {
    key: "preMarketPrepDone",
    stepNo: 1,
    title: "Pre-Market Macro Prep",
    windowLabel: "30–45m Pre-Open",
    detail: "Log overnight US markets, GIFT Nifty, Crude Oil, and Dollar Index to classify bias.",
  },
  {
    key: "newsScanDone",
    stepNo: 2,
    title: "News & Event Scanner",
    windowLabel: "~10m Pre-Open",
    detail: "Spot scheduled earnings, RBI updates, inflation, and sector catalysts — don't predict direction.",
  },
  {
    key: "postOpenScanDone",
    stepNo: 3,
    title: "Post-Open Candidate Discovery",
    windowLabel: "15–20m Post-Open",
    detail: "Import 20–30 raw candidates from Top Gainers, Top Losers & Volume Shockers (Do Not Trade Yet).",
    targetTab: "filter",
  },
  {
    key: "fivePointFilterDone",
    stepNo: 4,
    title: "5-Point Filter Funnel",
    windowLabel: "Qualification Gate",
    detail: "Run every raw candidate through Liquidity, Volatility (ATR/Beta), Restrictions, Catalyst & Technicals.",
    targetTab: "filter",
  },
  {
    key: "watchlistFinalized",
    stepNo: 5,
    title: "Final Watchlist Cap (3–5 Max)",
    windowLabel: "Focus Lock",
    detail: "Narrow down to 3–5 liquid stocks max and mark key price levels, entry, and stop-loss.",
    targetTab: "watchlist",
  },
  {
    key: "positionSizingDone",
    stepNo: 6,
    title: "Pre-Trade Position Sizing",
    windowLabel: "Risk Lock",
    detail: "Lock max rupee risk, stop-loss distance, and exact share quantity before any setup triggers.",
    targetTab: "watchlist",
  },
];

export function DailyRoutineTab({
  state,
  computed,
  heatmapBenchmarks,
  marketBreadth,
  syncingHeatmap = false,
  importingSymbol = null,
  onSyncHeatmap,
  onUpdateMacro,
  onToggleStep,
  onAddNewsEvent,
  onDeleteNewsEvent,
  onAddSectorPeer,
  onToggleManualNoTrade,
  onNavigateTab,
  onSelectChartSymbol,
}: DailyRoutineTabProps) {
  const { macroContext, routineProgress } = state.tradingDay;
  const [headline, setHeadline] = useState("");
  const [category, setCategory] = useState<NewsEventItem["category"]>("Quarterly Earnings");
  const [impactedSector, setImpactedSector] = useState("Banking");

  const completedSteps = Object.values(routineProgress).filter(Boolean).length;
  const progressPct = Math.round((completedSteps / ROUTINE_STEPS.length) * 100);

  const passingCount = computed.passingCount;
  const watchlistCount = computed.watchlistCount;
  const isNoTrade = computed.isNoTradeDay;

  const updateMacroField = <K extends keyof Omit<MacroContext, "overallSentiment">>(
    key: K,
    value: Omit<MacroContext, "overallSentiment">[K],
  ) => {
    onUpdateMacro({
      ...macroContext,
      [key]: value,
    });
  };

  const handleNewsSubmit = (event: FormEvent) => {
    event.preventDefault();
    if (!headline.trim()) return;
    onAddNewsEvent({
      category,
      headline: headline.trim(),
      impactedSector: impactedSector.trim() || "Broad Market",
    });
    setHeadline("");
  };

  const sentimentStyle =
    macroContext.overallSentiment === "Bullish" || macroContext.overallSentiment === "Mildly Positive"
      ? "text-success"
      : macroContext.overallSentiment === "Bearish"
        ? "text-danger"
        : "text-warning";

  return (
    <div className="space-y-5">
      {/* No-Trade Day Decision Engine Banner */}
      {isNoTrade && (
        <div
          role="status"
          className="flex flex-col gap-3 rounded-lg border border-warning/50 bg-warning/10 p-4 sm:flex-row sm:items-center sm:justify-between"
        >
          <div className="flex items-start gap-3">
            <ShieldCheck className="mt-0.5 h-5 w-5 shrink-0 text-warning" aria-hidden="true" />
            <div>
              <h2 className="text-sm font-semibold text-foreground">
                Cash Is a Position — No-Trade Day Verdict
              </h2>
              <p className="mt-0.5 text-xs leading-relaxed text-muted-foreground">
                Macro cues are muted or zero candidates passed all 5 qualification gates. Protecting capital in a narrow 1%–1.5% choppy session beats forcing low-probability setups.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => onNavigateTab("journal")}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-md border border-warning/40 bg-card px-3 py-1.5 text-xs font-medium text-foreground hover:bg-muted"
          >
            <span>Log No-Trade Day</span>
            <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
          </button>
        </div>
      )}

      {/* 6-Step Guided Routine Timeline */}
      <section className="rounded-lg border border-border/70 bg-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border/60 pb-3">
          <div>
            <h2 className="text-sm font-semibold text-foreground">
              6-Step Daily Intraday Selection Routine
            </h2>
            <p className="mt-0.5 flex items-center gap-1.5 text-xs text-muted-foreground">
              <Clock className="h-3.5 w-3.5" aria-hidden="true" />
              <span>30–40 min for beginners · 20–25 min once practiced</span>
            </p>
          </div>
          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={onToggleManualNoTrade}
              aria-pressed={state.tradingDay.manualNoTradeOverride}
              className={cn(
                "rounded-md border px-2.5 py-1 text-xs font-medium transition-colors",
                state.tradingDay.manualNoTradeOverride
                  ? "border-warning/50 bg-warning/15 text-warning"
                  : "border-border bg-background text-muted-foreground hover:text-foreground",
              )}
            >
              {state.tradingDay.manualNoTradeOverride ? "No-Trade Day Active" : "Mark No-Trade Day"}
            </button>
            <div className="text-right font-mono text-xs tabular-nums">
              <span className="font-semibold text-foreground">
                {completedSteps}/{ROUTINE_STEPS.length}
              </span>{" "}
              <span className="text-muted-foreground">({progressPct}%)</span>
            </div>
          </div>
        </div>

        <div className="mt-3 h-1.5 w-full overflow-hidden rounded-full bg-muted">
          <div
            className="h-full bg-primary transition-all duration-300"
            style={{ width: `${progressPct}%` }}
          />
        </div>

        <div className="mt-4 grid grid-cols-1 gap-2.5 md:grid-cols-2 xl:grid-cols-3">
          {ROUTINE_STEPS.map((step) => {
            const done = routineProgress[step.key];
            return (
              <div
                key={step.key}
                className={cn(
                  "flex flex-col justify-between rounded-md border p-3 transition-colors",
                  done
                    ? "border-success/40 bg-success/5"
                    : "border-border/70 bg-background/60",
                )}
              >
                <div className="flex items-start gap-2.5">
                  <button
                    type="button"
                    onClick={() => onToggleStep(step.key)}
                    aria-pressed={done}
                    aria-label={`Toggle Step ${step.stepNo}: ${step.title}`}
                    className="mt-0.5 shrink-0 text-muted-foreground hover:text-foreground"
                  >
                    {done ? (
                      <CheckCircle2 className="h-4 w-4 text-success" />
                    ) : (
                      <Circle className="h-4 w-4" />
                    )}
                  </button>
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-foreground">
                        {step.stepNo}. {step.title}
                      </span>
                      <span className="shrink-0 font-mono text-[10px] text-muted-foreground">
                        {step.windowLabel}
                      </span>
                    </div>
                    <p className="mt-1 text-[11px] leading-relaxed text-muted-foreground">
                      {step.detail}
                    </p>
                  </div>
                </div>

                {step.targetTab && (
                  <div className="mt-2.5 flex items-center justify-between border-t border-border/50 pt-2 text-[11px]">
                    <span className="font-mono text-muted-foreground">
                      {step.key === "postOpenScanDone"
                        ? `${state.candidates.length} raw candidates`
                        : step.key === "fivePointFilterDone"
                          ? `${passingCount} passed 5/5`
                          : `${watchlistCount}/5 shortlisted`}
                    </span>
                    <button
                      type="button"
                      onClick={() => onNavigateTab(step.targetTab!)}
                      className="inline-flex items-center gap-1 font-medium text-primary hover:underline"
                    >
                      <span>Open</span>
                      <ArrowRight className="h-3 w-3" aria-hidden="true" />
                    </button>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </section>

      {/* Step 1 (Macro Prep) + Step 2 (News & Event Scanner) */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        {/* Step 1: Pre-Market Macro Prep */}
        <section className="rounded-lg border border-border/70 bg-card p-4 lg:col-span-6 space-y-4">
          <div className="flex items-start justify-between gap-2">
            <div>
              <h2 className="text-sm font-semibold text-foreground">
                Step 1 · Pre-Market Macro Prep
              </h2>
              <p className="mt-0.5 text-xs text-muted-foreground">
                30–45 mins before open · Classify market bias before scanning charts
              </p>
            </div>
            <div className="shrink-0 text-right text-xs">
              <span className="text-muted-foreground">Bias: </span>
              <span className={cn("font-mono font-semibold", sentimentStyle)}>
                {macroContext.overallSentiment}
              </span>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div>
              <label htmlFor="ie-us-pct" className="block text-[11px] font-medium text-muted-foreground">
                Overnight US Markets (%)
              </label>
              <input
                id="ie-us-pct"
                type="number"
                step="0.1"
                value={macroContext.usMarketsChangePct}
                onChange={(e) => updateMacroField("usMarketsChangePct", Number(e.target.value) || 0)}
                className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 font-mono text-xs tabular-nums focus:border-primary focus:outline-none"
              />
            </div>

            <div>
              <label htmlFor="ie-gift" className="block text-[11px] font-medium text-muted-foreground">
                GIFT Nifty Indication
              </label>
              <select
                id="ie-gift"
                value={macroContext.giftNiftyBias}
                onChange={(e) => updateMacroField("giftNiftyBias", e.target.value as GiftNiftyBias)}
                className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 text-xs focus:border-primary focus:outline-none"
              >
                <option value="Positive">Positive</option>
                <option value="Flat">Flat</option>
                <option value="Negative">Negative</option>
              </select>
            </div>

            <div>
              <label htmlFor="ie-crude" className="block text-[11px] font-medium text-muted-foreground">
                Crude Oil Trend
              </label>
              <select
                id="ie-crude"
                value={macroContext.crudeOilTrend}
                onChange={(e) => updateMacroField("crudeOilTrend", e.target.value as TrendDirection)}
                className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 text-xs focus:border-primary focus:outline-none"
              >
                <option value="Down">Down (Supportive)</option>
                <option value="Flat">Flat</option>
                <option value="Up">Up (Headwind)</option>
              </select>
            </div>

            <div>
              <label htmlFor="ie-dxy" className="block text-[11px] font-medium text-muted-foreground">
                US Dollar Index (DXY)
              </label>
              <select
                id="ie-dxy"
                value={macroContext.dollarIndexTrend}
                onChange={(e) => updateMacroField("dollarIndexTrend", e.target.value as TrendDirection)}
                className="mt-1 w-full rounded-md border border-border bg-background px-2.5 py-1.5 text-xs focus:border-primary focus:outline-none"
              >
                <option value="Down">Down (Risk-On)</option>
                <option value="Flat">Flat</option>
                <option value="Up">Up (Risk-Off)</option>
              </select>
            </div>
          </div>

          <div className="border-t border-border/60 pt-3 text-xs text-muted-foreground">
            <span className="font-medium text-foreground">Process Cue:</span>{" "}
            {macroContext.overallSentiment === "Flat"
              ? "Muted global cues increase chop risk. Demand strict catalyst + volume confirmation or stay in cash."
              : macroContext.overallSentiment === "Bearish"
                ? "Weak macro backdrop — prioritize relative underperformers rejecting VWAP in weak sectors."
                : "Constructive backdrop — focus on liquid relative outperformers breaking 15m/30m ORB highs above VWAP."}
          </div>

          <VolatilityTrendChart embedded days={30} />
        </section>

        {/* Step 2: News & Event Scanner */}
        <section className="rounded-lg border border-border/70 bg-card p-4 lg:col-span-6 space-y-3">
          <div className="flex items-start justify-between gap-2">
            <div>
              <h2 className="flex items-center gap-1.5 text-sm font-semibold text-foreground">
                <Newspaper className="h-4 w-4 text-primary" aria-hidden="true" />
                <span>Step 2 · News &amp; Event Scanner</span>
              </h2>
              <p className="mt-0.5 text-xs text-muted-foreground">
                Log earnings, RBI updates, inflation &amp; sector events — goal is spotting unusual activity, not predicting direction.
              </p>
            </div>
            <span className="font-mono text-xs text-muted-foreground">
              {state.newsEvents.length} logged
            </span>
          </div>

          <form onSubmit={handleNewsSubmit} className="grid grid-cols-1 gap-2 sm:grid-cols-12">
            <select
              aria-label="Event category"
              value={category}
              onChange={(e) => setCategory(e.target.value as NewsEventItem["category"])}
              className="rounded-md border border-border bg-background px-2 py-1.5 text-xs sm:col-span-3"
            >
              <option value="Quarterly Earnings">Quarterly Earnings</option>
              <option value="RBI / Policy">RBI / Policy</option>
              <option value="Inflation / Macro">Inflation / Macro</option>
              <option value="Global Cues">Global Cues</option>
              <option value="Sector News">Sector News</option>
            </select>
            <input
              type="text"
              aria-label="Impacted sector"
              value={impactedSector}
              onChange={(e) => setImpactedSector(e.target.value)}
              placeholder="Sector (e.g. Banking)"
              className="rounded-md border border-border bg-background px-2.5 py-1.5 text-xs sm:col-span-3"
            />
            <input
              type="text"
              aria-label="Event headline"
              value={headline}
              onChange={(e) => setHeadline(e.target.value)}
              placeholder="Log scheduled event or earnings surprise..."
              className="rounded-md border border-border bg-background px-2.5 py-1.5 text-xs sm:col-span-4"
            />
            <button
              type="submit"
              className="inline-flex items-center justify-center gap-1 rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground hover:opacity-90 sm:col-span-2"
            >
              <Plus className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Log</span>
            </button>
          </form>

          <div className="divide-y divide-border/50 border-t border-border/60 pt-1">
            {state.newsEvents.length === 0 ? (
              <p className="px-3 py-5 text-center text-xs text-muted-foreground">
                No pre-market events logged yet. If the calendar is empty and cues are flat, keep cash ready.
              </p>
            ) : (
              state.newsEvents.map((evt) => (
                <div
                  key={evt.id}
                  className="flex items-start justify-between gap-3 py-2.5 text-xs"
                >
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-[10px] font-semibold uppercase tracking-wide text-primary">
                        {evt.category}
                      </span>
                      <span className="text-border">·</span>
                      <span className="font-medium text-foreground">{evt.impactedSector}</span>
                      <span className="text-border">·</span>
                      <span className="font-mono text-[10px] text-muted-foreground">{evt.loggedAt}</span>
                    </div>
                    <p className="mt-0.5 text-muted-foreground">{evt.headline}</p>
                  </div>
                  <button
                    type="button"
                    onClick={() => onDeleteNewsEvent(evt.id)}
                    className="shrink-0 text-[11px] text-muted-foreground hover:text-danger"
                  >
                    Remove
                  </button>
                </div>
              ))
            )}
          </div>

          <GlobalMarketNewsSection
            compact
            onLogHeadline={(item) =>
              onAddNewsEvent({
                category: item.region === "global" ? "Global Cues" : item.topic === "macro" ? "Inflation / Macro" : "Sector News",
                headline: `${item.publisher}: ${item.title}`,
                impactedSector: item.region === "global" ? "Global Macro" : "NSE Broad Market",
              })
            }
          />
        </section>
      </div>

      {/* Module D: Sector Heatmap Widget */}
      <section className="rounded-lg border border-border/70 bg-card p-4 space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="flex items-center gap-1.5 text-sm font-semibold text-foreground">
              <Flame className="h-4 w-4 text-primary" aria-hidden="true" />
              <span>NSE Sector Heatmap &amp; Liquid Peer Picker</span>
            </h2>
            <p className="mt-0.5 text-xs text-muted-foreground">
              Spot relatively strong or weak Indian sectors vs Nifty 50 &amp; Sensex and pull liquid NSE peers into your 5-point funnel.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            {heatmapBenchmarks && (
              <div className="flex flex-wrap items-center gap-3 font-mono text-[11px] tabular-nums">
                <span className="text-muted-foreground">
                  Nifty 50{" "}
                  <strong className="text-foreground">
                    {heatmapBenchmarks.nifty50.last.toLocaleString("en-IN", { maximumFractionDigits: 0 })}
                  </strong>{" "}
                  <span
                    className={
                      heatmapBenchmarks.nifty50.changePct == null
                        ? "text-muted-foreground"
                        : heatmapBenchmarks.nifty50.changePct >= 0
                          ? "text-success"
                          : "text-danger"
                    }
                  >
                    ({signedPct(heatmapBenchmarks.nifty50.changePct)})
                  </span>
                </span>
                <span className="text-border">·</span>
                <span className="text-muted-foreground">
                  Sensex{" "}
                  <strong className="text-foreground">
                    {heatmapBenchmarks.sensex.last.toLocaleString("en-IN", { maximumFractionDigits: 0 })}
                  </strong>{" "}
                  <span
                    className={
                      heatmapBenchmarks.sensex.changePct == null
                        ? "text-muted-foreground"
                        : heatmapBenchmarks.sensex.changePct >= 0
                          ? "text-success"
                          : "text-danger"
                    }
                  >
                    ({signedPct(heatmapBenchmarks.sensex.changePct)})
                  </span>
                </span>
              </div>
            )}

            {onSyncHeatmap && (
              <button
                type="button"
                onClick={onSyncHeatmap}
                disabled={syncingHeatmap}
                className="inline-flex items-center gap-1.5 rounded-md border border-border bg-background px-2.5 py-1 text-xs font-medium text-foreground transition-colors hover:bg-muted disabled:opacity-50 whitespace-nowrap shrink-0"
              >
                <RefreshCw
                  className={cn("h-3.5 w-3.5", syncingHeatmap && "animate-spin")}
                  aria-hidden="true"
                />
                <span>{syncingHeatmap ? "Syncing NSE…" : "Sync Live NSE Sectors"}</span>
              </button>
            )}
          </div>
        </div>

        {marketBreadth && marketBreadth.evaluatedSymbols > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border/60 bg-background/60 px-3 py-2 text-xs">
            <div className="flex flex-wrap items-center gap-3">
              <span className="font-medium text-foreground">
                Nifty 500 Breadth ({marketBreadth.evaluatedSymbols} NSE stocks)
              </span>
              <span className="font-mono text-[11px] tabular-nums text-success">
                Advances: <strong>{marketBreadth.advances}</strong>
              </span>
              <span className="font-mono text-[11px] tabular-nums text-danger">
                Declines: <strong>{marketBreadth.declines}</strong>
              </span>
              {marketBreadth.adRatio != null && (
                <span className="font-mono text-[11px] tabular-nums text-muted-foreground">
                  A/D Ratio: <strong className="text-foreground">{marketBreadth.adRatio.toFixed(2)}</strong>
                </span>
              )}
              {marketBreadth.pctAboveSma20 != null && (
                <span className="font-mono text-[11px] tabular-nums text-muted-foreground">
                  Above 20-DMA: <strong className="text-foreground">{marketBreadth.pctAboveSma20.toFixed(1)}%</strong>
                </span>
              )}
            </div>
            <span className="font-mono text-[10px] text-muted-foreground">
              Lake As-Of: {marketBreadth.as_of}
            </span>
          </div>
        )}

        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-4">
          {state.sectors.map((sec: SectorPerformance) => {
            const isStrong = sec.status === "Strong";
            const isWeak = sec.status === "Weak";
            return (
              <div
                key={sec.sector}
                className={cn(
                  "rounded-md border p-3",
                  isStrong
                    ? "border-success/35 bg-success/5"
                    : isWeak
                      ? "border-danger/35 bg-danger/5"
                      : "border-border/70 bg-background/60",
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-foreground">{sec.sector}</span>
                  <span
                    className={cn(
                      "inline-flex items-center gap-0.5 font-mono text-xs font-semibold tabular-nums",
                      isStrong
                        ? "text-success"
                        : isWeak
                          ? "text-danger"
                          : "text-muted-foreground",
                    )}
                  >
                    {sec.changePct != null && sec.changePct > 0 ? (
                      <TrendingUp className="h-3 w-3" aria-hidden="true" />
                    ) : sec.changePct != null && sec.changePct < 0 ? (
                      <TrendingDown className="h-3 w-3" aria-hidden="true" />
                    ) : null}
                    {signedPct(sec.changePct)}
                  </span>
                </div>
                <div className="mt-1 flex items-center justify-between gap-2 font-mono text-[10px] tabular-nums text-muted-foreground">
                  <span className="uppercase tracking-wide">{sec.status}</span>
                  {sec.indexSymbol && (
                    <span>
                      {sec.indexSymbol}
                      {typeof sec.indexLevel === "number" && sec.indexLevel > 0
                        ? ` · ${sec.indexLevel.toLocaleString("en-IN", { maximumFractionDigits: 0 })}`
                        : ""}
                    </span>
                  )}
                </div>
                <div className="mt-2.5 flex flex-wrap gap-1">
                  {sec.liquidPeers.map((peer) => {
                    const alreadyAdded = state.candidates.some(
                      (c) => c.symbol.toUpperCase() === peer.toUpperCase(),
                    );
                    const isImporting = importingSymbol?.toUpperCase() === peer.toUpperCase();
                    return (
                      <div
                        key={peer}
                        className="inline-flex items-center overflow-hidden rounded border border-border/80 bg-card font-mono text-[10px]"
                      >
                        <button
                          type="button"
                          onClick={() => onSelectChartSymbol?.(peer)}
                          className="inline-flex items-center gap-1 px-1.5 py-0.5 text-foreground transition-colors hover:bg-primary/10 hover:text-primary whitespace-nowrap"
                          title={`Open 5m candlestick chart for ${peer}`}
                        >
                          <CandlestickIcon className="h-2.5 w-2.5 opacity-70" aria-hidden="true" />
                          <span>{peer}</span>
                        </button>
                        <button
                          type="button"
                          disabled={alreadyAdded || isImporting}
                          onClick={() => onAddSectorPeer(peer, sec.sector, sec.changePct)}
                          className={cn(
                            "border-l border-border/60 px-1.5 py-0.5 transition-colors whitespace-nowrap shrink-0",
                            alreadyAdded
                              ? "bg-muted/50 text-muted-foreground cursor-default"
                              : isImporting
                                ? "bg-primary/10 text-primary opacity-80"
                                : "text-muted-foreground hover:bg-primary/10 hover:text-primary",
                          )}
                          title={
                            alreadyAdded
                              ? `${peer} is already in your candidate funnel`
                              : `Fetch live NSE quote & add ${peer} as a raw candidate`
                          }
                          aria-label={alreadyAdded ? `${peer} already added` : `Add ${peer} to candidate funnel`}
                        >
                          {alreadyAdded ? "✓" : isImporting ? "…" : "+"}
                        </button>
                      </div>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      </section>
    </div>
  );
}

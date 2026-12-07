import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import {
  AlertTriangle,
  Ban,
  CandlestickChart as CandlestickIcon,
  CheckCircle2,
  Filter,
  Plus,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Trash2,
  XCircle,
} from "lucide-react";
import {
  fetchIndianScreener,
  formatIndianNumber,
  formatInr,
  MAX_WATCHLIST_CAP,
  type AtrTimeframe,
  type CandidateSource,
  type CatalystType,
  type GateEvaluationSummary,
  type IndianScreenerItem,
  type IndianScreenerResponse,
  type IntradayComputedPayload,
  type IntradayEdgeState,
  type RelativeStrengthStatus,
  type StockCandidate,
  type VwapStatus,
} from "@/lib/intradayEdge";
import { useSmartPolling, isNseMarketHours } from "@/hooks/useSmartPolling";
import { cn } from "@/lib/utils";

interface FivePointFilterTabProps {
  state: IntradayEdgeState;
  computed: IntradayComputedPayload;
  liveEnabled?: boolean;
  importingSymbol?: string | null;
  refreshingCandidateId?: string | null;
  onRefreshCandidate?: (id: string) => void;
  onImportScreenerStock?: (item: IndianScreenerItem) => void;
  onAddCandidate: (candidate: StockCandidate) => void;
  onUpdateCandidate: (id: string, updater: (prev: StockCandidate) => StockCandidate) => void;
  onRemoveCandidate: (id: string) => void;
  onPromoteToWatchlist: (id: string) => void;
  onRemoveFromWatchlist: (id: string) => void;
  onSelectChartSymbol?: (symbol: string) => void;
}

type ScreenerQuickFilter =
  | "all"
  | "volume"
  | "atr"
  | "gap"
  | "shockers"
  | "52w"
  | "passed"
  | "rejected";

const QUICK_FILTERS: Array<{ id: ScreenerQuickFilter; label: string }> = [
  { id: "all", label: "All Raw" },
  { id: "volume", label: "Volume Filter" },
  { id: "atr", label: "ATR 1.5%–2%" },
  { id: "gap", label: "Gap-Up / Down" },
  { id: "shockers", label: "Volume Shockers" },
  { id: "52w", label: "52W High / Low" },
  { id: "passed", label: "5/5 Passed" },
  { id: "rejected", label: "Auto-Rejected" },
];

const FALLBACK_SUMMARY: GateEvaluationSummary = {
  passedCount: 0,
  autoRejected: false,
  autoRejectReasons: [],
  warnings: [],
  allPassed: false,
};

export function FivePointFilterTab({
  state,
  computed,
  liveEnabled = true,
  importingSymbol = null,
  refreshingCandidateId = null,
  onRefreshCandidate,
  onImportScreenerStock,
  onAddCandidate,
  onUpdateCandidate,
  onRemoveCandidate,
  onPromoteToWatchlist,
  onRemoveFromWatchlist,
  onSelectChartSymbol,
}: FivePointFilterTabProps) {
  const [quickFilter, setQuickFilter] = useState<ScreenerQuickFilter>("all");
  const [showAddForm, setShowAddForm] = useState(false);
  const [showScreener, setShowScreener] = useState(true);
  const [screenerData, setScreenerData] = useState<IndianScreenerResponse | null>(null);
  const [screenerLoading, setScreenerLoading] = useState(true);
  const [screenerError, setScreenerError] = useState<string | null>(null);
  const [screenerBucketFilter, setScreenerBucketFilter] = useState<string>("ALL");

  const loadScreener = useCallback(async (opts: { silent?: boolean } = {}) => {
    if (!opts.silent) {
      setScreenerLoading(true);
    }
    setScreenerError(null);
    try {
      const res = await fetchIndianScreener();
      setScreenerData(res);
    } catch (err: unknown) {
      if (!opts.silent) {
        setScreenerError(
          err instanceof Error ? err.message : "Failed to load NSE liquid equities screener",
        );
      }
    } finally {
      if (!opts.silent) {
        setScreenerLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    void loadScreener();
  }, [loadScreener]);

  useSmartPolling(
    () => loadScreener({ silent: true }),
    isNseMarketHours() ? 30_000 : 120_000,
    { enabled: liveEnabled && showScreener },
  );

  // Add Candidate form state
  const [symbol, setSymbol] = useState("");
  const [sector, setSector] = useState("Banking");
  const [source, setSource] = useState<CandidateSource>("Top Gainers");
  const [price, setPrice] = useState("500");
  const [dayChangePct, setDayChangePct] = useState("3.2");
  const [gapPct, setGapPct] = useState("1.5");
  const [avgVolume, setAvgVolume] = useState("2500000");
  const [atr14, setAtr14] = useState("9");
  const [catalystType, setCatalystType] = useState<CatalystType>("Quarterly Results");
  const [catalystDesc, setCatalystDesc] = useState("");
  const [chasingAck, setChasingAck] = useState(false);
  const [corpActionAck, setCorpActionAck] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  const watchlistCount = computed.watchlistCount;
  const isNoTrade = computed.isNoTradeDay;

  const evaluatedList = useMemo(
    () =>
      state.candidates.map((candidate) => ({
        candidate,
        evalResult: computed.evaluations[candidate.id] ?? {
          filters: candidate.filters,
          summary: FALLBACK_SUMMARY,
        },
      })),
    [state.candidates, computed.evaluations],
  );

  const filteredCandidates = useMemo(() => {
    return evaluatedList.filter(({ candidate, evalResult }) => {
      switch (quickFilter) {
        case "volume":
          return evalResult.filters.liquidity.passed;
        case "atr":
          return (
            evalResult.filters.volatility.atrPctOfPrice >= 1.4 &&
            evalResult.filters.volatility.atrPctOfPrice <= 2.3
          );
        case "gap":
          return Math.abs(candidate.gapPct) >= 1.0;
        case "shockers":
          return candidate.source === "Volume Shockers";
        case "52w":
          return candidate.near52WeekExtreme;
        case "passed":
          return evalResult.summary.allPassed;
        case "rejected":
          return evalResult.summary.autoRejected;
        default:
          return true;
      }
    });
  }, [evaluatedList, quickFilter]);

  const screenerItems = useMemo(() => {
    if (!screenerData) return [];
    const items = screenerData.items;
    if (screenerBucketFilter === "ALL") return items.slice(0, 10);
    return items.filter((item) => item.bucket === screenerBucketFilter).slice(0, 10);
  }, [screenerData, screenerBucketFilter]);

  const existingSymbolSet = useMemo(
    () => new Set(state.candidates.map((c) => c.symbol.toUpperCase())),
    [state.candidates],
  );

  const numericPrice = Number(price) || 0;
  const numericChange = Number(dayChangePct) || 0;
  const isTipBlocked = source === "Telegram / WhatsApp Tip";
  const isLowPriceWarning = numericPrice > 0 && numericPrice < 50;
  const isChasingFriction = numericChange >= 10;
  const isAbnormalDrop = numericChange <= -15;

  const handleCreateCandidate = (event: FormEvent) => {
    event.preventDefault();
    const cleanSym = symbol.trim().toUpperCase().replace(/[^A-Z0-9._-]/g, "");
    if (!cleanSym) {
      setFormError("Enter a valid NSE/BSE ticker symbol.");
      return;
    }
    if (isTipBlocked) {
      setFormError(
        "Rule #1 (Tip-Blocker): Unverified Telegram/WhatsApp tips are blocked. Pick a verifiable screener or catalyst source.",
      );
      return;
    }
    if (isChasingFriction && !chasingAck) {
      setFormError(
        "Rule #4 (Chasing Friction): Stock is already up ≥10%. Confirm liquidity & setup check before adding.",
      );
      return;
    }
    if (numericPrice <= 0) {
      setFormError("Current price must be greater than ₹0.");
      return;
    }

    const spreadStep = numericPrice >= 1000 ? 0.1 : 0.05;
    const estSl = Number(Math.max(0.5, numericPrice - Math.max(1, (Number(atr14) || numericPrice * 0.015) * 0.5)).toFixed(2));
    const draft: StockCandidate = {
      id: `cand_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
      symbol: cleanSym,
      name: `${cleanSym} · Raw Candidate`,
      sector: sector.trim() || "Other",
      source,
      currentPrice: numericPrice,
      gapPct: Number(gapPct) || 0,
      dayChangePct: numericChange,
      niftyChangePct: 0.3,
      near52WeekExtreme: source === "52W High / Low",
      chasingConfirmed: !isChasingFriction || chasingAck,
      status: "RAW",
      filters: {
        liquidity: {
          avgDailyVolume: Math.max(0, Number(avgVolume) || 0),
          bidPrice: numericPrice,
          askPrice: Number((numericPrice + spreadStep).toFixed(2)),
          spread: spreadStep,
          passed: true,
        },
        volatility: {
          atr14: Math.max(0.1, Number(atr14) || 1),
          atrTimeframe: "Daily",
          atrPctOfPrice: 0,
          beta: null,
          passed: true,
        },
        restrictions: {
          isCircuitProne: false,
          isT2T: false,
          isLowFreeFloat: false,
          corporateActionVerified: !isAbnormalDrop || corpActionAck,
          passed: true,
        },
        catalyst: {
          type: catalystType,
          description: catalystDesc.trim() || "Logged from intraday screener",
          isFreshNews: catalystType !== "None",
          passed: true,
        },
        technicalSetup: {
          vwapStatus: "Above VWAP (Support Holding)",
          orbTimeframe: "15m",
          orbBreakoutWithVolume: false,
          relativeStrengthVsNifty:
            Math.abs(numericChange) >= 1.5
              ? numericChange > 0
                ? "Strong Outperformer"
                : "Strong Underperformer"
              : "In-Line / Weak",
          passed: false,
        },
      },
      positionPlan: {
        totalCapital: 100_000,
        maxRiskPct: 1.0,
        maxRiskAmount: 1000,
        plannedEntry: numericPrice,
        plannedStopLoss: estSl,
        riskPerShare: Number(Math.abs(numericPrice - estSl).toFixed(2)),
        calculatedQuantity: 0,
        capitalDeployed: 0,
        capitalAllocationPct: 0,
        keyLevelsNote: "",
      },
    };

    onAddCandidate(draft);

    setSymbol("");
    setCatalystDesc("");
    setChasingAck(false);
    setCorpActionAck(false);
    setFormError(null);
    setShowAddForm(false);
  };

  return (
    <div className="space-y-5">
      {/* Header & Quick Filter Bar (Module D) */}
      <div className="rounded-lg border border-border/70 bg-card p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="flex items-center gap-1.5 text-sm font-semibold text-foreground">
              <Filter className="h-4 w-4 text-primary" aria-hidden="true" />
              <span>5-Point Stock Qualification Funnel</span>
            </h2>
            <p className="mt-0.5 text-xs text-muted-foreground">
              Raw candidates are locked as &ldquo;Do Not Trade Yet&rdquo; until they clear Gates 1–5. Failing Gate 1, 2, or 3 triggers Auto-Reject.
            </p>
          </div>
          <div className="flex items-center gap-2">
            <span className="font-mono text-xs text-muted-foreground">
              Watchlist: <strong className="text-foreground">{watchlistCount}/{MAX_WATCHLIST_CAP}</strong>
            </span>
            <button
              type="button"
              onClick={() => setShowAddForm((v) => !v)}
              className="inline-flex items-center gap-1.5 rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground hover:opacity-90"
            >
              <Plus className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{showAddForm ? "Close Form" : "Add Raw Candidate"}</span>
            </button>
          </div>
        </div>

        {/* Screener Quick Filter Tabs */}
        <div className="flex flex-wrap items-center gap-1.5 border-t border-border/60 pt-3">
          {QUICK_FILTERS.map((f) => (
            <button
              key={f.id}
              type="button"
              onClick={() => setQuickFilter(f.id)}
              aria-pressed={quickFilter === f.id}
              className={cn(
                "rounded-md border px-2.5 py-1 text-xs font-medium transition-colors",
                quickFilter === f.id
                  ? "border-primary/50 bg-primary/10 text-primary"
                  : "border-border/70 bg-background text-muted-foreground hover:text-foreground",
              )}
            >
              {f.label}
            </button>
          ))}
        </div>

        {/* Add Candidate Form with Built-In Behavioral Guardrails */}
        {showAddForm && (
          <form
            onSubmit={handleCreateCandidate}
            className="mt-3 space-y-3 rounded-md border border-border bg-background/70 p-4"
          >
            <div className="flex items-center justify-between">
              <h3 className="text-xs font-semibold text-foreground">
                Import Raw Candidate (Screener → Funnel)
              </h3>
              <span className="text-[11px] text-muted-foreground">
                Requires verifiable screener or catalyst source
              </span>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <div>
                <label htmlFor="add-sym" className="block text-[11px] text-muted-foreground">
                  Ticker Symbol
                </label>
                <input
                  id="add-sym"
                  type="text"
                  required
                  placeholder="e.g. HDFCBANK"
                  value={symbol}
                  onChange={(e) => setSymbol(e.target.value.toUpperCase())}
                  className="mt-1 w-full rounded-md border border-border bg-card px-2.5 py-1.5 font-mono text-xs"
                />
              </div>

              <div>
                <label htmlFor="add-sector" className="block text-[11px] text-muted-foreground">
                  Sector
                </label>
                <input
                  id="add-sector"
                  type="text"
                  value={sector}
                  onChange={(e) => setSector(e.target.value)}
                  className="mt-1 w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-xs"
                />
              </div>

              <div>
                <label htmlFor="add-source" className="block text-[11px] text-muted-foreground">
                  Discovery Source (Rule #1 Check)
                </label>
                <select
                  id="add-source"
                  value={source}
                  onChange={(e) => setSource(e.target.value as CandidateSource)}
                  className="mt-1 w-full rounded-md border border-border bg-card px-2 py-1.5 text-xs"
                >
                  <option value="Top Gainers">Top Gainers</option>
                  <option value="Top Losers">Top Losers</option>
                  <option value="Volume Shockers">Volume Shockers</option>
                  <option value="Gap-Up / Gap-Down">Gap-Up / Gap-Down</option>
                  <option value="52W High / Low">52W High / Low</option>
                  <option value="Sector Peer">Sector Peer</option>
                  <option value="Telegram / WhatsApp Tip">Telegram / WhatsApp Tip (Blocked)</option>
                </select>
              </div>

              <div>
                <label htmlFor="add-catalyst" className="block text-[11px] text-muted-foreground">
                  Catalyst Type
                </label>
                <select
                  id="add-catalyst"
                  value={catalystType}
                  onChange={(e) => setCatalystType(e.target.value as CatalystType)}
                  className="mt-1 w-full rounded-md border border-border bg-card px-2 py-1.5 text-xs"
                >
                  <option value="Quarterly Results">Quarterly Results</option>
                  <option value="Sector News">Sector News</option>
                  <option value="Global Cues">Global Cues</option>
                  <option value="None">None</option>
                </select>
              </div>

              <div>
                <label htmlFor="add-price" className="block text-[11px] text-muted-foreground">
                  Current Price (₹)
                </label>
                <input
                  id="add-price"
                  type="number"
                  step="0.05"
                  min="1"
                  value={price}
                  onChange={(e) => setPrice(e.target.value)}
                  className="mt-1 w-full rounded-md border border-border bg-card px-2.5 py-1.5 font-mono text-xs tabular-nums"
                />
              </div>

              <div>
                <label htmlFor="add-chg" className="block text-[11px] text-muted-foreground">
                  Day Change (%)
                </label>
                <input
                  id="add-chg"
                  type="number"
                  step="0.1"
                  value={dayChangePct}
                  onChange={(e) => setDayChangePct(e.target.value)}
                  className="mt-1 w-full rounded-md border border-border bg-card px-2.5 py-1.5 font-mono text-xs tabular-nums"
                />
              </div>

              <div>
                <label htmlFor="add-vol" className="block text-[11px] text-muted-foreground">
                  Avg Daily Volume (Shares)
                </label>
                <input
                  id="add-vol"
                  type="number"
                  min="0"
                  step="5000"
                  value={avgVolume}
                  onChange={(e) => setAvgVolume(e.target.value)}
                  className="mt-1 w-full rounded-md border border-border bg-card px-2.5 py-1.5 font-mono text-xs tabular-nums"
                />
              </div>

              <div>
                <label htmlFor="add-atr" className="block text-[11px] text-muted-foreground">
                  ATR (14-Period, ₹)
                </label>
                <input
                  id="add-atr"
                  type="number"
                  step="0.1"
                  min="0.1"
                  value={atr14}
                  onChange={(e) => setAtr14(e.target.value)}
                  className="mt-1 w-full rounded-md border border-border bg-card px-2.5 py-1.5 font-mono text-xs tabular-nums"
                />
              </div>
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-12">
              <div className="sm:col-span-3">
                <label htmlFor="add-gap" className="block text-[11px] text-muted-foreground">
                  Opening Gap (%)
                </label>
                <input
                  id="add-gap"
                  type="number"
                  step="0.1"
                  value={gapPct}
                  onChange={(e) => setGapPct(e.target.value)}
                  className="mt-1 w-full rounded-md border border-border bg-card px-2.5 py-1.5 font-mono text-xs tabular-nums"
                />
              </div>
              <div className="sm:col-span-9">
                <label htmlFor="add-desc" className="block text-[11px] text-muted-foreground">
                  Catalyst Summary
                </label>
                <input
                  id="add-desc"
                  type="text"
                  value={catalystDesc}
                  onChange={(e) => setCatalystDesc(e.target.value)}
                  placeholder="e.g. Profit beat consensus estimates by 25% with strong volume..."
                  className="mt-1 w-full rounded-md border border-border bg-card px-2.5 py-1.5 text-xs"
                />
              </div>
            </div>

            {/* Inline Behavioral Guardrails during entry */}
            {isTipBlocked && (
              <div
                role="alert"
                className="flex items-start gap-2 rounded-md border border-danger/40 bg-danger/10 p-2.5 text-xs text-foreground"
              >
                <Ban className="mt-0.5 h-4 w-4 shrink-0 text-danger" aria-hidden="true" />
                <span>
                  <strong>Rule #1 · Tip-Blocker:</strong> Never trade unverified Telegram or WhatsApp tips. Choose a verifiable screener filter or catalyst source instead.
                </span>
              </div>
            )}

            {isLowPriceWarning && (
              <div className="flex items-start gap-2 rounded-md border border-warning/40 bg-warning/10 p-2.5 text-xs text-foreground">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden="true" />
                <span>
                  <strong>Rule #3 · Low-Price Illusion (&lt; ₹50):</strong> A ₹{numericPrice} stock is not automatically safer than a ₹1,000 stock — risk is driven by ATR %, stop-loss, and share quantity.
                </span>
              </div>
            )}

            {isChasingFriction && (
              <label className="flex items-start gap-2 rounded-md border border-warning/40 bg-warning/10 p-2.5 text-xs text-foreground">
                <input
                  type="checkbox"
                  checked={chasingAck}
                  onChange={(e) => setChasingAck(e.target.checked)}
                  className="mt-0.5"
                />
                <span>
                  <strong>Rule #4 · Chasing-Move Friction (+{numericChange.toFixed(1)}%):</strong> I confirm this extended move has high volume, tight bid-ask spread, and a structured pullback setup (not blind FOMO).
                </span>
              </label>
            )}

            {isAbnormalDrop && (
              <label className="flex items-start gap-2 rounded-md border border-warning/40 bg-warning/10 p-2.5 text-xs text-foreground">
                <input
                  type="checkbox"
                  checked={corpActionAck}
                  onChange={(e) => setCorpActionAck(e.target.checked)}
                  className="mt-0.5"
                />
                <span>
                  <strong>Rule #6 · Corporate Action Check ({numericChange.toFixed(1)}%):</strong> I have verified this sharp drop is not an artificial stock split or bonus adjustment.
                </span>
              </label>
            )}

            {formError && (
              <p role="alert" className="text-xs font-medium text-danger">
                {formError}
              </p>
            )}

            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setShowAddForm(false)}
                className="rounded-md border border-border bg-card px-3 py-1.5 text-xs font-medium text-muted-foreground hover:text-foreground"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={isTipBlocked}
                className="rounded-md bg-primary px-3.5 py-1.5 text-xs font-medium text-primary-foreground hover:opacity-90 disabled:opacity-50"
              >
                Add to 5-Point Funnel
              </button>
            </div>
          </form>
        )}
      </div>

      {/* Live Indian NSE Equities Screener (Nifty / Sensex + Liquid Equities in INR) */}
      <section className="rounded-lg border border-border/70 bg-card p-4 space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h3 className="flex items-center gap-1.5 text-sm font-semibold text-foreground">
              <Sparkles className="h-4 w-4 text-primary" aria-hidden="true" />
              <span>Live NSE Liquid Equities Screener</span>
            </h3>
            <p className="mt-0.5 text-xs text-muted-foreground">
              Screener yields candidates, not decisions — import liquid NSE stocks (₹ INR) into the 5-point funnel below.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            {screenerData && (
              <div className="flex flex-wrap items-center gap-2.5 font-mono text-[11px] tabular-nums text-muted-foreground">
                <span>
                  Nifty 50{" "}
                  <strong className="text-foreground">
                    {screenerData.benchmarks.nifty50.last.toLocaleString("en-IN", {
                      maximumFractionDigits: 0,
                    })}
                  </strong>{" "}
                  <span
                    className={
                      screenerData.benchmarks.nifty50.changePct == null
                        ? "text-muted-foreground"
                        : screenerData.benchmarks.nifty50.changePct >= 0
                          ? "text-success"
                          : "text-danger"
                    }
                  >
                    ({screenerData.benchmarks.nifty50.changePct == null
                      ? "—"
                      : `${screenerData.benchmarks.nifty50.changePct >= 0 ? "+" : ""}${screenerData.benchmarks.nifty50.changePct.toFixed(2)}%`})
                  </span>
                </span>
                <span className="text-border">·</span>
                <span>
                  Sensex{" "}
                  <strong className="text-foreground">
                    {screenerData.benchmarks.sensex.last.toLocaleString("en-IN", {
                      maximumFractionDigits: 0,
                    })}
                  </strong>{" "}
                  <span
                    className={
                      screenerData.benchmarks.sensex.changePct == null
                        ? "text-muted-foreground"
                        : screenerData.benchmarks.sensex.changePct >= 0
                          ? "text-success"
                          : "text-danger"
                    }
                  >
                    ({screenerData.benchmarks.sensex.changePct == null
                      ? "—"
                      : `${screenerData.benchmarks.sensex.changePct >= 0 ? "+" : ""}${screenerData.benchmarks.sensex.changePct.toFixed(2)}%`})
                  </span>
                </span>
              </div>
            )}

            <button
              type="button"
              onClick={() => void loadScreener()}
              disabled={screenerLoading}
              className="inline-flex items-center gap-1 rounded-md border border-border bg-background px-2.5 py-1 text-xs font-medium text-foreground transition-colors hover:bg-muted disabled:opacity-50 whitespace-nowrap shrink-0"
            >
              <RefreshCw
                className={cn("h-3 w-3", screenerLoading && "animate-spin")}
                aria-hidden="true"
              />
              <span>Refresh NSE</span>
            </button>

            <button
              type="button"
              onClick={() => setShowScreener((v) => !v)}
              className="rounded-md border border-border bg-background px-2.5 py-1 text-xs font-medium text-muted-foreground hover:text-foreground whitespace-nowrap shrink-0"
            >
              {showScreener ? "Hide" : "Show"}
            </button>
          </div>
        </div>

        {showScreener && (
          <>
            <div className="flex flex-wrap items-center gap-1.5 border-t border-border/60 pt-2.5">
              {[
                "ALL",
                "Top Gainers",
                "Top Losers",
                "Volume Shockers",
                "Gap-Up / Gap-Down",
                "52W High / Low",
              ].map((bucket) => (
                <button
                  key={bucket}
                  type="button"
                  onClick={() => setScreenerBucketFilter(bucket)}
                  aria-pressed={screenerBucketFilter === bucket}
                  className={cn(
                    "rounded border px-2 py-0.5 text-[11px] font-medium transition-colors whitespace-nowrap shrink-0",
                    screenerBucketFilter === bucket
                      ? "border-primary/50 bg-primary/10 text-primary"
                      : "border-border/70 bg-background text-muted-foreground hover:text-foreground",
                  )}
                >
                  {bucket === "ALL" ? "All Active NSE" : bucket}
                </button>
              ))}
            </div>

            {screenerError ? (
              <div className="flex items-center justify-between gap-2 rounded-md border border-danger/35 bg-danger/5 px-3 py-2 text-xs">
                <span className="text-foreground">{screenerError}</span>
                <button
                  type="button"
                  onClick={() => void loadScreener()}
                  className="rounded border border-border bg-card px-2 py-0.5 text-[11px] font-medium hover:bg-muted"
                >
                  Retry
                </button>
              </div>
            ) : screenerLoading && !screenerData ? (
              <div className="space-y-2 py-2">
                {Array.from({ length: 4 }).map((_, idx) => (
                  <div key={idx} className="h-8 animate-pulse rounded bg-muted/40" />
                ))}
              </div>
            ) : screenerItems.length === 0 ? (
              <p className="py-4 text-center text-xs text-muted-foreground">
                No NSE equities match this screener bucket right now.
              </p>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-xs">
                  <thead>
                    <tr className="border-b border-border/70 text-[11px] text-muted-foreground">
                      <th className="py-2 pr-3 text-left font-medium">Stock (NSE)</th>
                      <th className="py-2 pr-3 text-left font-medium">Sector</th>
                      <th className="py-2 pr-3 text-right font-medium">LTP (₹)</th>
                      <th className="py-2 pr-3 text-right font-medium">1D %</th>
                      <th className="py-2 pr-3 text-right font-medium">Gap %</th>
                      <th className="py-2 pr-3 text-right font-medium">ATR 14D</th>
                      <th className="py-2 pr-3 text-right font-medium">Volume</th>
                      <th className="py-2 pr-3 text-left font-medium">Bucket</th>
                      <th className="py-2 text-right font-medium">Funnel</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/50">
                    {screenerItems.map((item) => {
                      const inFunnel = existingSymbolSet.has(item.symbol.toUpperCase());
                      const isImporting =
                        importingSymbol?.toUpperCase() === item.symbol.toUpperCase();
                      return (
                        <tr key={item.symbol} className="hover:bg-muted/35 transition-colors">
                          <td className="py-2 pr-3">
                            <button
                              type="button"
                              onClick={() => onSelectChartSymbol?.(item.symbol)}
                              className="inline-flex items-center gap-1 font-mono font-semibold text-foreground hover:text-primary hover:underline transition-colors text-left"
                              title={`Open 5m candlestick chart for ${item.symbol}`}
                            >
                              <CandlestickIcon className="h-3 w-3 text-primary/70 shrink-0" aria-hidden="true" />
                              <span>{item.symbol}</span>
                            </button>
                            <div className="truncate text-[10px] text-muted-foreground max-w-[140px]">
                              {item.name}
                            </div>
                          </td>
                          <td className="py-2 pr-3 text-[11px] text-muted-foreground whitespace-nowrap">
                            {item.sector}
                          </td>
                          <td className="py-2 pr-3 text-right font-mono tabular-nums font-semibold text-foreground whitespace-nowrap">
                            {item.formattedPrice}
                          </td>
                          <td
                            className={cn(
                              "py-2 pr-3 text-right font-mono tabular-nums font-medium whitespace-nowrap",
                              item.dayChangePct >= 0 ? "text-success" : "text-danger",
                            )}
                          >
                            {item.dayChangePct >= 0 ? "+" : ""}
                            {item.dayChangePct.toFixed(2)}%
                          </td>
                          <td
                            className={cn(
                              "py-2 pr-3 text-right font-mono tabular-nums whitespace-nowrap",
                              item.gapPct >= 0 ? "text-success" : "text-danger",
                            )}
                          >
                            {item.gapPct >= 0 ? "+" : ""}
                            {item.gapPct.toFixed(2)}%
                          </td>
                          <td className="py-2 pr-3 text-right font-mono tabular-nums text-foreground whitespace-nowrap">
                            {item.atrPctOfPrice.toFixed(2)}%
                          </td>
                          <td className="py-2 pr-3 text-right font-mono tabular-nums text-muted-foreground whitespace-nowrap">
                            {formatIndianNumber(item.latestVolume)}{" "}
                            <span className="text-[10px] text-foreground">
                              ({item.volumeRatio.toFixed(1)}×)
                            </span>
                          </td>
                          <td className="py-2 pr-3 font-mono text-[10px] text-muted-foreground whitespace-nowrap">
                            {item.bucket}
                          </td>
                          <td className="py-2 text-right whitespace-nowrap">
                            {onImportScreenerStock ? (
                              <button
                                type="button"
                                disabled={inFunnel || isImporting}
                                onClick={() => onImportScreenerStock(item)}
                                className={cn(
                                  "rounded border px-2 py-1 text-[11px] font-medium transition-colors whitespace-nowrap shrink-0",
                                  inFunnel
                                    ? "border-border/40 bg-muted/50 text-muted-foreground cursor-default"
                                    : "border-primary/40 bg-primary/10 text-primary hover:bg-primary/15",
                                )}
                              >
                                {inFunnel ? "In Funnel ✓" : isImporting ? "Importing…" : "+ Import"}
                              </button>
                            ) : null}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
      </section>

      {/* Prominent No-Trade Day State when 0 stocks pass all 5 gates */}
      {isNoTrade && (
        <div
          role="status"
          className="rounded-lg border border-warning/50 bg-warning/10 p-4 flex items-start gap-3"
        >
          <ShieldCheck className="mt-0.5 h-5 w-5 shrink-0 text-warning" aria-hidden="true" />
          <div>
            <h3 className="text-sm font-semibold text-foreground">
              Cash Is a Position — No-Trade Day (0 / {state.candidates.length} Passed All 5 Gates)
            </h3>
            <p className="mt-0.5 text-xs text-muted-foreground">
              None of today&apos;s raw candidates satisfied Liquidity, Volatility, Restrictions, Fresh Catalyst, and Technical Setup simultaneously. Do not lower your standards to force a trade.
            </p>
          </div>
        </div>
      )}

      {/* Candidate 5-Gate Evaluation Cards */}
      {filteredCandidates.length === 0 ? (
        <div className="rounded-lg border border-border/70 bg-card p-10 text-center text-xs text-muted-foreground">
          No candidates match this filter view. Click &ldquo;Add Raw Candidate&rdquo; or pick a liquid peer from the Daily Routine Sector Heatmap.
        </div>
      ) : (
        <div className="space-y-4">
          {filteredCandidates.map(({ candidate, evalResult }) => {
            const { filters, summary } = evalResult;
            const inWatchlist =
              candidate.status === "FINAL_WATCHLIST" || candidate.status === "ACTIVE_TRADE";
            const capReached = watchlistCount >= MAX_WATCHLIST_CAP && !inWatchlist;

            return (
              <article
                key={candidate.id}
                className={cn(
                  "rounded-lg border bg-card p-4 space-y-3",
                  summary.autoRejected
                    ? "border-danger/40"
                    : summary.allPassed
                      ? "border-success/45"
                      : "border-border/70",
                )}
              >
                {/* Card Header */}
                <div className="flex flex-wrap items-start justify-between gap-3 border-b border-border/60 pb-3">
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={() => onSelectChartSymbol?.(candidate.symbol)}
                        className="inline-flex items-center gap-1 font-mono text-sm font-bold text-foreground hover:text-primary hover:underline transition-colors"
                        title={`Open 5m candlestick chart for ${candidate.symbol}`}
                      >
                        <CandlestickIcon className="h-3.5 w-3.5 text-primary/80 shrink-0" aria-hidden="true" />
                        <span>{candidate.symbol}</span>
                      </button>
                      <span className="text-xs text-muted-foreground">{candidate.sector}</span>
                      <span className="text-border">·</span>
                      <span className="font-mono text-xs font-semibold tabular-nums text-foreground">
                        {formatInr(candidate.currentPrice, 2)}
                      </span>
                      <span
                        className={cn(
                          "font-mono text-xs font-semibold tabular-nums",
                          candidate.dayChangePct >= 0 ? "text-success" : "text-danger",
                        )}
                      >
                        {candidate.dayChangePct >= 0 ? "+" : ""}
                        {candidate.dayChangePct.toFixed(1)}%
                      </span>
                      <span className="rounded border border-border/70 bg-background px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
                        {candidate.source}
                      </span>
                    </div>
                    <p className="mt-0.5 text-[11px] text-muted-foreground">{candidate.name}</p>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    {/* Automatic Status Badge */}
                    {summary.autoRejected ? (
                      <span className="inline-flex items-center gap-1 rounded border border-danger/40 bg-danger/10 px-2 py-0.5 font-mono text-[11px] font-semibold text-danger">
                        <XCircle className="h-3.5 w-3.5" aria-hidden="true" />
                        AUTO-REJECT ({summary.passedCount}/5)
                      </span>
                    ) : summary.allPassed ? (
                      <span className="inline-flex items-center gap-1 rounded border border-success/40 bg-success/10 px-2 py-0.5 font-mono text-[11px] font-semibold text-success">
                        <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                        PASS (5/5)
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 rounded border border-warning/40 bg-warning/10 px-2 py-0.5 font-mono text-[11px] font-semibold text-warning">
                        <ShieldAlert className="h-3.5 w-3.5" aria-hidden="true" />
                        RAW · DO NOT TRADE ({summary.passedCount}/5)
                      </span>
                    )}

                    {onRefreshCandidate && (
                      <button
                        type="button"
                        disabled={refreshingCandidateId === candidate.id}
                        onClick={() => onRefreshCandidate(candidate.id)}
                        title="Refresh live 5m VWAP, ORB, 15m ATR, OLS Beta & NSE news"
                        className="inline-flex items-center gap-1 rounded-md border border-border/70 bg-background px-2 py-1 text-[11px] font-medium text-muted-foreground hover:border-primary/40 hover:text-foreground disabled:opacity-50"
                      >
                        <RefreshCw
                          className={cn(
                            "h-3 w-3",
                            refreshingCandidateId === candidate.id && "animate-spin",
                          )}
                          aria-hidden="true"
                        />
                        <span>{refreshingCandidateId === candidate.id ? "Syncing…" : "Refresh Live"}</span>
                      </button>
                    )}

                    {inWatchlist ? (
                      <button
                        type="button"
                        onClick={() => onRemoveFromWatchlist(candidate.id)}
                        className="rounded-md border border-primary/40 bg-primary/10 px-2.5 py-1 text-xs font-medium text-primary hover:bg-primary/20"
                      >
                        In Watchlist ✓ (Remove)
                      </button>
                    ) : (
                      <button
                        type="button"
                        disabled={summary.autoRejected || !summary.allPassed || capReached}
                        onClick={() => onPromoteToWatchlist(candidate.id)}
                        title={
                          capReached
                            ? "Watchlist cap reached (max 5 stocks)"
                            : !summary.allPassed
                              ? "Stock must pass all 5 gates before shortlisting"
                              : "Move to Final Watchlist"
                        }
                        className="rounded-md bg-primary px-2.5 py-1 text-xs font-medium text-primary-foreground hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-40"
                      >
                        {capReached ? "Cap Reached (5/5)" : "Promote to Watchlist"}
                      </button>
                    )}

                    <button
                      type="button"
                      onClick={() => onRemoveCandidate(candidate.id)}
                      aria-label={`Remove ${candidate.symbol}`}
                      className="rounded-md border border-border/70 p-1.5 text-muted-foreground hover:border-danger/40 hover:text-danger"
                    >
                      <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                    </button>
                  </div>
                </div>

                {/* Auto-Reject & Contextual Warnings */}
                {(summary.autoRejectReasons.length > 0 || summary.warnings.length > 0) && (
                  <div className="space-y-1.5">
                    {summary.autoRejectReasons.map((reason) => (
                      <div
                        key={reason}
                        className="flex items-center gap-2 rounded bg-danger/10 px-2.5 py-1.5 text-xs text-danger"
                      >
                        <XCircle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                        <span>{reason}</span>
                      </div>
                    ))}
                    {summary.warnings.map((warn) => (
                      <div
                        key={warn}
                        className="flex items-center gap-2 rounded bg-warning/10 px-2.5 py-1.5 text-xs text-warning"
                      >
                        <AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                        <span>{warn}</span>
                      </div>
                    ))}
                  </div>
                )}

                {/* 5-Gate Interactive Evaluation Matrix */}
                <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-5">
                  {/* Gate 1: Liquidity */}
                  <div
                    className={cn(
                      "rounded-md border p-2.5 space-y-2 text-xs",
                      filters.liquidity.passed
                        ? "border-success/35 bg-success/5"
                        : "border-danger/40 bg-danger/5",
                    )}
                  >
                    <div className="flex items-center justify-between font-semibold">
                      <span>1. Liquidity</span>
                      <span className={filters.liquidity.passed ? "text-success" : "text-danger"}>
                        {filters.liquidity.passed ? "PASS" : "REJECT"}
                      </span>
                    </div>
                    <div>
                      <label className="block text-[10px] text-muted-foreground">
                        Avg Daily Vol ({formatIndianNumber(filters.liquidity.avgDailyVolume)})
                      </label>
                      <input
                        type="number"
                        min={0}
                        step={5000}
                        value={filters.liquidity.avgDailyVolume}
                        onChange={(e) =>
                          onUpdateCandidate(candidate.id, (prev) => ({
                            ...prev,
                            filters: {
                              ...prev.filters,
                              liquidity: {
                                ...prev.filters.liquidity,
                                avgDailyVolume: Math.max(0, Number(e.target.value) || 0),
                              },
                            },
                          }))
                        }
                        className="mt-0.5 w-full rounded border border-border bg-background px-2 py-1 font-mono text-[11px] tabular-nums"
                      />
                    </div>
                    <div className="grid grid-cols-2 gap-1.5">
                      <div>
                        <label className="block text-[10px] text-muted-foreground">Bid (₹)</label>
                        <input
                          type="number"
                          step="0.05"
                          value={filters.liquidity.bidPrice}
                          onChange={(e) =>
                            onUpdateCandidate(candidate.id, (prev) => ({
                              ...prev,
                              filters: {
                                ...prev.filters,
                                liquidity: {
                                  ...prev.filters.liquidity,
                                  bidPrice: Math.max(0, Number(e.target.value) || 0),
                                },
                              },
                            }))
                          }
                          className="mt-0.5 w-full rounded border border-border bg-background px-1.5 py-1 font-mono text-[11px] tabular-nums"
                        />
                      </div>
                      <div>
                        <label className="block text-[10px] text-muted-foreground">Ask (₹)</label>
                        <input
                          type="number"
                          step="0.05"
                          value={filters.liquidity.askPrice}
                          onChange={(e) =>
                            onUpdateCandidate(candidate.id, (prev) => ({
                              ...prev,
                              filters: {
                                ...prev.filters,
                                liquidity: {
                                  ...prev.filters.liquidity,
                                  askPrice: Math.max(0, Number(e.target.value) || 0),
                                },
                              },
                            }))
                          }
                          className="mt-0.5 w-full rounded border border-border bg-background px-1.5 py-1 font-mono text-[11px] tabular-nums"
                        />
                      </div>
                    </div>
                    <div className="font-mono text-[10px] text-muted-foreground">
                      Spread: <strong className="text-foreground">₹{filters.liquidity.spread.toFixed(2)}</strong>{" "}
                      ({filters.liquidity.spread / Math.max(1, candidate.currentPrice) <= 0.0025 ? "Tight" : "Wide slippage"})
                    </div>
                  </div>

                  {/* Gate 2: Volatility */}
                  <div
                    className={cn(
                      "rounded-md border p-2.5 space-y-2 text-xs",
                      filters.volatility.passed
                        ? "border-success/35 bg-success/5"
                        : "border-danger/40 bg-danger/5",
                    )}
                  >
                    <div className="flex items-center justify-between font-semibold">
                      <span>2. Volatility</span>
                      <span className={filters.volatility.passed ? "text-success" : "text-danger"}>
                        {filters.volatility.passed ? "PASS" : "REJECT"}
                      </span>
                    </div>
                    <div className="grid grid-cols-2 gap-1.5">
                      <div>
                        <label className="block text-[10px] text-muted-foreground">ATR (14, ₹)</label>
                        <input
                          type="number"
                          step="0.1"
                          min="0.1"
                          value={filters.volatility.atr14}
                          onChange={(e) =>
                            onUpdateCandidate(candidate.id, (prev) => ({
                              ...prev,
                              filters: {
                                ...prev.filters,
                                volatility: {
                                  ...prev.filters.volatility,
                                  atr14: Math.max(0.1, Number(e.target.value) || 0.1),
                                },
                              },
                            }))
                          }
                          className="mt-0.5 w-full rounded border border-border bg-background px-1.5 py-1 font-mono text-[11px] tabular-nums"
                        />
                      </div>
                      <div>
                        <label className="block text-[10px] text-muted-foreground">Timeframe</label>
                        <select
                          value={filters.volatility.atrTimeframe}
                          onChange={(e) =>
                            onUpdateCandidate(candidate.id, (prev) => ({
                              ...prev,
                              filters: {
                                ...prev.filters,
                                volatility: {
                                  ...prev.filters.volatility,
                                  atrTimeframe: e.target.value as AtrTimeframe,
                                },
                              },
                            }))
                          }
                          className="mt-0.5 w-full rounded border border-border bg-background px-1 py-1 text-[11px]"
                        >
                          <option value="Daily">Daily</option>
                          <option value="15m">15-min</option>
                        </select>
                      </div>
                    </div>
                    <div className="grid grid-cols-2 gap-1.5 items-end">
                      <div>
                        <label className="block text-[10px] text-muted-foreground">Beta vs Nifty</label>
                        <input
                          type="number"
                          step="0.05"
                          value={filters.volatility.beta ?? ""}
                          onChange={(e) =>
                            onUpdateCandidate(candidate.id, (prev) => ({
                              ...prev,
                              filters: {
                                ...prev.filters,
                                volatility: {
                                  ...prev.filters.volatility,
                                  beta: Number(e.target.value) || 0,
                                },
                              },
                            }))
                          }
                          className="mt-0.5 w-full rounded border border-border bg-background px-1.5 py-1 font-mono text-[11px] tabular-nums"
                        />
                      </div>
                      <div className="rounded border border-border/60 bg-background px-1.5 py-1 font-mono text-[10px] tabular-nums">
                        ATR%:{" "}
                        <strong
                          className={
                            filters.volatility.atrPctOfPrice >= 1.5 &&
                            filters.volatility.atrPctOfPrice <= 2.2
                              ? "text-success"
                              : "text-foreground"
                          }
                        >
                          {filters.volatility.atrPctOfPrice.toFixed(2)}%
                        </strong>
                      </div>
                    </div>
                    <div className="text-[10px] text-muted-foreground">
                      Sweet spot: 1.5%–2.0% Daily ATR · Beta &gt; 1.0
                    </div>
                    {candidate.intradaySnapshot?.atr15m != null && candidate.intradaySnapshot.atr15m > 0 && (
                      <div className="font-mono text-[10px] text-foreground">
                        15m ATR: <strong>{formatInr(candidate.intradaySnapshot.atr15m, 2)}</strong> (
                        {candidate.intradaySnapshot.atr15mPct?.toFixed(2)}%)
                        {candidate.intradaySnapshot.olsBeta != null
                          ? ` · OLS β ${candidate.intradaySnapshot.olsBeta.toFixed(2)}`
                          : ""}
                      </div>
                    )}
                  </div>

                  {/* Gate 3: Risk Restrictions (Avoid List) */}
                  <div
                    className={cn(
                      "rounded-md border p-2.5 space-y-1.5 text-xs",
                      filters.restrictions.passed
                        ? "border-success/35 bg-success/5"
                        : "border-danger/40 bg-danger/5",
                    )}
                  >
                    <div className="flex items-center justify-between font-semibold">
                      <span>3. Avoid List</span>
                      <span className={filters.restrictions.passed ? "text-success" : "text-danger"}>
                        {filters.restrictions.passed ? "CLEAR" : "REJECT"}
                      </span>
                    </div>
                    <label className="flex items-center gap-1.5 text-[11px]">
                      <input
                        type="checkbox"
                        checked={filters.restrictions.isCircuitProne ?? false}
                        onChange={(e) =>
                          onUpdateCandidate(candidate.id, (prev) => ({
                            ...prev,
                            filters: {
                              ...prev.filters,
                              restrictions: {
                                ...prev.filters.restrictions,
                                isCircuitProne: e.target.checked,
                              },
                            },
                          }))
                        }
                      />
                      <span>Circuit-Prone (UC/LC)</span>
                    </label>
                    <label className="flex items-center gap-1.5 text-[11px]">
                      <input
                        type="checkbox"
                        checked={filters.restrictions.isT2T ?? false}
                        onChange={(e) =>
                          onUpdateCandidate(candidate.id, (prev) => ({
                            ...prev,
                            filters: {
                              ...prev.filters,
                              restrictions: {
                                ...prev.filters.restrictions,
                                isT2T: e.target.checked,
                              },
                            },
                          }))
                        }
                      />
                      <span>T2T (Delivery Only)</span>
                    </label>
                    <label className="flex items-center gap-1.5 text-[11px]">
                      <input
                        type="checkbox"
                        checked={filters.restrictions.isLowFreeFloat ?? false}
                        onChange={(e) =>
                          onUpdateCandidate(candidate.id, (prev) => ({
                            ...prev,
                            filters: {
                              ...prev.filters,
                              restrictions: {
                                ...prev.filters.restrictions,
                                isLowFreeFloat: e.target.checked,
                              },
                            },
                          }))
                        }
                      />
                      <span>Low Free-Float</span>
                    </label>
                    <label className="flex items-center gap-1.5 text-[11px] border-t border-border/50 pt-1">
                      <input
                        type="checkbox"
                        checked={filters.restrictions.corporateActionVerified ?? false}
                        onChange={(e) =>
                          onUpdateCandidate(candidate.id, (prev) => ({
                            ...prev,
                            filters: {
                              ...prev.filters,
                              restrictions: {
                                ...prev.filters.restrictions,
                                corporateActionVerified: e.target.checked,
                              },
                            },
                          }))
                        }
                      />
                      <span>Split / Bonus Verified</span>
                    </label>
                  </div>

                  {/* Gate 4: Catalyst */}
                  <div
                    className={cn(
                      "rounded-md border p-2.5 space-y-2 text-xs",
                      filters.catalyst.passed
                        ? "border-success/35 bg-success/5"
                        : "border-warning/40 bg-warning/5",
                    )}
                  >
                    <div className="flex items-center justify-between font-semibold">
                      <span>4. Catalyst</span>
                      <span className={filters.catalyst.passed ? "text-success" : "text-warning"}>
                        {filters.catalyst.passed ? "FRESH" : "MISSING"}
                      </span>
                    </div>
                    <select
                      aria-label="Catalyst type"
                      value={filters.catalyst.type}
                      onChange={(e) =>
                        onUpdateCandidate(candidate.id, (prev) => ({
                          ...prev,
                          filters: {
                            ...prev.filters,
                            catalyst: {
                              ...prev.filters.catalyst,
                              type: e.target.value as CatalystType,
                            },
                          },
                        }))
                      }
                      className="w-full rounded border border-border bg-background px-1.5 py-1 text-[11px]"
                    >
                      <option value="Quarterly Results">Quarterly Results</option>
                      <option value="Sector News">Sector News</option>
                      <option value="Global Cues">Global Cues</option>
                      <option value="None">None</option>
                    </select>
                    <label className="flex items-start gap-1.5 text-[11px] leading-snug">
                      <input
                        type="checkbox"
                        checked={filters.catalyst.isFreshNews}
                        onChange={(e) =>
                          onUpdateCandidate(candidate.id, (prev) => ({
                            ...prev,
                            filters: {
                              ...prev.filters,
                              catalyst: {
                                ...prev.filters.catalyst,
                                isFreshNews: e.target.checked,
                              },
                            },
                          }))
                        }
                        className="mt-0.5"
                      />
                      <span>Fresh news (not already priced in)?</span>
                    </label>
                    <p className="line-clamp-2 text-[10px] text-muted-foreground">
                      {filters.catalyst.description}
                    </p>
                    {candidate.intradaySnapshot?.newsHeadlines &&
                      candidate.intradaySnapshot.newsHeadlines.length > 0 && (
                        <ul className="space-y-0.5 border-t border-border/50 pt-1">
                          {candidate.intradaySnapshot.newsHeadlines.slice(0, 2).map((hl, idx) => (
                            <li key={idx} className="truncate text-[10px] text-foreground/85">
                              {hl.url ? (
                                <a
                                  href={hl.url}
                                  target="_blank"
                                  rel="noreferrer"
                                  className="hover:text-primary hover:underline"
                                >
                                  • {hl.title}
                                </a>
                              ) : (
                                <span>• {hl.title}</span>
                              )}
                            </li>
                          ))}
                        </ul>
                      )}
                  </div>

                  {/* Gate 5: Technical Setup */}
                  <div
                    className={cn(
                      "rounded-md border p-2.5 space-y-2 text-xs",
                      filters.technicalSetup.passed
                        ? "border-success/35 bg-success/5"
                        : "border-warning/40 bg-warning/5",
                    )}
                  >
                    <div className="flex items-center justify-between font-semibold">
                      <span>5. Technicals</span>
                      <span
                        className={filters.technicalSetup.passed ? "text-success" : "text-warning"}
                      >
                        {filters.technicalSetup.passed ? "ALIGNED" : "WAIT"}
                      </span>
                    </div>
                    <select
                      aria-label="VWAP behavior"
                      value={filters.technicalSetup.vwapStatus}
                      onChange={(e) =>
                        onUpdateCandidate(candidate.id, (prev) => ({
                          ...prev,
                          filters: {
                            ...prev.filters,
                            technicalSetup: {
                              ...prev.filters.technicalSetup,
                              vwapStatus: e.target.value as VwapStatus,
                            },
                          },
                        }))
                      }
                      className="w-full rounded border border-border bg-background px-1.5 py-1 text-[11px]"
                    >
                      <option value="Above VWAP (Support Holding)">Above VWAP (Bullish)</option>
                      <option value="Below VWAP (Resistance Rejecting)">Below VWAP (Bearish)</option>
                      <option value="Choppy Around VWAP">Choppy Around VWAP</option>
                    </select>

                    <div className="flex items-center gap-1.5">
                      <select
                        aria-label="ORB timeframe"
                        value={filters.technicalSetup.orbTimeframe}
                        onChange={(e) =>
                          onUpdateCandidate(candidate.id, (prev) => ({
                            ...prev,
                            filters: {
                              ...prev.filters,
                              technicalSetup: {
                                ...prev.filters.technicalSetup,
                                orbTimeframe: e.target.value as "15m" | "30m",
                              },
                            },
                          }))
                        }
                        className="rounded border border-border bg-background px-1.5 py-1 text-[11px]"
                      >
                        <option value="15m">15m ORB</option>
                        <option value="30m">30m ORB</option>
                      </select>
                      <label className="flex items-center gap-1 text-[11px]">
                        <input
                          type="checkbox"
                          checked={filters.technicalSetup.orbBreakoutWithVolume}
                          onChange={(e) =>
                            onUpdateCandidate(candidate.id, (prev) => ({
                              ...prev,
                              filters: {
                                ...prev.filters,
                                technicalSetup: {
                                  ...prev.filters.technicalSetup,
                                  orbBreakoutWithVolume: e.target.checked,
                                },
                              },
                            }))
                          }
                        />
                        <span>Vol Confirm</span>
                      </label>
                    </div>

                    <select
                      aria-label="Relative strength vs Nifty"
                      value={filters.technicalSetup.relativeStrengthVsNifty}
                      onChange={(e) =>
                        onUpdateCandidate(candidate.id, (prev) => ({
                          ...prev,
                          filters: {
                            ...prev.filters,
                            technicalSetup: {
                              ...prev.filters.technicalSetup,
                              relativeStrengthVsNifty: e.target.value as RelativeStrengthStatus,
                            },
                          },
                        }))
                      }
                      className="w-full rounded border border-border bg-background px-1.5 py-1 text-[11px]"
                    >
                      <option value="Strong Outperformer">Strong Outperformer vs Nifty</option>
                      <option value="Strong Underperformer">Strong Underperformer vs Nifty</option>
                      <option value="In-Line / Weak">In-Line / Weak</option>
                    </select>
                    {candidate.intradaySnapshot?.vwap != null && (
                      <div className="rounded border border-border/50 bg-background/70 px-1.5 py-1 font-mono text-[10px] text-muted-foreground space-y-0.5">
                        <div>
                          VWAP <strong className="text-foreground">{formatInr(candidate.intradaySnapshot.vwap, 2)}</strong>
                          {candidate.intradaySnapshot.breakoutVolumeMultiple != null
                            ? ` · Vol ${candidate.intradaySnapshot.breakoutVolumeMultiple.toFixed(1)}×`
                            : ""}
                        </div>
                        {candidate.intradaySnapshot.orb15High != null && candidate.intradaySnapshot.orb15Low != null && (
                          <div>
                            {filters.technicalSetup.orbTimeframe} ORB:{" "}
                            <strong className="text-foreground">
                              {formatInr(
                                filters.technicalSetup.orbTimeframe === "30m"
                                  ? (candidate.intradaySnapshot.orb30Low ?? candidate.intradaySnapshot.orb15Low)
                                  : candidate.intradaySnapshot.orb15Low,
                                2,
                              )}
                              –
                              {formatInr(
                                filters.technicalSetup.orbTimeframe === "30m"
                                  ? (candidate.intradaySnapshot.orb30High ?? candidate.intradaySnapshot.orb15High)
                                  : candidate.intradaySnapshot.orb15High,
                                2,
                              )}
                            </strong>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}

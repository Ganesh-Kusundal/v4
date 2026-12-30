import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  BookOpenCheck,
  Calculator,
  LayoutDashboard,
  RefreshCw,
  Target,
} from "lucide-react";
import { toast } from "sonner";
import { IntradayChartSidecar } from "@/components/intraday/IntradayChartSidecar";
import { LiveDeskView } from "@/components/intraday/LiveDeskView";
import { ProcessJournalTab } from "@/components/intraday/ProcessJournalTab";
import { NsePreOpenCheck } from "@/components/intraday/NsePreOpenCheck";
import {
  failedGates,
  isOnWatchlist,
  PendingCandidates,
  SelectionLog,
  type Vouched,
} from "@/components/intraday/SelectionDesk";
import { WatchlistSizerTab } from "@/components/intraday/WatchlistSizerTab";
import { useLiveQuotes, type LiveTickQuote } from "@/hooks/useLiveQuotes";
import { isNseMarketHours, useSmartPolling } from "@/hooks/useSmartPolling";
import { api, ApiError } from "@/lib/api";
import { quoteFromPayload } from "@/lib/reducers";
import {
  cancelIntradayOrder,
  confirmIntradayOrder,
  fetchIndianHeatmap,
  fetchIndianScreener,
  fetchIntradayBreadth,
  fetchIntradayWorkspace,
  importIndianCandidateFromMarket,
  MAX_WATCHLIST_CAP,
  proposeIntradayOrder,
  refreshIndianCandidates,
  saveIntradayWorkspace,
  syncIntradayHeatmap,
  WorkspaceConflictError,
  type StockCandidate,
  type IndianMarketHeatmapResponse,
  type IndianScreenerItem,
  type IndianScreenerResponse,
  type IntradayEdgeState,
  type IntradayMarketBreadthSnapshot,
  type IntradayWorkspacePayload,
  type JournalEntry,
  type PositionPlan,
} from "@/lib/intradayEdge";
import { overlayBenchmark } from "@/lib/liveIndices";
import { cn } from "@/lib/utils";
import { toDisplaySymbol } from "../../shared/symbols.ts";

type ActiveTab = "desk" | "watchlist" | "journal";

/** Say whether the desk kept the stock on the watchlist; true when it did. */
function reportAdd(symbol: string, saved: StockCandidate | undefined, added: string): boolean {
  if (isOnWatchlist(saved)) {
    toast.success(added);
    return true;
  }
  const failed = saved ? failedGates(saved) : [];
  toast.warning(
    `${symbol} was not added: the desk rejected it${failed.length ? ` (fails ${failed.join(", ")})` : ""}.`,
  );
  return false;
}

export function IntradayEdge() {
  const [workspace, setWorkspace] = useState<IntradayWorkspacePayload | null>(null);
  const [heatmap, setHeatmap] = useState<IndianMarketHeatmapResponse | null>(null);
  const [screener, setScreener] = useState<IndianScreenerResponse | null>(null);
  const [screenerLoading, setScreenerLoading] = useState(true);
  const [screenerError, setScreenerError] = useState<string | null>(null);
  const [marketBreadth, setMarketBreadth] = useState<IntradayMarketBreadthSnapshot | null>(null);
  const [syncingHeatmap, setSyncingHeatmap] = useState(false);
  const [pinnedBusySymbol, setPinnedBusySymbol] = useState<string | null>(null);
  const [chartSymbol, setChartSymbol] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<ActiveTab>("desk");
  const [liveEnabled, setLiveEnabled] = useState(true);
  const [lastSyncedAt, setLastSyncedAt] = useState<number | null>(null);
  const latestReqRef = useRef(0);
  const refreshSeqRef = useRef(0);
  const workspaceVersionRef = useRef(0);
  const workspaceRef = useRef<IntradayWorkspacePayload | null>(null);
  workspaceRef.current = workspace;

  const loadScreenerData = useCallback(async (opts: { silent?: boolean } = {}) => {
    if (!opts.silent) setScreenerLoading(true);
    setScreenerError(null);
    try {
      const res = await fetchIndianScreener();
      setScreener(res);
      setLastSyncedAt(Date.now());
    } catch (err: unknown) {
      if (!opts.silent) {
        setScreenerError(
          err instanceof Error ? err.message : "Unable to load NSE liquid equities screener.",
        );
      }
    } finally {
      if (!opts.silent) setScreenerLoading(false);
    }
  }, []);

  // Hydrate workspace and kick off internal live data feeds on mount
  useEffect(() => {
    let active = true;

    const init = async () => {
      // Server desk projection wins on load; no browser-storage copy.
      const initial = await fetchIntradayWorkspace();
      if (!active) return;
      setWorkspace(initial);
    };

    void init().catch(() => {
      if (active) {
        toast.error("Unable to connect to Intraday Edge backend service.");
      }
    });

    void loadScreenerData();

    void fetchIndianHeatmap()
      .then((res) => {
        if (active) {
          setHeatmap(res);
          setLastSyncedAt(Date.now());
        }
      })
      .catch(() => {
        // Optional live sector & benchmark header
      });

    void fetchIntradayBreadth()
      .then((res) => {
        if (active) setMarketBreadth(res);
      })
      .catch(() => {
        // Optional breadth telemetry
      });

    return () => {
      active = false;
    };
  }, [loadScreenerData]);

  // A stale revision (409) or a refused edit (422): show why, then reload the server's view.
  const recoverFromSaveError = useCallback((err: unknown): boolean => {
    const conflict = err instanceof WorkspaceConflictError;
    if (!conflict && !(err instanceof ApiError && err.status === 422)) return false;
    toast.warning(
      conflict ? "Workspace changed elsewhere. Reloaded the latest; please redo your last change." : err.message,
    );
    latestReqRef.current += 1;
    workspaceVersionRef.current += 1;
    void fetchIntradayWorkspace().then(setWorkspace).catch(() => {});
    return true;
  }, []);

  const commitState = useCallback(
    (updater: (prev: IntradayEdgeState) => IntradayEdgeState) => {
      // Not inside a setState updater: StrictMode double-runs those and would PUT twice.
      const prevWorkspace = workspaceRef.current;
      if (!prevWorkspace) return;
      const draftState = updater(prevWorkspace.state);
      if (draftState === prevWorkspace.state) return;
      workspaceVersionRef.current += 1;
      const reqId = ++latestReqRef.current;
      const next = { ...prevWorkspace, state: draftState };
      workspaceRef.current = next; // back-to-back edits build on this one, not the last render
      setWorkspace(next);

      void saveIntradayWorkspace(draftState)
        .then((serverPayload) => {
          if (reqId !== latestReqRef.current) return;
          setWorkspace(serverPayload);
        })
        .catch((err) => {
          // Else keep the optimistic draft visible if network hiccups
          recoverFromSaveError(err);
        });
    },
    [recoverFromSaveError],
  );

  const handleSyncHeatmap = async () => {
    setSyncingHeatmap(true);
    try {
      const { workspace: synced, heatmap: nextHeatmap } = await syncIntradayHeatmap();
      latestReqRef.current += 1;
      workspaceVersionRef.current += 1;
      setWorkspace(synced);
      setHeatmap(nextHeatmap);
      setLastSyncedAt(Date.now());
    } catch {
      toast.error("Unable to refresh live NSE sectors.");
    } finally {
      setSyncingHeatmap(false);
    }
  };

  const handleQuickWatchlist = async (item: IndianScreenerItem) => {
    const clean = toDisplaySymbol(item.symbol);
    const currentWatchlist = (workspace?.state.candidates ?? []).filter(
      (c) => c.status === "FINAL_WATCHLIST" || c.status === "ACTIVE_TRADE",
    );
    const existingWatch = currentWatchlist.find(
      (c) => toDisplaySymbol(c.symbol) === clean,
    );
    if (existingWatch) {
      toast.info(`${clean} is already in Watchlist & Sizer.`);
      return;
    }
    if (currentWatchlist.length >= MAX_WATCHLIST_CAP) {
      toast.warning(`Watchlist is capped at ${MAX_WATCHLIST_CAP} active stocks.`);
      return;
    }

    setPinnedBusySymbol(clean);
    try {
      const res = await importIndianCandidateFromMarket({
        symbol: clean,
        sector: item.sector,
        source: item.bucket,
        catalystType: "Sector News",
        catalystDescription: `${item.bucket} · Vol ${(item.paceRatio ?? item.volumeRatio).toFixed(1)}× · ATR ${item.atrPctOfPrice.toFixed(2)}%`,
      });
      latestReqRef.current += 1;
      workspaceVersionRef.current += 1;

      const imported = res.candidate;
      if (imported.status !== "FINAL_WATCHLIST" && imported.status !== "ACTIVE_TRADE") {
        const nextState: IntradayEdgeState = {
          ...res.workspace.state,
          activeDemo: "custom",
          tradingDay: {
            ...res.workspace.state.tradingDay,
            routineProgress: {
              ...res.workspace.state.tradingDay.routineProgress,
              postOpenScanDone: true,
              fivePointFilterDone: true,
              watchlistFinalized: true,
            },
          },
          candidates: res.workspace.state.candidates.map((c) =>
            c.id === imported.id ? { ...c, status: "FINAL_WATCHLIST" } : c,
          ),
        };
        const persisted = await saveIntradayWorkspace(nextState);
        setWorkspace(persisted);
        // The server takes the save, re-checks the gates and may demote the stock.
        const saved = persisted.state.candidates.find((c) => c.id === imported.id) ?? imported;
        reportAdd(clean, saved, `Added ${clean} (${item.formattedPrice}) to Watchlist & Sizer.`);
      } else {
        setWorkspace(res.workspace);
        toast.success(`Added ${clean} (${item.formattedPrice}) to Watchlist & Sizer.`);
      }
    } catch (err) {
      if (!recoverFromSaveError(err)) toast.error(`Unable to add ${clean} to Watchlist.`);
    } finally {
      setPinnedBusySymbol(null);
    }
  };

  /** Add a desk stock to the watchlist with what the user vouched for; the server decides. */
  const handleAddPending = async (id: string, vouched: Vouched) => {
    const current = workspaceRef.current;
    const target = current?.state.candidates.find((c) => c.id === id);
    if (!current || !target) return;
    try {
      const persisted = await saveIntradayWorkspace({
        ...current.state,
        candidates: current.state.candidates.map((c) =>
          c.id === id ? { ...c, status: "FINAL_WATCHLIST", attest: { ...c.attest, ...vouched } } : c,
        ),
      });
      latestReqRef.current += 1;
      setWorkspace(persisted);
      reportAdd(
        target.symbol,
        persisted.state.candidates.find((c) => c.id === id),
        `Added ${target.symbol} to Watchlist & Sizer.`,
      );
    } catch (err) {
      if (!recoverFromSaveError(err)) toast.error(`Unable to add ${target.symbol} to Watchlist.`);
    }
  };

  const handleRemoveFromWatchlist = (id: string) => {
    commitState((prev) => ({
      ...prev,
      candidates: prev.candidates.map((c) => (c.id === id ? { ...c, status: "RAW" } : c)),
    }));
  };

  const handleUpdatePositionPlan = (id: string, nextPlan: PositionPlan) => {
    commitState((prev) => ({
      ...prev,
      activeDemo: "custom",
      tradingDay: {
        ...prev.tradingDay,
        routineProgress: { ...prev.tradingDay.routineProgress, positionSizingDone: true },
      },
      candidates: prev.candidates.map((c) =>
        c.id === id ? { ...c, positionPlan: nextPlan } : c,
      ),
    }));
  };

  const handleProposeTrade = async (id: string) => {
    if (!workspaceRef.current) {
      toast.error("Workspace not loaded.");
      return null;
    }
    // M2: save before propose — the candidate is taken from the save's
    // returned payload, so the confirm card and the server's bracket derive
    // from the same persisted plan, never from the optimistic draft.
    let persisted: IntradayWorkspacePayload;
    try {
      persisted = await saveIntradayWorkspace(workspaceRef.current.state);
    } catch {
      toast.error("Unable to save workspace. Trade not proposed.");
      return null;
    }
    latestReqRef.current += 1;
    workspaceVersionRef.current += 1;
    setWorkspace(persisted);
    const candidate = persisted.state.candidates.find((c) => c.id === id);
    if (!candidate) {
      toast.error("Candidate not found in saved workspace.");
      return null;
    }
    try {
      return await proposeIntradayOrder(id, candidate);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Unable to propose trade.");
      return null;
    }
  };

  const handleConfirmTrade = async (token: string): Promise<boolean> => {
    try {
      const result = await confirmIntradayOrder(token);
      latestReqRef.current += 1;
      workspaceVersionRef.current += 1;
      setWorkspace(result.workspace);
      toast.success(`Order ${result.orderId} submitted (${result.status}).`);
      return true;
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Order confirmation failed.");
      return false;
    }
  };

  const handleCancelTrade = async (id: string) => {
    try {
      const nextWorkspace = await cancelIntradayOrder(id);
      latestReqRef.current += 1;
      workspaceVersionRef.current += 1;
      setWorkspace(nextWorkspace);
      toast.success("Order cancelled; candidate returned to monitor only.");
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Order cancellation failed.");
    }
  };

  const handleDailyResetWatchlist = () => {
    commitState((prev) => {
      const symbols = prev.candidates
        .filter((c) => c.status === "FINAL_WATCHLIST" || c.status === "ACTIVE_TRADE")
        .map((c) => c.symbol);
      const nextArchived =
        symbols.length > 0
          ? [{ date: prev.tradingDay.date, symbols }, ...prev.archivedDays].slice(0, 14)
          : prev.archivedDays;
      return {
        ...prev,
        activeDemo: "custom",
        archivedDays: nextArchived,
        tradingDay: {
          ...prev.tradingDay,
          routineProgress: {
            ...prev.tradingDay.routineProgress,
            watchlistFinalized: false,
            positionSizingDone: false,
          },
        },
        candidates: prev.candidates.map((c) =>
          c.status === "FINAL_WATCHLIST" || c.status === "ACTIVE_TRADE"
            ? { ...c, status: "RAW" }
            : c,
        ),
      };
    });
    toast.success("Watchlist archived and reset for the session.");
  };

  const handleAddJournalEntry = (entry: Omit<JournalEntry, "id">) => {
    const newEntry: JournalEntry = {
      ...entry,
      id: `jrn_${Date.now()}`,
    };
    commitState((prev) => ({
      ...prev,
      activeDemo: "custom",
      journalEntries: [newEntry, ...prev.journalEntries],
      revengeCooldownActive: entry.result === "Loss" ? true : prev.revengeCooldownActive,
      lastLossSymbol: entry.result === "Loss" ? entry.symbol : prev.lastLossSymbol,
    }));
    if (entry.result === "Loss") {
      toast.warning("Loss logged — cooldown active to prevent revenge trading.");
    } else {
      toast.success("Journal entry saved.");
    }
  };

  const handleDeleteJournalEntry = (id: string) => {
    commitState((prev) => ({
      ...prev,
      journalEntries: prev.journalEntries.filter((e) => e.id !== id),
    }));
  };

  const handleUnlockRevengeCooldown = () => {
    commitState((prev) => ({
      ...prev,
      revengeCooldownActive: false,
      lastLossSymbol: null,
    }));
    toast.success("Journal unlocked.");
  };

  const wsInstruments = useMemo(() => {
    if (!liveEnabled || activeTab === "journal") return [];
    const ids = new Set<string>(["IDX:NIFTY", "IDX:SENSEX", "IDX:BANKNIFTY"]);
    const add = (id: string) => {
      if (ids.size < 60) ids.add(id);
    };
    for (const c of workspace?.state.candidates ?? []) {
      const clean = toDisplaySymbol(c.symbol);
      if (clean && !clean.includes(" ")) add(`NSE:${clean}`);
    }
    for (const item of screener?.items ?? []) {
      const clean = toDisplaySymbol(item.symbol);
      if (clean && !clean.includes(" ")) add(`NSE:${clean}`);
    }
    return Array.from(ids);
  }, [liveEnabled, activeTab, workspace?.state.candidates, screener?.items]);

  const batchQuoteInstruments = useMemo(() => {
    if (!liveEnabled || activeTab === "journal") return [];
    const ids = new Set<string>(["IDX:NIFTY", "IDX:SENSEX", "IDX:BANKNIFTY"]);
    const add = (id: string) => {
      if (ids.size < 500) ids.add(id);
    };
    for (const c of workspace?.state.candidates ?? []) {
      const clean = toDisplaySymbol(c.symbol);
      if (clean && !clean.includes(" ")) add(`NSE:${clean}`);
    }
    for (const item of screener?.items ?? []) {
      const clean = toDisplaySymbol(item.symbol);
      if (clean && !clean.includes(" ")) add(`NSE:${clean}`);
    }
    return Array.from(ids);
  }, [liveEnabled, activeTab, workspace?.state.candidates, screener?.items]);

  const { quotes: wsQuotes, status: wsStatus, lastTickAt } = useLiveQuotes(wsInstruments, {
    enabled: liveEnabled && activeTab !== "journal",
  });

  const [batchQuotes, setBatchQuotes] = useState<Record<string, LiveTickQuote>>({});
  const [lastBatchAt, setLastBatchAt] = useState<number | null>(null);

  const marketOpen = isNseMarketHours();

  // Poll up to 500 NSE quotes every 5 seconds during live market hours
  useSmartPolling(
    async () => {
      if (batchQuoteInstruments.length === 0) return;
      const res = await api.getBatchQuotes(batchQuoteInstruments, 4);
      const next: Record<string, LiveTickQuote> = {};
      for (const [key, raw] of Object.entries(res.quotes ?? {})) {
        const parsed = quoteFromPayload({ instrument: key, ...raw });
        if (parsed) next[key] = parsed;
      }
      if (Object.keys(next).length > 0) {
        setBatchQuotes(next);
        setLastBatchAt(Date.now());
      }
    },
    marketOpen ? 5_000 : 30_000,
    { enabled: liveEnabled && activeTab !== "journal" && batchQuoteInstruments.length > 0 },
  );

  const liveQuotes = useMemo(() => {
    const merged: Record<string, LiveTickQuote> = { ...batchQuotes };
    for (const [key, tick] of Object.entries(wsQuotes)) {
      const existing = merged[key];
      if (!existing || (tick.ts ?? 0) >= (existing.ts ?? 0)) {
        merged[key] = tick;
      }
    }
    return merged;
  }, [batchQuotes, wsQuotes]);

  // Auto-poll live desk data (heatmap + screener) on active non-journal tabs
  useSmartPolling(
    async () => {
      const [nextHeatmap] = await Promise.all([
        fetchIndianHeatmap(),
        activeTab === "desk" ? loadScreenerData({ silent: true }) : Promise.resolve(),
      ]);
      setHeatmap(nextHeatmap);
      setLastSyncedAt(Date.now());
    },
    activeTab === "desk" ? (marketOpen ? 30_000 : 120_000) : marketOpen ? 60_000 : 180_000,
    { enabled: liveEnabled && activeTab !== "journal" },
  );

  useSmartPolling(
    async () => {
      const res = await fetchIntradayBreadth();
      setMarketBreadth(res);
    },
    300_000,
    { enabled: liveEnabled && activeTab === "desk" },
  );

  // Re-measure FINAL_WATCHLIST / ACTIVE_TRADE candidates on the server every 60s
  useEffect(() => {
    if (!workspace || !liveEnabled || activeTab !== "watchlist") return;
    let cancelled = false;
    let inFlight = false;
    const isEditing = () => {
      const el = document.activeElement;
      if (!el) return false;
      const tag = el.tagName;
      return (
        tag === "INPUT" ||
        tag === "TEXTAREA" ||
        tag === "SELECT" ||
        tag === "BUTTON" ||
        (el instanceof HTMLElement && el.isContentEditable)
      );
    };
    const tick = async () => {
      if (cancelled || inFlight) return;
      if (document.visibilityState !== "visible") return;
      const ids = (workspaceRef.current?.state.candidates ?? [])
        .filter((c) => c.status === "FINAL_WATCHLIST" || c.status === "ACTIVE_TRADE")
        .map((c) => c.id);
      if (ids.length === 0) return;
      const seq = ++refreshSeqRef.current;
      const versionAtStart = workspaceVersionRef.current;
      inFlight = true;
      try {
        const res = await refreshIndianCandidates(ids);
        if (cancelled || seq !== refreshSeqRef.current) return;
        if (workspaceVersionRef.current !== versionAtStart || isEditing()) return;
        setWorkspace(res.workspace);
        setLastSyncedAt(Date.now());
      } catch {
        // Keep current state; next tick retries.
      } finally {
        inFlight = false;
      }
    };
    const timer = window.setInterval(() => {
      void tick();
    }, 60_000);
    const onVisibility = () => {
      if (document.visibilityState === "visible") void tick();
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [liveEnabled, activeTab, workspace !== null]);

  const watchlistSymbols = useMemo(() => {
    const set = new Set<string>();
    for (const c of workspace?.state.candidates ?? []) {
      if (c.status === "FINAL_WATCHLIST" || c.status === "ACTIVE_TRADE") {
        set.add(toDisplaySymbol(c.symbol));
      }
    }
    return set;
  }, [workspace?.state.candidates]);

  if (!workspace) {
    return (
      <div className="flex h-[60vh] items-center justify-center text-xs text-muted-foreground">
        Loading NSE Intraday Desk…
      </div>
    );
  }

  const { state, computed } = workspace;

  const benchmarks = heatmap?.benchmarks ?? null;
  const liveHeatmapBenchmarks: IndianMarketHeatmapResponse["benchmarks"] | null = benchmarks && {
    nifty50: overlayBenchmark(benchmarks.nifty50, liveQuotes["IDX:NIFTY"]),
    sensex: overlayBenchmark(benchmarks.sensex, liveQuotes["IDX:SENSEX"]),
  };

  const liveState: IntradayEdgeState = (() => {
    if (Object.keys(liveQuotes).length === 0) return state;
    let changed = false;
    const updatedCandidates = state.candidates.map((c) => {
      const clean = toDisplaySymbol(c.symbol);
      const tick = liveQuotes[`NSE:${clean}`];
      if (!tick) return c;
      changed = true;
      return {
        ...c,
        currentPrice: tick.ltp,
        dayChangePct: tick.changePct ?? c.dayChangePct,
      };
    });
    return changed ? { ...state, candidates: updatedCandidates } : state;
  })();

  const updateStamps = [lastTickAt, lastSyncedAt, lastBatchAt].filter(
    (v): v is number => typeof v === "number" && v > 0,
  );
  const latestUpdateMs = updateStamps.length > 0 ? Math.max(...updateStamps) : null;

  const liveNifty = liveHeatmapBenchmarks?.nifty50 ?? screener?.benchmarks?.nifty50 ?? null;

  return (
    <div className="mx-auto max-w-[1520px] space-y-4 px-4 py-5 sm:px-6 lg:px-8">
      {/* Compact Live Terminal Header */}
      <header className="flex flex-col gap-3 border-b border-border/70 pb-3.5 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2.5">
            <Target className="h-5 w-5 shrink-0 text-primary" aria-hidden="true" />
            <h1 className="text-xl font-semibold tracking-tight text-foreground sm:text-2xl">
              Intraday Edge
            </h1>
            <span className="rounded bg-muted px-2 py-0.5 font-mono text-[11px] text-muted-foreground">
              NSE · {state.tradingDay.date} · IST
            </span>
            {workspace.demo ? (
              <span className="rounded bg-warning/15 px-2 py-0.5 text-[11px] font-medium text-warning-foreground">
                Demo data
              </span>
            ) : null}
            {liveNifty && liveNifty.last > 0 && (
              <span className="font-mono text-xs tabular-nums text-muted-foreground">
                NIFTY{" "}
                <strong className="text-foreground">
                  {liveNifty.last.toLocaleString("en-IN", { maximumFractionDigits: 2 })}
                </strong>{" "}
                {liveNifty.changePct !== null && (
                  <span
                    className={
                      liveNifty.changePct >= 0 ? "text-success font-semibold" : "text-danger font-semibold"
                    }
                  >
                    ({liveNifty.changePct > 0 ? "+" : ""}
                    {liveNifty.changePct.toFixed(2)}%)
                  </span>
                )}
              </span>
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setLiveEnabled((prev) => !prev)}
            aria-pressed={liveEnabled}
            title="Toggle real-time WebSocket ticks and smart polling"
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-[11px] font-medium transition-colors",
              !liveEnabled || activeTab === "journal"
                ? "border-border/70 bg-card text-muted-foreground"
                : wsStatus === "live"
                  ? "border-success/40 bg-success/10 text-success"
                  : "border-warning/40 bg-warning/10 text-warning",
            )}
          >
            <Activity
              className={cn(
                "h-3 w-3",
                liveEnabled && activeTab !== "journal" && wsStatus === "live" && "animate-pulse",
              )}
              aria-hidden="true"
            />
            <span>
              {!liveEnabled
                ? "Live Off"
                : activeTab === "journal"
                  ? "Paused (Journal)"
                  : wsStatus === "live"
                    ? "Live · WS"
                    : wsStatus === "delayed"
                      ? "Last close · no live feed"
                      : "Auto-Poll"}
            </span>
            {latestUpdateMs && (
              <span className="font-mono text-[10px] opacity-80">
                {new Date(latestUpdateMs).toLocaleTimeString([], {
                  hour: "2-digit",
                  minute: "2-digit",
                  second: "2-digit",
                })}
              </span>
            )}
          </button>

          <button
            type="button"
            disabled={screenerLoading || syncingHeatmap}
            onClick={() => {
              void loadScreenerData();
              void handleSyncHeatmap();
            }}
            className="inline-flex items-center gap-1.5 rounded-md border border-border/70 bg-card px-2.5 py-1 text-[11px] font-medium text-foreground transition-colors hover:border-primary/50 disabled:opacity-50"
          >
            <RefreshCw
              className={cn("h-3 w-3", (screenerLoading || syncingHeatmap) && "animate-spin")}
              aria-hidden="true"
            />
            <span>Refresh Desk</span>
          </button>
        </div>
      </header>

      {/* Primary 3-Tab Desk Navigation */}
      <nav aria-label="Intraday Edge desk tabs" className="flex flex-wrap items-center gap-1.5">
        <button
          type="button"
          onClick={() => setActiveTab("desk")}
          aria-pressed={activeTab === "desk"}
          className={cn(
            "inline-flex items-center gap-2 rounded-md border px-3 py-1.5 text-xs font-medium transition-colors",
            activeTab === "desk"
              ? "border-primary/50 bg-primary/10 text-primary"
              : "border-border/70 bg-card text-muted-foreground hover:text-foreground",
          )}
        >
          <LayoutDashboard className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Live Desk</span>
          <span className="font-mono text-[10px] opacity-80">
            {screener?.evaluatedSymbols ?? screener?.items.length ?? 0}
          </span>
        </button>

        <button
          type="button"
          onClick={() => setActiveTab("watchlist")}
          aria-pressed={activeTab === "watchlist"}
          className={cn(
            "inline-flex items-center gap-2 rounded-md border px-3 py-1.5 text-xs font-medium transition-colors",
            activeTab === "watchlist"
              ? "border-primary/50 bg-primary/10 text-primary"
              : "border-border/70 bg-card text-muted-foreground hover:text-foreground",
          )}
        >
          <Calculator className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Watchlist &amp; Sizer</span>
          <span className="font-mono text-[10px] opacity-80">
            {computed.watchlistCount}/{MAX_WATCHLIST_CAP}
          </span>
        </button>

        <button
          type="button"
          onClick={() => setActiveTab("journal")}
          aria-pressed={activeTab === "journal"}
          className={cn(
            "inline-flex items-center gap-2 rounded-md border px-3 py-1.5 text-xs font-medium transition-colors",
            activeTab === "journal"
              ? "border-primary/50 bg-primary/10 text-primary"
              : "border-border/70 bg-card text-muted-foreground hover:text-foreground",
          )}
        >
          <BookOpenCheck className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Trade Journal</span>
          <span className="font-mono text-[10px] opacity-80">{state.journalEntries.length}</span>
        </button>
      </nav>

      {/* Active Desk Content */}
      {activeTab === "desk" && (
        <LiveDeskView
          screener={screener}
          screenerLoading={screenerLoading}
          screenerError={screenerError}
          onRefreshScreener={() => void loadScreenerData()}
          heatmap={heatmap}
          heatmapBenchmarks={liveHeatmapBenchmarks}
          syncingHeatmap={syncingHeatmap}
          onSyncHeatmap={() => void handleSyncHeatmap()}
          marketBreadth={marketBreadth}
          liveQuotes={liveQuotes}
          watchlistSymbols={watchlistSymbols}
          pinnedBusySymbol={pinnedBusySymbol}
          watchlistCount={computed.watchlistCount}
          maxWatchlistCap={MAX_WATCHLIST_CAP}
          onQuickWatchlist={(item) => void handleQuickWatchlist(item)}
          onOpenChart={setChartSymbol}
          onOpenWatchlist={() => setActiveTab("watchlist")}
        />
      )}

      {activeTab === "watchlist" && <NsePreOpenCheck symbols={[...watchlistSymbols]} />}
      {activeTab === "watchlist" && workspace && (
        <>
          <PendingCandidates candidates={workspace.state.candidates} onAdd={(id, v) => void handleAddPending(id, v)} />
          <SelectionLog changeKey={workspace.state.candidates.map((c) => `${c.symbol}:${c.status}`).join()} />
        </>
      )}

      {activeTab === "watchlist" && (
        <WatchlistSizerTab
          state={liveState}
          computed={computed}
          onUpdatePositionPlan={handleUpdatePositionPlan}
          onProposeTrade={handleProposeTrade}
          onConfirmTrade={handleConfirmTrade}
          onCancelTrade={handleCancelTrade}
          onRemoveFromWatchlist={handleRemoveFromWatchlist}
          onDailyResetWatchlist={handleDailyResetWatchlist}
          onNavigateTab={(tab) => setActiveTab(tab === "routine" || tab === "filter" ? "desk" : tab)}
          onSelectChartSymbol={setChartSymbol}
        />
      )}

      {activeTab === "journal" && (
        <ProcessJournalTab
          state={state}
          computed={computed}
          onAddJournalEntry={handleAddJournalEntry}
          onDeleteJournalEntry={handleDeleteJournalEntry}
          onUnlockRevengeCooldown={handleUnlockRevengeCooldown}
        />
      )}

      <IntradayChartSidecar
        symbol={chartSymbol}
        liveEnabled={liveEnabled}
        onClose={() => setChartSymbol(null)}
      />
    </div>
  );
}

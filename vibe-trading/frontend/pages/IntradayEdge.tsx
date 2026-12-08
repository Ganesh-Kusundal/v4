import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  BookOpenCheck,
  Calculator,
  ClipboardCheck,
  Filter,
  Info,
  Sparkles,
  Target,
} from "lucide-react";
import { toast } from "sonner";
import { DailyRoutineTab } from "@/components/intraday/DailyRoutineTab";
import { FivePointFilterTab } from "@/components/intraday/FivePointFilterTab";
import { IntradayChartSidecar } from "@/components/intraday/IntradayChartSidecar";
import { ProcessJournalTab } from "@/components/intraday/ProcessJournalTab";
import { WatchlistSizerTab } from "@/components/intraday/WatchlistSizerTab";
import { useLiveQuotes } from "@/hooks/useLiveQuotes";
import { isNseMarketHours, useSmartPolling } from "@/hooks/useSmartPolling";
import {
  cancelIntradayOrder,
  confirmIntradayOrder,
  fetchIndianHeatmap,
  fetchIntradayBreadth,
  fetchIntradayWorkspace,
  formatInr,
  getTodayIso,
  importIndianCandidateFromMarket,
  loadIntradayDemoWorkspace,
  loadLocalIntradayState,
  MAX_WATCHLIST_CAP,
  proposeIntradayOrder,
  refreshIndianCandidate,
  refreshIndianCandidates,
  saveIntradayWorkspace,
  saveLocalIntradayState,
  syncIntradayHeatmap,
  type IndianMarketHeatmapResponse,
  type IndianScreenerItem,
  type IntradayEdgeState,
  type IntradayMarketBreadthSnapshot,
  type IntradayWorkspacePayload,
  type JournalEntry,
  type MacroContext,
  type NewsEventItem,
  type PositionPlan,
  type RoutineProgress,
  type StockCandidate,
} from "@/lib/intradayEdge";
import { cn } from "@/lib/utils";

type ActiveTab = "routine" | "filter" | "watchlist" | "journal";

export function IntradayEdge() {
  const [workspace, setWorkspace] = useState<IntradayWorkspacePayload | null>(null);
  const [heatmapMeta, setHeatmapMeta] = useState<IndianMarketHeatmapResponse["benchmarks"] | null>(null);
  const [marketBreadth, setMarketBreadth] = useState<IntradayMarketBreadthSnapshot | null>(null);
  const [syncingHeatmap, setSyncingHeatmap] = useState(false);
  const [importingSymbol, setImportingSymbol] = useState<string | null>(null);
  const [refreshingCandidateId, setRefreshingCandidateId] = useState<string | null>(null);
  const [chartSymbol, setChartSymbol] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<ActiveTab>("routine");
  const [loadingDemo, setLoadingDemo] = useState(false);
  const [liveEnabled, setLiveEnabled] = useState(true);
  const [lastSyncedAt, setLastSyncedAt] = useState<number | null>(null);
  const latestReqRef = useRef(0);
  // Dedicated refresh-loop guards (defect C): seq orders ticks; version is
  // bumped by every workspace writer below so an in-flight refresh merge
  // never overwrites a fresher write.
  const refreshSeqRef = useRef(0);
  const workspaceVersionRef = useRef(0);

  // Hydrate workspace from backend (or re-hydrate today's localStorage draft on backend)
  useEffect(() => {
    let active = true;
    const saved = loadLocalIntradayState();
    const today = getTodayIso();

    const init = async () => {
      if (saved && saved.tradingDay.date === today) {
        try {
          const hydrated = await saveIntradayWorkspace(saved);
          if (!active) return;
          setWorkspace(hydrated);
          saveLocalIntradayState(hydrated.state);
          return;
        } catch {
          // Fall back to server workspace below
        }
      }

      if (saved && saved.tradingDay.date && saved.tradingDay.date !== today) {
        const prevSymbols = saved.candidates
          .filter((c) => c.status === "FINAL_WATCHLIST" || c.status === "ACTIVE_TRADE")
          .map((c) => c.symbol);
        const archivedDays =
          prevSymbols.length > 0
            ? [{ date: saved.tradingDay.date, symbols: prevSymbols }, ...(saved.archivedDays ?? [])].slice(0, 14)
            : saved.archivedDays ?? [];
        try {
          const fresh = await loadIntradayDemoWorkspace("fresh", saved.journalEntries ?? [], archivedDays);
          if (!active) return;
          setWorkspace(fresh);
          saveLocalIntradayState(fresh.state);
          toast.info("New trading day detected — yesterday's watchlist was archived automatically.");
          return;
        } catch {
          // Fall back to server workspace below
        }
      }

      const initial = await fetchIntradayWorkspace();
      if (!active) return;
      setWorkspace(initial);
      saveLocalIntradayState(initial.state);
    };

    void init().catch(() => {
      if (active) {
        toast.error("Unable to connect to Intraday Edge backend service.");
      }
    });

    void fetchIndianHeatmap()
      .then((res) => {
        if (active) {
          setHeatmapMeta(res.benchmarks);
          setLastSyncedAt(Date.now());
        }
      })
      .catch(() => {
        // Optional live benchmark header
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
  }, []);

  const commitState = useCallback(
    (updater: (prev: IntradayEdgeState) => IntradayEdgeState) => {
      setWorkspace((prevWorkspace) => {
        if (!prevWorkspace) return prevWorkspace;
        const draftState = updater(prevWorkspace.state);
        if (draftState === prevWorkspace.state) return prevWorkspace;

        saveLocalIntradayState(draftState);
        workspaceVersionRef.current += 1;
        const reqId = ++latestReqRef.current;

        void saveIntradayWorkspace(draftState)
          .then((serverPayload) => {
            if (reqId !== latestReqRef.current) return;
            setWorkspace(serverPayload);
            saveLocalIntradayState(serverPayload.state);
          })
          .catch(() => {
            // Keep optimistic draft visible if network hiccups
          });

        return {
          ...prevWorkspace,
          state: draftState,
        };
      });
    },
    [],
  );

  const handleLoadDemo = async (mode: "active_banking" | "no_trade" | "fresh") => {
    setLoadingDemo(true);
    try {
      const next = await loadIntradayDemoWorkspace(
        mode,
        workspace?.state.journalEntries ?? [],
        workspace?.state.archivedDays ?? [],
      );
      latestReqRef.current += 1;
      workspaceVersionRef.current += 1; // invalidate in-flight refresh merge
      setWorkspace(next);
      saveLocalIntradayState(next.state);
      toast.success(
        mode === "active_banking"
          ? "Loaded Demo 1: Active Banking Momentum Day (NSE)"
          : mode === "no_trade"
            ? "Loaded Demo 2: Flat / No-Trade Day"
            : "Started a blank fresh trading day.",
      );
    } catch {
      toast.error("Unable to load scenario from backend.");
    } finally {
      setLoadingDemo(false);
    }
  };

  const handleUpdateMacro = (macroContext: MacroContext) => {
    commitState((prev) => ({
      ...prev,
      activeDemo: "custom",
      tradingDay: {
        ...prev.tradingDay,
        macroContext,
        routineProgress: { ...prev.tradingDay.routineProgress, preMarketPrepDone: true },
      },
    }));
  };

  const handleToggleStep = (key: keyof RoutineProgress) => {
    commitState((prev) => ({
      ...prev,
      tradingDay: {
        ...prev.tradingDay,
        routineProgress: {
          ...prev.tradingDay.routineProgress,
          [key]: !prev.tradingDay.routineProgress[key],
        },
      },
    }));
  };

  const handleAddNewsEvent = (item: Omit<NewsEventItem, "id" | "loggedAt">) => {
    const nowTime = new Date().toLocaleTimeString("en-IN", {
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
      timeZone: "Asia/Kolkata",
    });
    commitState((prev) => ({
      ...prev,
      activeDemo: "custom",
      tradingDay: {
        ...prev.tradingDay,
        routineProgress: { ...prev.tradingDay.routineProgress, newsScanDone: true },
      },
      newsEvents: [
        {
          ...item,
          id: `evt_${Date.now()}`,
          loggedAt: `${nowTime} IST`,
        },
        ...prev.newsEvents,
      ],
    }));
  };

  const handleDeleteNewsEvent = (id: string) => {
    commitState((prev) => ({
      ...prev,
      newsEvents: prev.newsEvents.filter((e) => e.id !== id),
    }));
  };

  const handleSyncHeatmap = async () => {
    setSyncingHeatmap(true);
    try {
      const { workspace: synced, heatmap } = await syncIntradayHeatmap();
      latestReqRef.current += 1;
      workspaceVersionRef.current += 1; // invalidate in-flight refresh merge
      setWorkspace(synced);
      setHeatmapMeta(heatmap.benchmarks);
      saveLocalIntradayState(synced.state);
      toast.success("Synced live NSE sector indices, Nifty 50, and BSE Sensex.");
    } catch {
      toast.error("Unable to sync live Indian sector heatmap.");
    } finally {
      setSyncingHeatmap(false);
    }
  };

  const handleAddSectorPeer = async (
    symbol: string,
    sector: string,
    _sectorChangePct: number | null,
  ) => {
    setImportingSymbol(symbol);
    try {
      const res = await importIndianCandidateFromMarket({
        symbol,
        sector,
        source: "Sector Peer",
        catalystType: "Sector News",
      });
      latestReqRef.current += 1;
      workspaceVersionRef.current += 1; // invalidate in-flight refresh merge
      setWorkspace(res.workspace);
      saveLocalIntradayState(res.workspace.state);
      if (res.alreadyExists) {
        toast.info(`${symbol} is already in your 5-Point Filter Funnel.`);
      } else {
        toast.success(`Added ${res.candidate.symbol} (${formatInr(res.candidate.currentPrice, 2)}) from NSE data to 5-Point Funnel.`);
      }
    } catch {
      toast.error(`Failed to load NSE quote for ${symbol}.`);
    } finally {
      setImportingSymbol(null);
    }
  };

  const handleImportScreenerStock = async (item: IndianScreenerItem) => {
    setImportingSymbol(item.symbol);
    try {
      const res = await importIndianCandidateFromMarket({
        symbol: item.yahooSymbol || item.symbol,
        sector: item.sector,
        source: item.bucket,
        catalystType: "Sector News",
        catalystDescription: `${item.bucket} · Vol ${item.volumeRatio.toFixed(1)}× avg · ATR ${item.atrPctOfPrice.toFixed(2)}%`,
      });
      latestReqRef.current += 1;
      workspaceVersionRef.current += 1; // invalidate in-flight refresh merge
      setWorkspace(res.workspace);
      saveLocalIntradayState(res.workspace.state);
      if (res.alreadyExists) {
        toast.info(`${item.symbol} is already in your 5-Point Filter Funnel.`);
      } else {
        toast.success(`Imported ${item.symbol} (${item.formattedPrice}) into 5-Point Filter Funnel.`);
      }
    } catch {
      toast.error(`Unable to import ${item.symbol}.`);
    } finally {
      setImportingSymbol(null);
    }
  };

  const handleAddCandidate = (candidate: StockCandidate) => {
    commitState((prev) => ({
      ...prev,
      activeDemo: "custom",
      tradingDay: {
        ...prev.tradingDay,
        routineProgress: { ...prev.tradingDay.routineProgress, postOpenScanDone: true },
      },
      candidates: [candidate, ...prev.candidates],
    }));
  };

  const handleUpdateCandidate = (
    id: string,
    updater: (prev: StockCandidate) => StockCandidate,
  ) => {
    commitState((prev) => ({
      ...prev,
      activeDemo: "custom",
      candidates: prev.candidates.map((item) => (item.id === id ? updater(item) : item)),
    }));
  };

  const handleRefreshCandidate = async (id: string) => {
    setRefreshingCandidateId(id);
    try {
      const res = await refreshIndianCandidate(id);
      latestReqRef.current += 1;
      workspaceVersionRef.current += 1; // invalidate in-flight refresh merge
      setWorkspace(res.workspace);
      saveLocalIntradayState(res.workspace.state);
      toast.success(`Refreshed live 5m VWAP/ORB/News for ${res.candidate.symbol}.`);
    } catch {
      toast.error("Unable to refresh live intraday data for candidate.");
    } finally {
      setRefreshingCandidateId(null);
    }
  };

  const handleRemoveCandidate = (id: string) => {
    commitState((prev) => ({
      ...prev,
      candidates: prev.candidates.filter((c) => c.id !== id),
    }));
  };

  const handlePromoteToWatchlist = (id: string) => {
    commitState((prev) => {
      const currentWatchlist = prev.candidates.filter(
        (c) => c.status === "FINAL_WATCHLIST" || c.status === "ACTIVE_TRADE",
      );
      if (currentWatchlist.length >= MAX_WATCHLIST_CAP) {
        toast.warning(
          `Rule #2 (Watchlist Cap Lock): Maximum ${MAX_WATCHLIST_CAP} active stocks allowed to prevent attention overload.`,
        );
        return prev;
      }
      return {
        ...prev,
        activeDemo: "custom",
        tradingDay: {
          ...prev.tradingDay,
          routineProgress: {
            ...prev.tradingDay.routineProgress,
            fivePointFilterDone: true,
            watchlistFinalized: true,
          },
        },
        candidates: prev.candidates.map((c) =>
          c.id === id ? { ...c, status: "FINAL_WATCHLIST" } : c,
        ),
      };
    });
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
    try {
      return await proposeIntradayOrder(id);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Unable to propose trade.");
      return null;
    }
  };

  const handleConfirmTrade = async (token: string): Promise<boolean> => {
    try {
      const result = await confirmIntradayOrder(token);
      latestReqRef.current += 1;
      workspaceVersionRef.current += 1; // invalidate in-flight refresh merge
      setWorkspace(result.workspace);
      saveLocalIntradayState(result.workspace.state);
      toast.success(`Order ${result.orderId} submitted (${result.status}).`);
      return true;
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Order confirmation failed.");
      return false;
    }
  };

  const handleCancelTrade = async (id: string) => {
    try {
      const workspace = await cancelIntradayOrder(id);
      latestReqRef.current += 1;
      workspaceVersionRef.current += 1; // invalidate in-flight refresh merge
      setWorkspace(workspace);
      saveLocalIntradayState(workspace.state);
      toast.success("Order cancelled through core; candidate is back to monitor only.");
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
    toast.success("Daily Dynamic Reset complete — watchlist archived so you start fresh.");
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
      toast.warning("Loss logged — Pause & Reset cooldown triggered to prevent revenge trading.");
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
    toast.success("Process reset confirmed — journal unlocked.");
  };

  const handleToggleManualNoTrade = () => {
    commitState((prev) => ({
      ...prev,
      tradingDay: {
        ...prev.tradingDay,
        manualNoTradeOverride: !prev.tradingDay.manualNoTradeOverride,
      },
    }));
  };

  const wsInstruments = useMemo(() => {
    if (!liveEnabled || activeTab === "journal") return [];
    const ids = new Set<string>(["IDX:NIFTY", "IDX:SENSEX"]);
    if (activeTab === "filter" || activeTab === "watchlist") {
      const candidates = workspace?.state.candidates ?? [];
      for (const c of candidates.slice(0, 30)) {
        const clean = c.symbol
          .trim()
          .toUpperCase()
          .replace(/^(NSE:|BSE:)/, "")
          .replace(/\.(NS|BO)$/, "");
        if (clean) ids.add(`NSE:${clean}`);
      }
    }
    return Array.from(ids);
  }, [liveEnabled, activeTab, workspace?.state.candidates]);

  const { quotes: liveQuotes, status: wsStatus, lastTickAt } = useLiveQuotes(wsInstruments, {
    enabled: liveEnabled && activeTab !== "journal",
  });

  const marketOpen = isNseMarketHours();

  // Tab-aware auto-polling: fast on routine/filter during market hours, paused on journal or hidden tabs
  useSmartPolling(
    async () => {
      if (activeTab === "routine") {
        const { workspace: synced, heatmap } = await syncIntradayHeatmap();
        workspaceVersionRef.current += 1; // invalidate in-flight refresh merge
        setWorkspace(synced);
        setHeatmapMeta(heatmap.benchmarks);
        saveLocalIntradayState(synced.state);
      } else {
        const res = await fetchIndianHeatmap();
        setHeatmapMeta(res.benchmarks);
      }
      setLastSyncedAt(Date.now());
    },
    activeTab === "routine" ? (marketOpen ? 30_000 : 120_000) : marketOpen ? 60_000 : 180_000,
    { enabled: liveEnabled && activeTab !== "journal" },
  );

  useSmartPolling(
    async () => {
      const res = await fetchIntradayBreadth();
      setMarketBreadth(res);
    },
    300_000,
    { enabled: liveEnabled && activeTab === "routine" },
  );

  // Bulk candidate refresh (spec 0006 AC-11): refresh 5m metrics every 30s
  // while visible, loaded, and on a non-journal tab (like the polling above).
  // Merges are skipped while a form control has focus or any workspace writer
  // landed during the await (workspaceVersionRef); failures stay silent and
  // retry next tick. Uses its own sequence ref so it never invalidates saves.
  useEffect(() => {
    if (!workspace || !liveEnabled || activeTab === "journal") return;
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
      const seq = ++refreshSeqRef.current;
      const versionAtStart = workspaceVersionRef.current;
      inFlight = true;
      try {
        const res = await refreshIndianCandidates();
        if (cancelled || seq !== refreshSeqRef.current) return;
        if (workspaceVersionRef.current !== versionAtStart || isEditing()) return;
        setWorkspace(res.workspace);
        saveLocalIntradayState(res.workspace.state);
        setLastSyncedAt(Date.now());
      } catch {
        // Keep current state; next tick retries.
      } finally {
        inFlight = false;
      }
    };
    const timer = window.setInterval(() => {
      void tick();
    }, 30_000);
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

  if (!workspace) {
    return (
      <div className="flex h-[60vh] items-center justify-center text-xs text-muted-foreground">
        Loading NSE Intraday Edge workspace…
      </div>
    );
  }

  const { state, computed } = workspace;
  const completedSteps = Object.values(state.tradingDay.routineProgress).filter(Boolean).length;

  const liveHeatmapBenchmarks = (() => {
    if (!heatmapMeta) return heatmapMeta;
    const niftyTick = liveQuotes["IDX:NIFTY"];
    const sensexTick = liveQuotes["IDX:SENSEX"];
    if (!niftyTick && !sensexTick) return heatmapMeta;
    return {
      nifty50:
        heatmapMeta.nifty50 && niftyTick
          ? {
              ...heatmapMeta.nifty50,
              last: niftyTick.ltp,
              changePct: niftyTick.changePct ?? heatmapMeta.nifty50.changePct,
            }
          : heatmapMeta.nifty50,
      sensex:
        heatmapMeta.sensex && sensexTick
          ? {
              ...heatmapMeta.sensex,
              last: sensexTick.ltp,
              changePct: sensexTick.changePct ?? heatmapMeta.sensex.changePct,
            }
          : heatmapMeta.sensex,
    };
  })();

  const liveState: IntradayEdgeState = (() => {
    if (Object.keys(liveQuotes).length === 0) return state;
    let changed = false;
    const updatedCandidates = state.candidates.map((c) => {
      const clean = c.symbol
        .trim()
        .toUpperCase()
        .replace(/^(NSE:|BSE:)/, "")
        .replace(/\.(NS|BO)$/, "");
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

  const latestUpdateMs = lastTickAt && lastSyncedAt
    ? Math.max(lastTickAt, lastSyncedAt)
    : lastTickAt ?? lastSyncedAt;

  return (
    <div className="mx-auto max-w-[1520px] space-y-4 px-4 py-5 sm:px-6 lg:px-8">
      {/* Persistent Mandatory Compliance Disclaimer Banner */}
      <div
        role="note"
        className="flex items-start gap-2.5 rounded-lg border border-border/80 bg-muted/40 px-3.5 py-2.5 text-[11px] leading-relaxed text-muted-foreground"
      >
        <Info className="mt-0.5 h-3.5 w-3.5 shrink-0 text-primary" aria-hidden="true" />
        <p>
          <strong className="text-foreground">Educational &amp; Process-Structuring Tool Only:</strong>{" "}
          Intraday Edge is built for NSE/BSE process discipline and does not provide SEBI-registered buy/sell recommendations. Equity and intraday trading involve market risk — always verify live exchange feeds.
        </p>
      </div>

      {/* Top Header + Load Demo Day Switcher */}
      <header className="flex flex-col gap-3 border-b border-border/70 pb-4 lg:flex-row lg:items-end lg:justify-between">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <Target className="h-5 w-5 shrink-0 text-primary" aria-hidden="true" />
            <h1 className="text-xl font-semibold tracking-tight text-foreground sm:text-2xl">
              Intraday Edge — NSE 5-Point Stock Selector
            </h1>
          </div>
          <p className="mt-1 text-xs text-muted-foreground">
            &ldquo;Screener gives candidates, not decisions&rdquo; · &ldquo;First choose the right stock, then run your strategy&rdquo; ·{" "}
            <span className="font-mono text-foreground">{state.tradingDay.date} · IST</span>
          </p>
        </div>

        {/* Live Feed Status + Built-In Demo Scenario Switcher */}
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setLiveEnabled((prev) => !prev)}
            aria-pressed={liveEnabled}
            title="Toggle real-time WebSocket ticks and tab-aware auto-polling"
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

          <span className="inline-flex items-center gap-1 text-[11px] font-medium text-muted-foreground">
            <Sparkles className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
            <span>Load Demo Day:</span>
          </span>
          <div
            role="group"
            aria-label="Demo trading day scenarios"
            className="inline-flex flex-wrap items-center rounded-md border border-border/70 bg-card p-0.5"
          >
            <button
              type="button"
              disabled={loadingDemo}
              onClick={() => void handleLoadDemo("active_banking")}
              aria-pressed={state.activeDemo === "active_banking"}
              className={cn(
                "rounded px-2.5 py-1 text-xs font-medium transition-colors whitespace-nowrap",
                state.activeDemo === "active_banking"
                  ? "bg-primary text-primary-foreground"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              Active Banking Momentum
            </button>
            <button
              type="button"
              disabled={loadingDemo}
              onClick={() => void handleLoadDemo("no_trade")}
              aria-pressed={state.activeDemo === "no_trade"}
              className={cn(
                "rounded px-2.5 py-1 text-xs font-medium transition-colors whitespace-nowrap",
                state.activeDemo === "no_trade"
                  ? "bg-warning text-black"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              Flat No-Trade Day
            </button>
            <button
              type="button"
              disabled={loadingDemo}
              onClick={() => void handleLoadDemo("fresh")}
              className="rounded px-2.5 py-1 text-xs font-medium text-muted-foreground transition-colors hover:text-foreground whitespace-nowrap"
            >
              Blank Fresh Day
            </button>
          </div>
        </div>
      </header>

      {/* Primary 4-Tab Navigation */}
      <nav aria-label="Intraday Edge workflow tabs" className="flex flex-wrap items-center gap-1.5">
        <button
          type="button"
          onClick={() => setActiveTab("routine")}
          aria-pressed={activeTab === "routine"}
          className={cn(
            "inline-flex items-center gap-2 rounded-md border px-3 py-1.5 text-xs font-medium transition-colors",
            activeTab === "routine"
              ? "border-primary/50 bg-primary/10 text-primary"
              : "border-border/70 bg-card text-muted-foreground hover:text-foreground",
          )}
        >
          <ClipboardCheck className="h-3.5 w-3.5" aria-hidden="true" />
          <span>1. Daily Routine</span>
          <span className="font-mono text-[10px] opacity-80">{completedSteps}/6</span>
        </button>

        <button
          type="button"
          onClick={() => setActiveTab("filter")}
          aria-pressed={activeTab === "filter"}
          className={cn(
            "inline-flex items-center gap-2 rounded-md border px-3 py-1.5 text-xs font-medium transition-colors",
            activeTab === "filter"
              ? "border-primary/50 bg-primary/10 text-primary"
              : "border-border/70 bg-card text-muted-foreground hover:text-foreground",
          )}
        >
          <Filter className="h-3.5 w-3.5" aria-hidden="true" />
          <span>2. 5-Point Filter Funnel</span>
          <span className="font-mono text-[10px] opacity-80">
            {computed.passingCount}/{state.candidates.length}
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
          <span>3. Watchlist &amp; Position Sizer</span>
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
          <span>4. Process &amp; Trade Journal</span>
          <span className="font-mono text-[10px] opacity-80">{state.journalEntries.length}</span>
        </button>
      </nav>

      {/* Active Tab Content */}
      {activeTab === "routine" && (
        <DailyRoutineTab
          state={liveState}
          computed={computed}
          heatmapBenchmarks={liveHeatmapBenchmarks}
          marketBreadth={marketBreadth}
          syncingHeatmap={syncingHeatmap}
          importingSymbol={importingSymbol}
          onSyncHeatmap={() => void handleSyncHeatmap()}
          onUpdateMacro={handleUpdateMacro}
          onToggleStep={handleToggleStep}
          onAddNewsEvent={handleAddNewsEvent}
          onDeleteNewsEvent={handleDeleteNewsEvent}
          onAddSectorPeer={(sym, sec, chg) => void handleAddSectorPeer(sym, sec, chg)}
          onToggleManualNoTrade={handleToggleManualNoTrade}
          onNavigateTab={setActiveTab}
          onSelectChartSymbol={setChartSymbol}
        />
      )}

      {activeTab === "filter" && (
        <FivePointFilterTab
          state={liveState}
          computed={computed}
          liveEnabled={liveEnabled}
          importingSymbol={importingSymbol}
          refreshingCandidateId={refreshingCandidateId}
          onRefreshCandidate={(id) => void handleRefreshCandidate(id)}
          onImportScreenerStock={(item) => void handleImportScreenerStock(item)}
          onAddCandidate={handleAddCandidate}
          onUpdateCandidate={handleUpdateCandidate}
          onRemoveCandidate={handleRemoveCandidate}
          onPromoteToWatchlist={handlePromoteToWatchlist}
          onRemoveFromWatchlist={handleRemoveFromWatchlist}
          onSelectChartSymbol={setChartSymbol}
        />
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
          onNavigateTab={setActiveTab}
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
